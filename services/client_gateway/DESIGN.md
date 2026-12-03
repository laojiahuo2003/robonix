# Client Gateway design

## Responsibilities

Gateway owns the Link directory, upstream subscriptions, protocol bridges and
contract calls. Client owns presentation and interaction. Atlas supplies
provider, contract and channel information. Gateway consumes the Link set
assembled by `rbnx`; it does not scan deployment files or package caches.

The current launcher uses the Webots container and initializes ROS 2 for every
Gateway process. A transport-independent launcher is not implemented.

## Link declarations and lifecycle

Package `visualization.links` entries use package name plus entry name as their
identity. `rbnx` resolves host/port/path, submits `fixed_links` with deployment
provider IDs, and enables local media when RTSP entries require it. Duplicate
identities fail deployment/config validation. Change the package declaration
rather than adding a conflicting fixed entry.

Provider-associated Links are visible only while that provider is ACTIVE.
Successful discovery with no active providers clears those Links; Atlas failure
retains the last confirmed set and reports discovery failure. Visibility delay
includes Atlas heartbeat detection and Gateway's refresh interval. Fixed Links
without a provider association do not follow provider lifecycle. Runtime
registration uses owner credentials and expiring leases.

HTTP panels proxy GET, HEAD, POST, PUT, PATCH, DELETE and OPTIONS, plus WebSocket
connections. Gateway rewrites supported HTML/JS/CSS paths and same-upstream
redirects under `/panels/{owner}/{name}/`. This is not a general browser-origin
virtualization layer: arbitrary scripts, cookie paths and application origin
assumptions can still need package changes. HTML uses `no-store`; rewritten
JS/CSS retain upstream cache policy with an ETag for the rewritten body.

RTSP entries use supervised MediaMTX/FFmpeg or existing `webrtc_url` signaling.
The browser's media connection depends on advertised addresses and LAN UDP
reachability. VNC entries bridge binary WebSocket traffic to a configured TCP
endpoint. Media startup failure can prevent Gateway startup; process recovery
and failure isolation remain limited.

## HTTP route selection

Every HTTP Link publishes `direct_url`. Gateway preserves its upstream scheme,
port and path, replacing loopback/wildcard hosts with the request hostname.
An explicit override handles deployment-specific exposure. Host derivation
alone cannot establish browser reachability, iframe permission or exposed ports.

Studio persists Automatic / Direct / Proxy per Gateway and Link. Direct uses
the published URL; Proxy uses the Gateway panel path. Automatic currently
attempts Direct only for `direct_ready` pages. The parent sends
`{type:"robonix:panel-probe",nonce}` and accepts
`{type:"robonix:panel-ready",nonce}` only from the expected iframe and origin.
Without confirmation in four seconds it falls back once to Proxy. Cooperative
pages can load Gateway's `/api/v1/panel-ready.js` to reply. Pages without this
support default to Proxy in Automatic mode. `fixed_links` and registration can
set readiness/URL overrides; package aggregation does not carry them yet.

Polling preserves the selected frame and established route. Switching routes
reloads the page without replaying requests or transferring sessions between
origins. RTSP and VNC retain their bridges.

## Capability discovery and transport

Runtime discovery and the offline compatibility report share
`client_gateway/classification.py`. Report labels such as `velocity` describe
the runtime `twist` kind. The report estimates support from manifests and IDL;
it cannot establish runtime binding, readiness or physical behavior.

| Transport | Implemented modes | Reported unsupported |
|---|---|---|
| ROS 2 | rpc, topic_in, topic_out | Streaming RPC modes |
| gRPC | rpc, topic_in, topic_out, rpc_server_stream | client/bidirectional streams |
| MCP | rpc | Topic and streaming modes |

Discovery selects a supported declaration by ROS 2, gRPC, then MCP priority.
It does not retry a lower-priority transport when channel binding fails.
Failed/undecodable outputs remain in the catalog with a reason. Lifecycle
`*/driver` contracts are excluded.

Sources open lazily on their first read. An unused source is `idle`, and its
channel closes after `source_idle_ttl_s` without readers (default 15 seconds).
ROS 2 topics subscribe; gRPC topic_out uses a background long-lived reader with
reconnection backoff. Multiple views share that channel and latest sample.
gRPC topic_in opens one client-streaming call fed by a 64-message queue and
reconnects with the same backoff.

## Rendering and sample metadata

The default kind comes from message type, with a depth-image contract-name
exception and `fields` fallback. Source metadata advertises `render_kinds` and
`message_fields`. Source snapshot/binary/stream/ws routes accept `kind` and
JSON `mapping` overrides. Public dot paths map renderer fields; `$` selects a
nested message. Mapping is limited to 32 entries and 4096 characters. Invalid
or incompatible views return 422; no fresh sample returns 503.

Gateway retains the full message before truncating generic field previews.
Default and manual binary buffers are limited to 64 MiB and images to 16 megapixels. Each source
caches at most four rendered variants; changing kind does not refresh an old
sample or change a contract's access mode.

