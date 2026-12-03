from __future__ import annotations

import hmac
import ipaddress
import re
import time
from dataclasses import dataclass
from urllib.parse import unquote

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

SEGMENT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}[a-zA-Z0-9]|[a-zA-Z0-9]")


def upstream_base(value: str) -> str:
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL as exc:
        raise ValueError("Invalid upstream URL") from exc
    if (url.scheme not in {"http", "https"} or not url.host or url.userinfo
            or url.query or url.fragment or not safe_path(url.path)):
        raise ValueError("Expected an HTTP upstream base URL")
    return str(url).rstrip("/") + "/"


def upstream_endpoint(value: str, schemes: set[str]) -> str:
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL as exc:
        raise ValueError("Invalid upstream URL") from exc
    if (url.scheme not in schemes or not url.host or url.userinfo or url.query
            or url.fragment or not safe_path(url.path)):
        raise ValueError(f"Expected an upstream URL using {', '.join(sorted(schemes))}")
    if "tcp" in schemes and url.scheme == "tcp" and url.port is None:
        raise ValueError("A TCP upstream URL requires a port")
    return str(url)


def safe_path(path: str) -> bool:
    decoded = unquote(path)
    return (
        "\\" not in decoded
        and not any(ord(char) < 32 for char in decoded)
        and all(part not in {".", ".."} for part in decoded.split("/"))
    )


class LinkInput(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    kind: str = "http"
    upstream_url: str
    webrtc_url: str | None = None
    direct_url: str | None = None
    direct_ready: bool = False
    tags: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def validate_kind(self):
        if self.kind not in {"http", "video", "desktop"}:
            raise ValueError("Link kind must be http, video, or desktop")
        if self.direct_url:
            self.direct_url = upstream_base(self.direct_url)
        if self.webrtc_url:
            self.webrtc_url = upstream_endpoint(self.webrtc_url, {"http", "https"})
        return self

    @field_validator("upstream_url")
    @classmethod
    def normalize(cls, value: str, info) -> str:
        kind = info.data.get("kind", "http")
        if kind == "video":
            return upstream_endpoint(value, {"rtsp", "rtsps"})
        if kind == "desktop":
            return upstream_endpoint(value, {"tcp"})
        return upstream_base(value)


class FixedLink(LinkInput):
    owner_id: str
    name: str
    provider_id: str | None = None

    @field_validator("owner_id", "name")
    @classmethod
    def valid_segment(cls, value: str) -> str:
        if not SEGMENT.fullmatch(value) or ".." in value:
            raise ValueError("Invalid link key")
        return value


@dataclass
class Entry:
    key: tuple[str, str]
    data: LinkInput
    expires_at: float | None = None
    provider_id: str | None = None

    @property
    def panel_path(self) -> str:
        return f"/panels/{self.key[0]}/{self.key[1]}/"

    def public(self, gateway_host: str = "") -> dict:
        result = dict(id="/".join(self.key), title=self.data.title, tags=self.data.tags,
                      panel_path=self.panel_path, kind=self.data.kind)
        if self.data.kind == "http":
            direct = httpx.URL(self.data.direct_url or self.data.upstream_url)
            if not self.data.direct_url and gateway_host:
                try:
                    address = ipaddress.ip_address(direct.host)
                    local = address.is_loopback or address.is_unspecified
                except ValueError:
                    local = direct.host == "localhost"
                if local:
                    direct = direct.copy_with(host=gateway_host)
            result.update(direct_url=str(direct), direct_ready=self.data.direct_ready)
        if self.data.kind == "video":
            result["media_path"] = f"/api/v1/media/{self.key[0]}/{self.key[1]}/whep"
        elif self.data.kind == "desktop":
            result["desktop_path"] = f"/api/v1/desktop/{self.key[0]}/{self.key[1]}/ws"
        return result


class LinkRegistry:
    def __init__(self, config, clock=time.monotonic):
        self.clock = clock
        self.ttl = config.link_ttl_s
        self.tokens = config.owner_tokens
        self.allowed = {upstream_base(url) for url in config.allowed_upstreams}
        self.entries = {(link.owner_id, link.name): Entry((link.owner_id, link.name), link,
                                                          provider_id=link.provider_id)
                        for link in config.fixed_links}
        self.active_providers: set[str] = set()

    def set_active_providers(self, provider_ids: set[str]) -> None:
        self.active_providers = provider_ids

    def live(self, key: tuple[str, str]) -> Entry | None:
        entry = self.entries.get(key)
        if entry and entry.provider_id and entry.provider_id not in self.active_providers:
            return None
        if entry and entry.expires_at is not None and self.clock() >= entry.expires_at:
            del self.entries[key]
            return None
        return entry

    def _authorize(self, key: tuple[str, str], authorization: str) -> None:
        scheme, _, credential = authorization.partition(" ")
        if scheme.lower() != "bearer" or not credential:
            raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})
        token = self.tokens.get(key[0])
        if not token or not hmac.compare_digest(token.encode(), credential.encode()):
            raise HTTPException(403, "Owner token does not match")
        entry = self.entries.get(key)
        if entry and entry.expires_at is None:
            raise HTTPException(403, "Fixed links are managed by deployment")

    def directory(self, host: str) -> list[dict]:
        return [entry.public(host) for key in sorted(self.entries)
                if (entry := self.live(key)) is not None]

    def register(self, key, data: LinkInput, authorization: str) -> Entry:
        self._authorize(key, authorization)
        if data.upstream_url not in self.allowed:
            raise HTTPException(403, "Upstream is not enabled")
        entry = Entry(key, data, self.clock() + self.ttl)
        self.entries[key] = entry
        return entry

    def unregister(self, key, authorization: str) -> None:
        self._authorize(key, authorization)
        self.entries.pop(key, None)
