from __future__ import annotations

import hashlib
import json
import re
import asyncio
from urllib.parse import quote, urljoin, urlsplit

import httpx
from fastapi import APIRouter, Header, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, StreamingResponse
from websockets.asyncio.client import connect as websocket_connect
from websockets.exceptions import ConnectionClosed

from .link_registry import SEGMENT, LinkInput, LinkRegistry, safe_path


class PanelResponse(StreamingResponse):
    def __init__(self, upstream: httpx.Response, **kwargs):
        super().__init__(upstream.aiter_raw(), status_code=upstream.status_code, **kwargs)
        self.upstream = upstream

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.upstream.aclose()


PANEL_HEADERS = {
    "content-type", "content-length", "content-encoding", "content-language",
    "etag", "last-modified", "content-range", "accept-ranges",
    "content-security-policy", "cache-control", "vary",
}



_PANEL_RUNTIME = r"""<script>
(function () {
  var prefix = __PREFIX__;
  if (!prefix) return;
  window.__ROBONIX_PANEL_PREFIX__ = prefix;
  var fix = function (value) {
    if (typeof value !== "string" || value.charAt(0) !== "/" || value.charAt(1) === "/") return value;
    if (value === prefix || value.indexOf(prefix + "/") === 0) return value;
    return prefix + value;
  };
  var fixWs = function (value) {
    if (typeof value !== "string") return value;
    var match = value.match(/^(wss?:\/\/[^/]+)(\/.*)$/);
    return match ? match[1] + fix(match[2]) : fix(value);
  };
  var nativeFetch = window.fetch;
  window.fetch = function (input, init) {
    if (typeof input === "string") input = fix(input);
    return nativeFetch.call(this, input, init);
  };
  var NativeWebSocket = window.WebSocket;
  var PatchedWebSocket = function (url, protocols) {
    return protocols === undefined
      ? new NativeWebSocket(fixWs(url))
      : new NativeWebSocket(fixWs(url), protocols);
  };
  PatchedWebSocket.prototype = NativeWebSocket.prototype;
  ["CONNECTING", "OPEN", "CLOSING", "CLOSED"].forEach(function (key) {
    PatchedWebSocket[key] = NativeWebSocket[key];
  });
  window.WebSocket = PatchedWebSocket;
  var NativeEventSource = window.EventSource;
  if (NativeEventSource) {
    window.EventSource = function (url, config) { return new NativeEventSource(fix(url), config); };
  }
  var nativeOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    var args = Array.prototype.slice.call(arguments);
    args[1] = fix(url);
    return nativeOpen.apply(this, args);
  };
  try {
    var src = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, "src");
    Object.defineProperty(HTMLImageElement.prototype, "src", {
      configurable: true,
      enumerable: src.enumerable,
      get: src.get,
      set: function (value) { src.set.call(this, fix(value)); },
    });
  } catch (error) { /* older engines keep absolute image URLs */ }
})();
</script>"""

_PANEL_ATTR = re.compile(r'(\b(?:src|href|action|poster)\s*=\s*["\'])(/(?!/)[^"\']*)', re.IGNORECASE)
_PANEL_CSS_URL = re.compile(r'url\(\s*(["\']?)(/(?!/)[^)"\']*)\1\s*\)', re.IGNORECASE)
_PANEL_BASE_TAG = re.compile(r"<base\b[^>]*>", re.IGNORECASE)


def _panel_prefixed(url: str, prefix: str) -> str:
    return url == prefix or url.startswith(prefix + "/")


def _rewrite_panel_html(text: str, prefix: str) -> str:
    """Root-absolute asset URLs break under /panels/...; rewrite them and teach
    runtime requests (fetch/XHR/sockets/images) about the prefix."""
    text = _PANEL_BASE_TAG.sub("", text)

    def attr(match):
        url = match.group(2)
        if _panel_prefixed(url, prefix):
            return match.group(0)
        return match.group(1) + prefix + url

    def css(match):
        url = match.group(2)
        if _panel_prefixed(url, prefix):
            return match.group(0)
        return "url(" + match.group(1) + prefix + url + match.group(1) + ")"

    text = _PANEL_ATTR.sub(attr, text)
    text = _PANEL_CSS_URL.sub(css, text)
    import_map = ('<script type="importmap">{"imports":{'
                  f'"/assets/":"{prefix}/assets/","/static/":"{prefix}/static/"'
                  '}}</script>')
    boot = import_map + _PANEL_RUNTIME.replace("__PREFIX__", json.dumps(prefix))
    head = re.search(r"<head\b[^>]*>", text, re.IGNORECASE)
    if head:
        return text[:head.end()] + boot + text[head.end():]
    return boot + text


