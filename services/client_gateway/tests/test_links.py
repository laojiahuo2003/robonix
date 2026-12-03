import unittest
import asyncio
import tempfile
from threading import Event, Thread
from urllib.parse import urlsplit
from pathlib import Path

import httpx
import asyncio
from fastapi.testclient import TestClient
from websockets.sync.server import serve

from client_gateway.app import create_app
from client_gateway.capabilities import Capabilities
from client_gateway.config import GatewayConfig


class TestLinks(unittest.TestCase):
    def test_provider_visibility_preserves_fixed_link_ownership(self):
        config = GatewayConfig(fixed_links=[{"owner_id": "studio", "name": "panel",
            "provider_id": "mapping", "title": "Map", "upstream_url": "http://mapping/"}],
            owner_tokens={"studio": "test"}, allowed_upstreams=["http://mapping/"])
        app = create_app(config, Capabilities(None, "test", config))
        with TestClient(app, headers={"Authorization": "Bearer test"}) as client:
            registry = app.state.link_registry
            assert client.get("/api/v1/links").json()["links"] == []
            path = "/api/v1/links/studio/panel"
            assert client.put(path, json={"title": "Map", "upstream_url": "http://mapping/"}).status_code == 403
            assert client.delete(path).status_code == 403
            registry.set_active_providers({"mapping"})
            assert client.get("/api/v1/links").json()["links"][0]["id"] == "studio/panel"

    def test_registered_http_addresses_are_published_without_client_input(self):
        upstreams = ["http://127.0.0.1:8091/map/", "http://localhost:8092/scene/",
                     "http://[::1]:8093/view/", "http://0.0.0.0:8094/",
                     "https://metrics.local:8443/dashboard/"]
        config = GatewayConfig(fixed_links=[{
            "owner_id":"registered", "name":str(index), "title":"Panel", "upstream_url":url,
        } for index,url in enumerate(upstreams)])
        app = create_app(config, Capabilities(None, "test", config))
        with TestClient(app, base_url="http://192.0.2.20:7870") as client:
            links = client.get("/api/v1/links").json()["links"]
            self.assertEqual([link["direct_url"] for link in links], [
                "http://192.0.2.20:8091/map/", "http://192.0.2.20:8092/scene/",
                "http://192.0.2.20:8093/view/", "http://192.0.2.20:8094/",
                "https://metrics.local:8443/dashboard/",
            ])
        with TestClient(app, base_url="http://gateway:7870") as client:
            link = client.get("/api/v1/links", headers={"host":"[2001:db8::20]:7870"}).json()["links"][2]
            self.assertEqual(link["direct_url"], "http://[2001:db8::20]:8093/view/")

    def test_explicit_direct_url_and_transformed_assets_revalidate(self):
        config = GatewayConfig(fixed_links=[{
            "owner_id": "owner", "name": "web", "title": "Web",
            "upstream_url": "http://127.0.0.1:9999/",
            "direct_url": "http://robot.local:8091/", "direct_ready": True,
        }])
        def upstream(request):
            return httpx.Response(200, content=b'fetch("/static/data")', headers={
                "content-type": "text/javascript", "cache-control": "public, max-age=60"})
        app = create_app(config, Capabilities(None, "test", config), panel_transport=httpx.MockTransport(upstream))
        with TestClient(app) as client:
            link = client.get("/api/v1/links").json()["links"][0]
            self.assertEqual(link["direct_url"], "http://robot.local:8091/")
            self.assertTrue(link["direct_ready"])
            path = link["panel_path"] + "app.js"
            first = client.get(path)
            self.assertIn("/panels/owner/web/static/data", first.text)
            self.assertEqual(first.headers["cache-control"], "public, max-age=60")
            self.assertEqual(client.get(path, headers={"if-none-match": first.headers["etag"]}).status_code, 304)
            self.assertEqual(client.get("/api/v1/panel-ready.js").status_code, 200)

    def test_rtsp_video_url_can_be_derived_by_the_managed_media_supervisor(self):
        from client_gateway.media import MediaSupervisor

        config = GatewayConfig(
            media_enabled=True,
            media_signaling_base="http://127.0.0.1:8889",
            fixed_links=[{
                "owner_id": "camera.package", "name": "front", "title": "Front",
                "kind": "video", "upstream_url": "rtsp://camera.local:554/front",
            }],
        )
        media = MediaSupervisor(config, config.fixed_links)
        self.assertEqual(media.webrtc_url(config.fixed_links[0]),
                         "http://127.0.0.1:8889/rbnx_camera_package_front/whep")
        self.assertEqual(media.status()["state"], "unavailable")

    def test_media_supervisor_reaps_converter_and_server_processes(self):
        from client_gateway.media import MediaSupervisor

        class Process:
            def __init__(self):
                self.returncode = None
                self.terminated = False

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            async def wait(self):
                return self.returncode

        config = GatewayConfig(media_enabled=True, fixed_links=[{
            "owner_id": "owner", "name": "front", "title": "Front",
            "kind": "video", "upstream_url": "rtsp://camera.local:554/front",
        }])
        media = MediaSupervisor(config, config.fixed_links)
        server, publisher = Process(), Process()
        media.process = server
        media.publishers["owner/front"] = publisher
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            media.config_path = Path(handle.name)
        path = media.config_path
        asyncio.run(media.close())
        self.assertTrue(server.terminated)
        self.assertTrue(publisher.terminated)
        self.assertFalse(path.exists())

    def test_vnc_websocket_bridge_forwards_binary_frames(self):
        import socket
        import struct

        upstream_ready = Event()
        observed = {}

        def vnc_server(sock):
            connection, _ = sock.accept()
            with connection:
                connection.sendall(b"RFB 003.008\n")
                observed["client"] = connection.recv(12)
                upstream_ready.set()
                connection.sendall(b"\x01\x01")
                observed["security"] = connection.recv(2)

        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        thread = Thread(target=vnc_server, args=(server,), daemon=True)
        thread.start()
        config = GatewayConfig(fixed_links=[{
            "owner_id": "desktop.package", "name": "office", "title": "Office",
            "kind": "desktop", "upstream_url": f"tcp://127.0.0.1:{server.getsockname()[1]}",
        }])
        app = create_app(config, Capabilities(None, "test", config))
        try:
            with TestClient(app) as client:
                link = client.get("/api/v1/links").json()["links"][0]
                self.assertEqual(link["kind"], "desktop")
                self.assertEqual(link["desktop_path"], "/api/v1/desktop/desktop.package/office/ws")
                with client.websocket_connect(link["desktop_path"]) as websocket:
                    self.assertEqual(websocket.receive_bytes(), b"RFB 003.008\n")
                    websocket.send_bytes(b"RFB 003.008\n")
                    self.assertEqual(websocket.receive_bytes(), b"\x01\x01")
                    websocket.send_bytes(b"\x01\x00")
            self.assertTrue(upstream_ready.wait(2))
            self.assertEqual(observed, {"client": b"RFB 003.008\n", "security": b"\x01\x00"})
        finally:
            server.close()
            thread.join(timeout=2)

    def test_whep_sdp_proxy_and_video_directory(self):
        seen = []

        def upstream(request):
            seen.append(request)
            if request.method == "POST":
                return httpx.Response(201, content=b"v=0\r\nanswer", headers={
                    "content-type": "application/sdp", "location": "/front/session/1",
                })
            return httpx.Response(204)

        config = GatewayConfig(fixed_links=[{
            "owner_id": "camera.package", "name": "front", "title": "Front camera",
            "kind": "video", "webrtc_url": "http://media.local:8889/front/whep",
            "upstream_url": "rtsp://camera.local:554/front",
        }])
        app = create_app(config, Capabilities(None, "test", config), panel_transport=httpx.MockTransport(upstream))
        with TestClient(app) as client:
            link = client.get("/api/v1/links").json()["links"][0]
            self.assertEqual(link["kind"], "video")
            self.assertEqual(link["media_path"], "/api/v1/media/camera.package/front/whep")
            response = client.post(link["media_path"], content=b"v=0\r\noffer",
                                   headers={"content-type": "application/sdp"})
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.headers["content-type"], "application/sdp")
            self.assertEqual(response.content, b"v=0\r\nanswer")
            self.assertEqual(seen[0].content, b"v=0\r\noffer")
            self.assertEqual(response.headers["location"],
                             "/api/v1/media/camera.package/front/whep?session=%2Ffront%2Fsession%2F1")
            session_url = response.headers["location"]
            self.assertEqual(client.patch(session_url, content=b"candidate",
                                          headers={"content-type": "application/trickle-ice-sdpfrag"}).status_code, 204)
            self.assertEqual(seen[-1].method, "PATCH")
            self.assertEqual(seen[-1].url.path, "/front/session/1")
            self.assertEqual(client.patch(link["media_path"] + "?session=%2Fadmin",
                                          content=b"candidate").status_code, 400)
            self.assertEqual(client.post(link["media_path"], content=b"bad",
                                         headers={"content-type": "text/plain"}).status_code, 415)

    def test_fixed_link_lifecycle_filter_and_duplicate_rejection(self):
        config = GatewayConfig(fixed_links=[{
            "owner_id": "demo.package", "name": "viewer", "title": "Viewer",
            "provider_id": "demo_instance", "upstream_url": "http://camera/viewer/",
        }])
        app = create_app(config, Capabilities(None, "test", config))
        with TestClient(app) as client:
            registry = app.state.link_registry
            self.assertEqual(client.get("/api/v1/links").json()["links"], [])
            registry.set_active_providers({"demo_instance"})
            self.assertEqual(len(client.get("/api/v1/links").json()["links"]), 1)
            registry.set_active_providers(set())
            self.assertEqual(client.get("/api/v1/links").json()["links"], [])
            registry.set_active_providers({"demo_instance"})
            self.assertEqual(len(client.get("/api/v1/links").json()["links"]), 1)

        with self.assertRaisesRegex(ValueError, "Duplicate fixed Link"):
            GatewayConfig(fixed_links=[{
                "owner_id": "demo.package", "name": "viewer", "title": "One",
                "upstream_url": "http://camera/one/",
            }, {
                "owner_id": "demo.package", "name": "viewer", "title": "Two",
                "upstream_url": "http://camera/two/",
            }])

    def test_websocket_panel_forwards_text_binary_and_query(self):
        ready = Event()
        observed = {}

        def upstream_handler(websocket):
            observed["path"] = urlsplit(websocket.request.path).path
            observed["query"] = urlsplit(websocket.request.path).query
            observed["prefix"] = websocket.request.headers.get("x-forwarded-prefix")
            observed["text"] = websocket.recv()
            websocket.send("reply:" + observed["text"])
            observed["binary"] = websocket.recv()
            websocket.send(observed["binary"] + b"!")

        server = serve(upstream_handler, "127.0.0.1", 0)
        thread = Thread(target=lambda: (ready.set(), server.serve_forever()), daemon=True)
        thread.start()
        self.assertTrue(ready.wait(2))
        port = server.socket.getsockname()[1]
        config = GatewayConfig(
            allowed_upstreams=[f"http://127.0.0.1:{port}/panel/"],
            fixed_links=[{"owner_id": "owner", "name": "panel", "title": "Panel",
                          "upstream_url": f"http://127.0.0.1:{port}/panel/"}],
        )
        app = create_app(config, Capabilities(None, "test", config))
        try:
            with TestClient(app) as client:
                with client.websocket_connect("/panels/owner/panel/socket?token=a%2Fb") as ws:
                    ws.send_text("hello")
                    self.assertEqual(ws.receive_text(), "reply:hello")
                    ws.send_bytes(b"frame")
                    self.assertEqual(ws.receive_bytes(), b"frame!")
            self.assertEqual(observed, {
                "path": "/panel/socket", "query": "token=a%2Fb",
                "prefix": "/panels/owner/panel", "text": "hello", "binary": b"frame",
            })
        finally:
            server.shutdown()
            thread.join(timeout=2)

    def test_registration_replacement_and_expiry(self):
        now = [0.0]
        upstream_requests = []

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"resource"

        def upstream(request):
            upstream_requests.append(request)
            if request.url.path.endswith("/redirect"):
                return httpx.Response(302, stream=Body(), headers={"location": "/panel/end?a=1"})
            if request.url.path.endswith("/down"):
                raise httpx.ConnectError("upstream stopped")
            if request.url.path.endswith("/framed"):
                return httpx.Response(200, stream=Body(), headers={
                    "content-type": "text/html",
                    "content-security-policy": "default-src 'self'; frame-ancestors 'none'",
                })
            return httpx.Response(200, stream=Body(), headers={"content-type": "text/plain"})

        config = GatewayConfig(
            owner_tokens={"owner": "secret"},
            allowed_upstreams=["http://first/panel/", "http://second/panel/"],
            fixed_links=[{"owner_id": "owner", "name": "static", "title": "Static",
                          "upstream_url": "http://first/panel/"}],
        )
        app = create_app(config, Capabilities(None, "test", config), clock=lambda: now[0],
                         panel_transport=httpx.MockTransport(upstream))
        with TestClient(app, follow_redirects=False) as client:
            link = "/api/v1/links/owner/panel"
            panel = "/panels/owner/panel/"
            auth = {"authorization": "Bearer secret"}
            data = {"title": "First", "upstream_url": "http://first/panel"}
            self.assertEqual(client.put(link, json=data).status_code, 401)
            self.assertEqual(client.put(link.replace("owner", "other"), headers=auth, json=data).status_code, 403)
            self.assertEqual(client.put(link, headers=auth, json={**data, "upstream_url": "http://else/"}).status_code, 403)
            self.assertEqual(client.delete("/api/v1/links/owner/static", headers=auth).status_code, 403)
            result = client.put(link, headers=auth, json=data).json()
            self.assertEqual(result, {"id": "owner/panel", "title": "First", "tags": [],
                                      "panel_path": panel, "kind": "http",
                                      "direct_url": "http://first/panel/", "direct_ready": False})
            self.assertEqual(client.get(panel + "a?q=1&q=2").content, b"resource")
            self.assertEqual(upstream_requests[-1].url.query, b"q=1&q=2")
            self.assertEqual(client.head(panel + "a").content, b"")
            self.assertEqual(client.post(panel).status_code, 200)
            self.assertEqual(upstream_requests[-1].method, "POST")
            framed = client.get(panel + "framed")
            self.assertEqual(framed.headers.get("content-security-policy"), "default-src 'self'")
            self.assertNotIn("frame-ancestors", client.get(panel + "framed").text)
            self.assertIn("importmap", client.get(panel + "framed").text)
            self.assertEqual(client.get(panel + "redirect").headers["location"], panel + "end?a=1")
            self.assertEqual(client.get(panel + "down").status_code, 502)
            now[0] = 25
            changed = client.put(link, headers=auth, json={**data, "upstream_url": "http://second/panel/"}).json()
            self.assertEqual(changed["id"], result["id"])
            now[0] = 31
            self.assertEqual(client.get(panel).status_code, 200)
            self.assertEqual(upstream_requests[-1].url.host, "second")
            self.assertEqual(len(client.get("/api/v1/links").json()["links"]), 2)
            now[0] = 55
            self.assertEqual(client.get(panel).status_code, 404)
            self.assertEqual(len(client.get("/api/v1/links").json()["links"]), 1)
            self.assertEqual(client.put(link, headers=auth, json=data).status_code, 200)
            self.assertEqual(client.delete(link, headers=auth).status_code, 204)
            self.assertEqual(client.delete(link, headers=auth).status_code, 204)
            self.assertEqual(client.get(panel).status_code, 404)

    def test_package_namespaced_link_ids_and_encoded_traversal(self):
        config = GatewayConfig(fixed_links=[{
            "owner_id": "robonix.primitive.lite3.sim.camera",
            "name": "viewer-v2", "title": "Camera",
            "upstream_url": "http://camera/viewer/",
        }])
        app = create_app(config, Capabilities(None, "test", config))
        with TestClient(app) as client:
            links = client.get("/api/v1/links").json()["links"]
            self.assertEqual(links[0]["id"], "robonix.primitive.lite3.sim.camera/viewer-v2")
            panel = "/panels/robonix.primitive.lite3.sim.camera/viewer-v2/"
            self.assertEqual(client.get(panel + "%2e%2e/secret").status_code, 404)
            self.assertEqual(client.get(panel.replace("viewer-v2", "bad..name") + "secret").status_code, 404)


