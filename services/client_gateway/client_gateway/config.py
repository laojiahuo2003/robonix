from typing import Annotated

from pydantic import BaseModel, Field, FiniteFloat, field_validator, model_validator

from .link_registry import FixedLink, upstream_base

Positive = Annotated[FiniteFloat, Field(gt=0)]


class Limits(BaseModel):
    linear_x_max_mps: Positive
    linear_y_max_mps: Annotated[FiniteFloat, Field(ge=0)] = 0.0
    angular_z_max_rad_s: Positive


# Controllers without a deployment entry stay usable at a conservative speed
# instead of disappearing from the catalog.
DEFAULT_CONTROLLER_LIMITS = Limits(linear_x_max_mps=0.25, angular_z_max_rad_s=0.5)


class FieldDisplayHint(BaseModel):
    label: str = ""
    unit: str = ""
    chart: str = ""


class GatewayConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = Field(default=7870, ge=1, le=65535)
    link_ttl_s: Positive = 30
    owner_tokens: dict[str, str] = Field(default_factory=dict, repr=False)
    allowed_upstreams: list[str] = Field(default_factory=list)
    fixed_links: list[FixedLink] = Field(default_factory=list)
    field_display: dict[str, dict[str, FieldDisplayHint]] = Field(default_factory=dict)
    read_only_contracts: set[str] = Field(default_factory=set)
    media_enabled: bool = False
    mediamtx_binary: str = "mediamtx"
    ffmpeg_binary: str = "ffmpeg"
    media_signaling_base: str = "http://127.0.0.1:8889"
    media_rtsp_port: int = Field(default=8554, ge=1, le=65535)
    media_signaling_port: int = Field(default=8889, ge=1, le=65535)
    media_api_port: int = Field(default=9997, ge=1, le=65535)
    media_bind_host: str = "127.0.0.1"
    media_rtp_port: int = Field(default=8000, ge=1, le=65535)
    media_rtcp_port: int = Field(default=8001, ge=1, le=65535)
    media_rtmp_port: int = Field(default=1935, ge=1, le=65535)
    media_hls_port: int = Field(default=8888, ge=1, le=65535)
    media_srt_port: int = Field(default=8890, ge=1, le=65535)
    media_advertise_hosts: list[str] = Field(default_factory=list)
    media_udp_port_min: int = Field(default=8200, ge=1024, le=65534)
    discovery_interval_s: Positive = 1
    discovery_timeout_s: Positive = 1
    query_timeout_s: Positive = 5
    action_timeout_s: Positive = 30
    max_active_executions: int = Field(default=16, ge=1, le=128)
    sample_ttl_s: Positive = 2
    source_idle_ttl_s: Positive = 15
    # Stream tuning: camera_fps / camera_quality are the defaults used when a
    # client does not ask; the *_max values bound per-stream ?fps=/?quality=.
    camera_fps: Positive = 10
    camera_fps_max: Positive = 30
    camera_quality: int = Field(default=80, ge=1, le=100)
    camera_quality_max: int = Field(default=95, ge=1, le=100)
    max_streams: int = Field(default=16, ge=1)
    command_timeout_s: float = Field(default=0.5, ge=0.2, le=2.0)
    controllers: dict[str, Limits] = Field(default_factory=dict)
    move_step_m: Positive = 0.1
    turn_step_deg: Positive = 15.0

    @model_validator(mode="after")
    def unique_links(self):
        keys = [(link.owner_id, link.name) for link in self.fixed_links]
        if len(keys) != len(set(keys)):
            duplicates = sorted(key for key in set(keys) if keys.count(key) > 1)
            raise ValueError(f"Duplicate fixed Link declaration(s): {duplicates}")
        return self

    @field_validator("allowed_upstreams")
    @classmethod
    def normalize(cls, values: list[str]) -> list[str]:
        return [upstream_base(value) for value in values]