def _rewrite_panel_js(text: str, prefix: str) -> str:
    """Static builds normally use root-absolute bundle paths (/assets/, /static/).
    Prefix those literals so dynamic imports resolve through the panel path."""
    for root in ("/assets/", "/static/"):
        text = text.replace('"' + root, '"' + prefix + root)
        text = text.replace("'" + root, "'" + prefix + root)
    return text


def _rewrite_panel_css(text: str, prefix: str) -> str:
    def css(match):
        url = match.group(2)
        if _panel_prefixed(url, prefix):
            return match.group(0)
        return "url(" + match.group(1) + prefix + url + match.group(1) + ")"

    return _PANEL_CSS_URL.sub(css, text)


def _panel_redirect(entry, location: str, target: str) -> str:
    resolved = urlsplit(urljoin(str(target), location))
    base = urlsplit(entry.data.upstream_url)
    if (resolved.scheme, resolved.netloc) == (base.scheme, base.netloc):
        if not resolved.path.startswith(base.path) or not safe_path(resolved.path):
            raise HTTPException(502, "Panel redirect leaves the configured base path")
        location = entry.panel_path + resolved.path[len(base.path):]
        if resolved.query:
            location += "?" + resolved.query
        if resolved.fragment:
            location += "#" + resolved.fragment
    return location


def websocket_origin_allowed(websocket):
    expected = str(websocket.base_url).replace("wss://", "https://", 1).replace("ws://", "http://", 1).rstrip("/")
    return websocket.headers.get("origin") in {None, expected}


async def read_panel_resource(upstream):
    chunks = []
    size = 0
    try:
        async for chunk in upstream.aiter_bytes():
            size += len(chunk)
            if size > 4 * 1024 * 1024:
                raise HTTPException(502, "Panel resource exceeds the rewrite size limit")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        await upstream.aclose()