RGB uses MJPEG/JPEG. Gateway colorizes depth JPEG previews and also exposes raw
depth bytes. Point clouds, scans and grids use complete binary payloads.
IMU, pose, odometry, joints and fields advertise structured WebSocket updates;
Client can fall back to snapshots. Each binary response binds payload, layout,
sequence and reception time from the same Sample through `X-Gateway-Layout`,
`X-Gateway-Sequence` and `X-Gateway-Received-At` headers.

Reception time uses Gateway's monotonic clock. Sensor frame IDs/acquisition
stamps are preserved when supplied. Depth bounds use meters: 16UC1 has
`value_scale: 0.001`, 32FC1 has `value_scale: 1`; raw bytes are unchanged.
Coordinate transforms and clock-domain alignment are not implemented.

Rendering lives in `client_gateway/rendering.py`. A mapped view projects the
source's raw sample and keeps its original reception time and sequence. Views
own their encoding cache; the source owns the channel and reader.

## Calls and control

The catalog separates sources, controllers, queries, streams and unsupported entries.
Standard queries use an explicit built-in list; other RPCs and server streams require
a deployment-provided `read_only_contracts` entry. The operator must verify that
those implementations have no side effects.
`POST /api/v1/actions/{id}/invoke` and `/api/v1/rpc/{id}/call` are aliases.
Standard snapshot queries also expose `/api/v1/rpc/{id}/snapshot`.

Synchronous queries release their temporary channel. Discovery excludes long-running RPCs with status or cancel companions. The connected channel is checked again before dispatch.
Client uses the advertised `invoke_timeout_s` plus its relay margin.

Server-stream WebSockets accept a JSON request and forward JSON responses. They
have no whole-stream timeout. Cleanup runs after iterator completion or send
failure; browser disconnection while upstream is silent can delay release.

Continuous ROS 2 `twist_in` uses per-provider deployment velocity limits and
falls back to 0.25 m/s and 0.5 rad/s when none are configured. gRPC `move`
enforces bounded distance/angle and one action per press. Client initially
prefers a ready continuous controller and offers a selector when several are
available; selection is locked during teleoperation. Speed presets stay within
the controller's advertised limits. Normal release/focus loss sends zero velocity. Unexpected network/process loss depends on the chassis watchdog.

Motion ownership lives in `client_gateway/controls.py`, keyed by provider
and scoped to its Atlas registration. Discovery can rebuild a channel while
a failed stop is outstanding. With the same registration, the rebuilt
controller must publish zero successfully before accepting movement. An
unconfirmed bounded move remains blocked across rediscovery and is never
replayed. Gateway restart loses these in-memory records.

## Client integration

Client relays contract traffic through `/api/gateway/v1/*`, rewriting catalog
paths and checking same-origin writes. Perception is view-only; Control owns
motion. Perception uses read-only queries where needed. Generic input publishing
and write actions are not exposed.
Standard camera snapshot queries also have an on-demand Perception Capture view.
Studio uses HTTP routes or video/desktop viewers.
Each page refreshes its directory every two seconds while active.

With Gateway configured, Studio never falls back to port scanning on an empty
directory or a failed request. Without Gateway, Perception/Control request
configuration and Studio retains its legacy standalone scanner. That fallback
does not use Link registration or Automatic/Direct/Proxy selection.

## Resource and metadata handling

Gateway retains one latest raw sample per source. Depth preview JPEGs are
encoded on demand and cached per sample; raw depth reads do not encode a JPEG.
RGB sample intake is bounded by `camera_fps_max`, odometry by 20 Hz, other
source processing by 10 Hz; each MJPEG stream then paces itself at its `?fps=`
request (default `camera_fps`, capped by `camera_fps_max`) and encodes at
`?quality=` (default `camera_quality`, capped by `camera_quality_max`). These
bounds limit Gateway processing, not provider traffic. The catalog mirrors the
defaults and caps in `stream_limits`, and fresh RGB sources report the smoothed
arrival rate as `sample_rate_hz` so clients can stop offering rates the
provider cannot sustain.
JSON RPC previews cap protobuf input at 1 MiB before conversion and apply the
same field, array, nesting and text bounds after conversion.

Binary and snapshot responses carry an ETag scoped to source lifetime,
representation and sequence. Freshness is checked before returning 304.
Client forwards conditional headers and commits its view cache only after
decoding succeeds. A source replacement invalidates the old representation.

`GET /api/v1/joint-limits` reads the existing Soma YAML/URDF contracts through
SDK channels and caches finite limits for 30 seconds per provider registration.
Client exposes it at `/api/gateway/v1/joint-limits`; Perception does not need
a separate Client-to-Atlas connection for this metadata. Missing Soma returns
503 and joint values remain visible without limit bars.

Source and RPC WebSockets share `max_streams` with MJPEG. Downstream disconnects
cancel forwarding and close upstream channels even when no samples arrive.
Idle expiry invalidates in-flight callbacks before clearing retained data.
Rewritable panel resources are limited to 4 MiB and a 10 second total read;
streamed responses close their upstream on cancellation. FFmpeg stderr is
continuously drained into a bounded tail. Studio releases iframe probes,
WebRTC sessions and VNC connections on exit or Link removal.
