from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from contextlib import asynccontextmanager
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, FiniteFloat

from .capabilities import BINARY_TYPES, Capabilities
from .errors import CommandError
from .config import GatewayConfig
from .link_registry import LinkRegistry
from .links import link_routes
from .media import MediaSupervisor

NO_STORE = {"Cache-Control": "no-store"}


async def send_until_disconnect(websocket: WebSocket, send):
    async def disconnected():
        while True:
            if (await websocket.receive())["type"] == "websocket.disconnect":
                return

    tasks = [asyncio.create_task(send()), asyncio.create_task(disconnected())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class Velocity(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    linear_x: FiniteFloat
    linear_y: FiniteFloat = 0.0
    angular_z: FiniteFloat


class Move(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    forward_m: FiniteFloat = 0.0
    rotate_deg: FiniteFloat = 0.0


def create_app(config: GatewayConfig, capabilities: Capabilities, *, clock=None, panel_transport=None, transforms=None):
    @asynccontextmanager
    async def lifespan(app):
        stop = asyncio.Event()
        async with httpx.AsyncClient(transport=panel_transport, trust_env=False, timeout=5) as client:
            app.state.panel_http = client
            media = app.state.media
            if transforms is not None:
                await asyncio.to_thread(transforms.start)
            await media.start()
            refresh = asyncio.create_task(capabilities.run(stop))
            try:
                yield
            finally:
                stop.set()
                await refresh
                await media.close()
                if transforms is not None:
                    await asyncio.to_thread(transforms.close)

    app = FastAPI(title="Robonix Client Gateway", lifespan=lifespan)
    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Inputs can contain NaN or Infinity, which a JSON error cannot echo.
        errors = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(CommandError)
    async def command_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    media = MediaSupervisor(config, config.fixed_links)
    registry = LinkRegistry(config, clock) if clock is not None else LinkRegistry(config)
    app.state.media = media
    app.state.link_registry = registry
    capabilities.on_provider_update = registry.set_active_providers
    app.include_router(link_routes(registry, media))
    streams = 0

    @app.get("/api/v1/transforms")
    async def transform(source_frame: str, target_frame: str, sec: int, nanosec: int):
        for frame in (source_frame, target_frame):
            if len(frame) > 200 or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_/.-]*", frame):
                raise HTTPException(422, "Invalid coordinate frame")
        if sec < 0 or not 0 <= nanosec < 1_000_000_000 or (sec == 0 and nanosec == 0):
            raise HTTPException(422, "A valid sample timestamp is required")
        if transforms is None:
            raise HTTPException(503, "Coordinate transforms are unavailable")
        return await asyncio.to_thread(transforms.lookup, source_frame, target_frame, sec, nanosec)

    @app.get("/api/v1/joint-limits")
    async def joint_limits():
        return await asyncio.to_thread(capabilities.joint_limits)

    @asynccontextmanager
    async def websocket_slot(websocket):
        nonlocal streams
        if streams >= config.max_streams:
            await websocket.close(code=1013, reason="Stream capacity reached")
            yield False
            return
        streams += 1
        try:
            yield True
        finally:
            streams -= 1

    @app.get("/api/v1/catalog")
    async def catalog():
        return capabilities.catalog()

    @app.get("/api/v1/health")
    async def health():
        current = capabilities.catalog()
        return {
            "atlas": "ok" if current["discovery_ok"] else "unavailable",
            "media": media.status(),
            "sources": {entry["id"]: entry["status"] for entry in current["sources"]},
            "controllers": {entry["id"]: entry["status"] for entry in current["controllers"]},
        }

    async def activate_source(ident: str, wait_s: float = 2.5):
        """Sources are lazy: the first consumer opens them."""
        entry = await asyncio.to_thread(capabilities.activate, ident)
        if entry is None:
            raise HTTPException(404, "Unknown source")
        if wait_s > 0 and entry.channel is not None:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + wait_s
            while entry.fresh_sample() is None and entry.raw_sample is None and loop.time() < deadline:
                entry.last_access = time.monotonic()
                await asyncio.sleep(0.05)
        return entry

    async def render_source(entry, kind, mapping):
        return await asyncio.to_thread(entry.rendered, kind, mapping)

    def unavailable_sample(entry):
        state = entry.public(capabilities.discovery_ok)
        return JSONResponse({"detail": state.get("reason") or "No fresh sample",
                             "status": state["status"], "sample_age_s": state.get("sample_age_s"),
                             "decode_error": state.get("decode_error", "")}, status_code=503)

    def sample_headers(sample):
        return NO_STORE | {"X-Gateway-Sequence": str(sample.sequence),
                           "X-Gateway-Received-At": str(sample.received_at)} | (
            {"X-Gateway-Layout": json.dumps(sample.layout)} if sample.layout is not None else {})

    def conditional_headers(request, source, sample, kind, mapping):
        value = f"{source.etag_prefix}\0{kind or source.binding.kind}\0{kind}\0{mapping}\0{sample.sequence}"
        etag = 'W/"' + hashlib.sha256(value.encode()).hexdigest() + '"'
        headers = {**sample_headers(sample), "ETag": etag}
        conditions = {item.strip().removeprefix("W/") for item in request.headers.get("if-none-match", "").split(",")}
        return headers, '*' in conditions or etag.removeprefix("W/") in conditions

    @app.get("/api/v1/sources/{ident}/snapshot")
    async def snapshot(ident: str, request: Request, kind: str = "", mapping: str = ""):
        original = await activate_source(ident)
        view = await render_source(original, kind, mapping)
        sample = original.fresh_sample(view)
        if sample is None:
            return unavailable_sample(original)
        headers, unchanged = conditional_headers(request, original, sample, kind, mapping)
        if unchanged:
            return Response(status_code=304, headers=headers)
        if view.kind == "rgb":
            # Encoding happens off the event loop so a slow frame cannot stall
            # the other endpoints.
            frame = await asyncio.to_thread(view.camera_frame, sample, config.camera_quality)
            if frame is None:
                return unavailable_sample(original)
            return Response(frame, media_type="image/jpeg", headers=headers)
        if view.kind == "depth":
            sample = await asyncio.to_thread(view.depth_sample, sample, preview=True)
            return Response(sample[1][0], media_type="image/jpeg",
                            headers={**sample_headers(sample), "ETag": headers["ETag"]})
        if view.kind in {"pointcloud", "scan2d", "occupancy_grid"}:
            query = urlencode({key: value for key, value in (("kind", kind), ("mapping", mapping)) if value})
            binary_path = f"/api/v1/sources/{ident}/binary" + ("?" + query if query else "")
            return JSONResponse({"binary_path": binary_path,
                                 "data_type": BINARY_TYPES[view.kind],
                                 "binary_layout": sample.layout,
                                 "sequence": sample.sequence,
                                 "data_size": len(sample[1])}, headers=headers)
        return JSONResponse(sample[1], headers=headers)

    @app.get("/api/v1/sources/{ident}/binary")
    async def binary_snapshot(ident: str, request: Request, kind: str = "", mapping: str = ""):
        original = await activate_source(ident)
        view = await render_source(original, kind, mapping)
        if view.kind not in {"pointcloud", "scan2d", "occupancy_grid", "depth"}:
            raise HTTPException(404, "Unknown binary source")
        sample = original.fresh_sample(view)
        if sample is None:
            return unavailable_sample(original)
        headers, unchanged = conditional_headers(request, original, sample, kind, mapping)
        if unchanged:
            return Response(status_code=304, headers=headers)
        if view.kind == "depth":
            sample = await asyncio.to_thread(view.depth_sample, sample)
        payload = sample[1][1] if view.kind == "depth" else sample[1]
        return Response(payload, media_type="application/octet-stream", headers={**sample_headers(sample), "ETag": headers["ETag"]})

    @app.websocket("/api/v1/sources/{ident}/ws")
    async def source_stream(websocket: WebSocket, ident: str):
        async with websocket_slot(websocket) as allowed:
            if not allowed:
                return
            original = await asyncio.to_thread(capabilities.activate, ident)
            try:
                view = await render_source(original, websocket.query_params.get("kind", ""),
                                            websocket.query_params.get("mapping", "")) if original else None
            except CommandError as exc:
                await websocket.close(code=4400, reason=str(exc)[:120])
                return
            if view is None or view.kind not in {"imu", "pose", "odometry", "joints", "fields"}:
                await websocket.close(code=4404)
                return
            await websocket.accept()
            async def send_samples():
                sample = None
                while capabilities.source(ident) is original:
                    original.last_access = time.monotonic()
                    try:
                        view = await render_source(original, websocket.query_params.get("kind", ""),
                                                    websocket.query_params.get("mapping", ""))
                    except CommandError as exc:
                        if exc.status != 503:
                            await websocket.close(code=4400, reason=str(exc)[:120])
                            return
                        await asyncio.sleep(0.05)
                        continue
                    current = original.fresh_sample(view)
                    if current is not None and current is not sample:
                        sample = current
                        await websocket.send_json(current[1])
                    await asyncio.sleep(0.05)
            try:
                await send_until_disconnect(websocket, send_samples)
            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                try:
                    await websocket.close()
                except RuntimeError:
                    pass

    @app.get("/api/v1/sources/{ident}/stream")
    async def stream(ident: str, kind: str = "", mapping: str = "",
                     fps: float = 0, quality: int = 0):
        nonlocal streams
        if streams >= config.max_streams:
            raise HTTPException(503, "Camera stream capacity reached")
        original = await activate_source(ident, 3.0)
        view = await render_source(original, kind, mapping)
        if view.kind != "rgb":
            raise HTTPException(404, "Unknown camera stream")
        if original.fresh_sample(view) is None:
            return unavailable_sample(original)
        if streams >= config.max_streams:
            raise HTTPException(503, "Camera stream capacity reached")
        streams += 1
        # ?fps= and ?quality= are per-stream requests bounded by the deployment
        # caps; omitted values fall back to the configured defaults.
        rate = min(fps if fps > 0 else config.camera_fps, config.camera_fps_max)
        quality = min(quality if quality > 0 else config.camera_quality, config.camera_quality_max)

        async def frames():
            last = None
            while capabilities.source(ident) is original:
                original.last_access = time.monotonic()
                try:
                    view = await render_source(original, kind, mapping)
                except CommandError:
                    break
                sample = original.fresh_sample(view)
                if sample is None:
                    break
                if sample is not last:
                    last = sample
                    frame = await asyncio.to_thread(view.camera_frame, sample, quality)
                    if frame is None:
                        break
                    yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                           + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                await asyncio.sleep(1 / rate)

        class CameraResponse(StreamingResponse):
            async def __call__(self, scope, receive, send):
                nonlocal streams
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    streams -= 1

        return CameraResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame",
                              headers=NO_STORE)

    def control_id(request):
        owner = request.headers.get("x-robonix-control-id", "")
        if owner and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", owner):
            raise HTTPException(422, "Invalid control ID")
        return owner

    @app.post("/api/v1/controllers/{ident}/command", status_code=204)
    async def command(ident: str, velocity: Velocity, request: Request):
        if request.headers.get("origin") or request.headers.get("sec-fetch-site"):
            raise HTTPException(403, "Send browser commands through the Robonix Client")
        await asyncio.to_thread(capabilities.publish, ident, velocity.linear_x, velocity.angular_z, control_id(request), velocity.linear_y,
                                registration=request.headers.get("x-robonix-registration-id"))
        return Response(status_code=204)

    @app.post("/api/v1/controllers/{ident}/move", status_code=204)
    async def move(ident: str, command: Move, request: Request):
        if request.headers.get("origin") or request.headers.get("sec-fetch-site"):
            raise HTTPException(403, "Send browser commands through the Robonix Client")
        await asyncio.to_thread(capabilities.move, ident, command.forward_m, command.rotate_deg, control_id(request),
                                registration=request.headers.get("x-robonix-registration-id"))
        return Response(status_code=204)

    @app.post("/api/v1/actions/{ident}/invoke")
    async def invoke_action(ident: str, request: Request):
        if request.headers.get("origin") or request.headers.get("sec-fetch-site"):
            raise HTTPException(403, "Send browser actions through the Robonix Client")
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(422, "Action request must be JSON") from exc
        if not isinstance(body, dict):
            raise HTTPException(422, "Action request must be an object")
        result = await asyncio.to_thread(capabilities.invoke, ident, body)
        return JSONResponse(result, headers=NO_STORE)

    @app.post("/api/v1/rpc/{ident}/call")
    async def rpc_call(ident: str, request: Request):
        return await invoke_action(ident, request)

    stream_end = object()

    def next_stream_item(iterator):
        # StopIteration cannot cross an asyncio Future: convert the stream end
        # into a sentinel before handing the value back to the event loop.
        try:
            return next(iterator)
        except StopIteration:
            return stream_end

    @app.websocket("/api/v1/rpc/{ident}/stream")
    async def rpc_stream(websocket: WebSocket, ident: str):
        if websocket.headers.get("origin") or websocket.headers.get("sec-fetch-site"):
            await websocket.close(code=4403)
            return
        async with websocket_slot(websocket) as allowed:
            if not allowed:
                return
            await websocket.accept()
            try:
                request = await asyncio.wait_for(websocket.receive_json(), timeout=10)
            except Exception:
                await websocket.close(code=4400)
                return
            if not isinstance(request, dict):
                await websocket.close(code=4400)
                return
            channel = None
            try:
                channel, iterator = await asyncio.to_thread(
                    capabilities.open_stream, ident, request)
            except CommandError as exc:
                await websocket.close(code=4400 if exc.status == 422 else 4404, reason=str(exc))
                return
            async def send_items():
                while True:
                    item = await asyncio.to_thread(next_stream_item, iterator)
                    if item is stream_end:
                        break
                    await websocket.send_json(capabilities.jsonable(item))
            try:
                await send_until_disconnect(websocket, send_items)
            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                if channel is not None:
                    try:
                        await asyncio.to_thread(channel.close, timeout=2)
                    except Exception:
                        pass
                try:
                    await websocket.close()
                except Exception:
                    pass

    @app.get("/api/v1/rpc/{ident}/snapshot")
    async def rpc_snapshot(ident: str):
        result = await asyncio.to_thread(capabilities.snapshot_query, ident)
        headers = dict(NO_STORE)
        if result.get("layout"):
            headers["X-Gateway-Layout"] = json.dumps(result["layout"], separators=(",", ":"))
        return Response(result["body"], media_type=result["media_type"], headers=headers)

    return app