def link_routes(registry: LinkRegistry, media) -> APIRouter:
    router = APIRouter()

    def key_for(owner_id: str, name: str) -> tuple[str, str]:
        if (not SEGMENT.fullmatch(owner_id) or not SEGMENT.fullmatch(name)
                or ".." in owner_id or ".." in name):
            raise HTTPException(404, "Invalid link key")
        return owner_id, name

    @router.get("/api/v1/panel-ready.js")
    async def panel_ready_script():
        return Response(
            "addEventListener('message',function(e){"
            "if(e.source!==parent||e.data?.type!=='robonix:panel-probe'||typeof e.data.nonce!=='string')return;"
            "parent.postMessage({type:'robonix:panel-ready',nonce:e.data.nonce},e.origin);"
            "});", media_type="text/javascript",
            headers={"cache-control": "public, max-age=3600"})

    @router.get("/api/v1/links")
    async def list_links(request: Request):
        return {"links": registry.directory(request.url.hostname or "")}

    @router.put("/api/v1/links/{owner_id}/{name}")
    async def register(owner_id: str, name: str, data: LinkInput, request: Request, authorization: str = Header("")):
        key = key_for(owner_id, name)
        entry = registry.register(key, data, authorization)
        return entry.public(request.url.hostname or "")

    @router.delete("/api/v1/links/{owner_id}/{name}", status_code=204)
    async def unregister(owner_id: str, name: str, authorization: str = Header("")):
        key = key_for(owner_id, name)
        registry.unregister(key, authorization)
        return Response(status_code=204)

    @router.api_route("/api/v1/media/{owner_id}/{name}/whep", methods=["POST", "PATCH", "DELETE"])
    async def whep(owner_id: str, name: str, request: Request, session: str = ""):
        entry = registry.live(key_for(owner_id, name))
        if not entry or entry.data.kind != "video":
            raise HTTPException(404, "Video link not found")
        media_url = entry.data.webrtc_url or media.webrtc_url(entry.data)
        if not media_url:
            raise HTTPException(404, "Video link not found")
        if request.method == "POST" and request.headers.get("content-type", "").split(";")[0].strip() != "application/sdp":
            raise HTTPException(415, "WHEP requires application/sdp")
        offer = await request.body()
        if request.method == "POST" and (not offer or len(offer) > 1_000_000):
            raise HTTPException(413, "Invalid WebRTC offer")
        try:
            target = media_url
            if request.method != "POST":
                if not session or not safe_path(session):
                    raise HTTPException(400, "Invalid WHEP session path")
                upstream_path = urlsplit(media_url).path
                session_root = upstream_path.rsplit("/", 1)[0] + "/"
                if not session.startswith(session_root):
                    raise HTTPException(400, "WHEP session path is outside the configured stream")
                target = str(httpx.URL(target).copy_with(path=session))
            upstream = await request.app.state.panel_http.request(
                request.method, target, content=offer,
                headers={key: request.headers[key] for key in ("content-type", "if-match")
                         if key in request.headers} | {"accept": "application/sdp"},
            )
        except httpx.HTTPError as exc:
            raise HTTPException(502, "WebRTC signaling upstream unavailable") from exc
        # Closing the peer can remove the session before DELETE arrives.
        if request.method == "DELETE" and upstream.status_code in {404, 410}:
            return Response(status_code=204, headers={"cache-control": "no-store"})
        if upstream.status_code not in ({200, 201} if request.method == "POST" else {200, 204}):
            raise HTTPException(502, f"WebRTC signaling upstream returned HTTP {upstream.status_code}")
        if request.method == "POST" and upstream.headers.get("content-type", "").split(";")[0].strip() != "application/sdp":
            raise HTTPException(502, "WebRTC signaling upstream returned an invalid answer")
        headers = {"cache-control": "no-store"}
        if upstream.headers.get("location"):
            resolved = urlsplit(urljoin(target, upstream.headers["location"]))
            base = urlsplit(media_url)
            if (resolved.scheme, resolved.netloc) != (base.scheme, base.netloc):
                raise HTTPException(502, "WHEP session escaped the configured upstream")
            if not resolved.path.startswith(urlsplit(media_url).path.rsplit("/", 1)[0] + "/"):
                raise HTTPException(502, "WHEP session escaped the configured upstream path")
            headers["location"] = f"/api/v1/media/{owner_id}/{name}/whep?session={quote(resolved.path, safe='')}"
        return Response(upstream.content, status_code=upstream.status_code,
                        media_type="application/sdp" if request.method == "POST" else None,
                        headers=headers)

    @router.api_route("/panels/{owner_id}/{name}/{path:path}",
                      methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def panel(owner_id: str, name: str, path: str, request: Request):
        entry = registry.live(key_for(owner_id, name))
        if not entry or not safe_path(path):
            raise HTTPException(404, "Panel or resource not found")
        target = httpx.URL(entry.data.upstream_url + quote(path, safe="/"))
        target = target.copy_with(query=request.scope["query_string"])
        headers = {key: request.headers[key] for key in (
            "accept", "range",
            "content-type", "authorization", "cookie", "accept-language",
            "x-requested-with",
        ) if key in request.headers}
        headers["x-forwarded-prefix"] = entry.panel_path.rstrip("/")
        headers["accept-encoding"] = "identity"
        payload = None if request.method in {"GET", "HEAD"} else await request.body()
        client = request.app.state.panel_http
        try:
            # Construct directly to avoid forwarding the shared client's cookie jar.
            upstream = await client.send(
                httpx.Request(request.method, target, headers=headers, content=payload),
                stream=True,
            )
        except httpx.HTTPError as exc:
            if "text/html" in request.headers.get("accept", ""):
                return HTMLResponse(
                    '<!doctype html><html lang="zh"><meta charset="utf-8">'
                    '<title>Panel temporarily unavailable</title>'
                    '<p>面板暂时不可用 · Panel temporarily unavailable</p></html>',
                    status_code=502, headers={"cache-control": "no-store"},
                )
            raise HTTPException(502, "Panel temporarily unavailable") from exc

        headers = {key: value for key, value in upstream.headers.items() if key in PANEL_HEADERS}
        headers["cache-control"] = "no-store"
        # Panels are embedded by design; an upstream that forbids framing would
        # otherwise render blank (and Chrome then denies storage to the frame).
        csp = headers.get("content-security-policy")
        if csp:
            kept = [part for part in csp.split(";")
                    if part.strip() and not part.strip().lower().startswith("frame-ancestors")]
            if kept:
                headers["content-security-policy"] = "; ".join(kept)
            else:
                headers.pop("content-security-policy", None)
        location = upstream.headers.get("location")
        if location and 300 <= upstream.status_code < 400:
            headers["location"] = _panel_redirect(entry, location, target)

        if request.method == "HEAD" or upstream.status_code in {204, 304}:
            await upstream.aclose()
            return Response(status_code=upstream.status_code, headers=headers)

        content_type = upstream.headers.get("content-type", "").lower()
        rewritable = ("text/html", "text/css", "javascript", "ecmascript")
        if upstream.status_code < 300 and any(kind in content_type for kind in rewritable):
            prefix = entry.panel_path.rstrip("/")
            try:
                raw = await asyncio.wait_for(read_panel_resource(upstream), timeout=10)
            except (TimeoutError, httpx.HTTPError) as exc:
                raise HTTPException(502, "Panel resource could not be read") from exc
            text = raw.decode("utf-8", "replace")
            if "text/html" in content_type:
                text = _rewrite_panel_html(text, prefix)
                media_type = "text/html; charset=utf-8"
            elif "text/css" in content_type:
                text = _rewrite_panel_css(text, prefix)
                media_type = "text/css; charset=utf-8"
            else:
                text = _rewrite_panel_js(text, prefix)
                media_type = "text/javascript; charset=utf-8"
            for key in ("content-length", "content-encoding", "content-range", "etag", "last-modified"):
                headers.pop(key, None)
            if "text/html" not in content_type:
                etag = '"' + hashlib.sha256(text.encode("utf-8")).hexdigest() + '"'
                headers["cache-control"] = upstream.headers.get("cache-control", "private, max-age=0, must-revalidate")
                headers["etag"] = etag
                if request.headers.get("if-none-match") == etag:
                    return Response(status_code=304, headers=headers)
            return Response(text.encode("utf-8"), status_code=upstream.status_code,
                            media_type=media_type, headers=headers)

        return PanelResponse(upstream, headers=headers)

    @router.websocket("/panels/{owner_id}/{name}/{path:path}")
    async def panel_websocket(websocket: WebSocket, owner_id: str, name: str, path: str):
        if not websocket_origin_allowed(websocket):
            await websocket.close(code=4403)
            return
        entry = registry.live(key_for(owner_id, name))
        if not entry or not safe_path(path):
            await websocket.close(code=4404)
            return

        upstream = httpx.URL(entry.data.upstream_url + quote(path, safe="/"))
        target = upstream.copy_with(scheme="wss" if upstream.scheme == "https" else "ws",
                                    query=websocket.scope["query_string"])
        headers = {
            "Origin": str(websocket.headers.get("origin", "")),
            "X-Forwarded-Prefix": entry.panel_path.rstrip("/"),
        }
        try:
            async with websocket_connect(str(target), additional_headers=headers,
                                         open_timeout=5, close_timeout=2) as upstream_ws:
                await websocket.accept()

                async def client_to_upstream():
                    while True:
                        message = await websocket.receive()
                        if message["type"] == "websocket.disconnect":
                            return
                        if message.get("text") is not None:
                            await upstream_ws.send(message["text"])
                        elif message.get("bytes") is not None:
                            await upstream_ws.send(message["bytes"])

                async def upstream_to_client():
                    async for message in upstream_ws:
                        if isinstance(message, str):
                            await websocket.send_text(message)
                        else:
                            await websocket.send_bytes(message)

                tasks = {asyncio.create_task(client_to_upstream()),
                         asyncio.create_task(upstream_to_client())}
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    try:
                        task.result()
                    except (WebSocketDisconnect, ConnectionClosed):
                        pass
        except (OSError, TimeoutError, ConnectionClosed):
            if websocket.application_state.value == "connected":
                await websocket.close(code=1011)

    @router.websocket("/api/v1/desktop/{owner_id}/{name}/ws")
    async def desktop(websocket: WebSocket, owner_id: str, name: str):
        if not websocket_origin_allowed(websocket):
            await websocket.close(code=4403)
            return
        entry = registry.live(key_for(owner_id, name))
        if not entry or entry.data.kind != "desktop":
            await websocket.close(code=4404)
            return
        target = httpx.URL(entry.data.upstream_url)
        try:
            reader, writer = await asyncio.open_connection(target.host, target.port)
        except (OSError, TimeoutError):
            await websocket.close(code=1011)
            return

        await websocket.accept()

        async def client_to_vnc():
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    return
                payload = message.get("bytes")
                if payload is None:
                    await websocket.close(code=1003)
                    return
                writer.write(payload)
                await writer.drain()

        async def vnc_to_client():
            while True:
                payload = await reader.read(65536)
                if not payload:
                    return
                await websocket.send_bytes(payload)

        tasks = {asyncio.create_task(client_to_vnc()), asyncio.create_task(vnc_to_client())}
        try:
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        except (WebSocketDisconnect, OSError, ConnectionClosed):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            if websocket.application_state.value == "connected":
                await websocket.close()

    return router