def test_oversized_rewritten_resource_closes_upstream():
    from fastapi import HTTPException
    from client_gateway.links import read_panel_resource
    from types import SimpleNamespace
    import pytest
    closed = []
    async def chunks():
        for _ in range(5):
            yield b"x" * (1024 * 1024)
    async def close():
        closed.append(True)
    async def run():
        with pytest.raises(HTTPException) as error:
            await read_panel_resource(SimpleNamespace(aiter_bytes=chunks, aclose=close))
        assert error.value.status_code == 502
        assert closed == [True]
    asyncio.run(run())


def test_whep_delete_accepts_an_already_closed_session_but_keeps_path_validation():
    for status in (404, 410):
        config = GatewayConfig(fixed_links=[{"owner_id": "camera", "name": "front", "title": "Front",
            "kind": "video", "upstream_url": "rtsp://camera/front", "webrtc_url": "http://media/front/whep"}])
        app = create_app(config, Capabilities(None, "test", config),
                         panel_transport=httpx.MockTransport(lambda request: httpx.Response(status)))
        with TestClient(app) as client:
            assert client.delete("/api/v1/media/camera/front/whep?session=%2Ffront%2Fwhep%2Fsession").status_code == 204
            assert client.delete("/api/v1/media/camera/front/whep?session=%2Fother%2Fsession").status_code == 400
            assert client.delete("/api/v1/media/camera/front/whep").status_code == 400
