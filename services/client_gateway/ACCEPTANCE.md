# Gateway and Client acceptance

These criteria cover Gateway, Client and package Link aggregation. A passing
directory request establishes discovery only. Runtime readiness, physical
movement and media quality need separate observations.

## Regression criteria

### Directory and Studio

- Enabled packages contribute unique package/name Links through `rbnx`.
  Provider-associated entries disappear/return with ACTIVE state; Atlas outage
  preserves the last confirmed directory and reports discovery failure.
- Studio lists Gateway Links by stable ID. Empty and failed directories do
  not trigger the legacy scanner when Gateway is configured. Without Gateway,
  the standalone scanner remains available.
- HTTP pages and their assets, redirects, write requests and WebSockets work
  through Proxy. Direct uses the registered address supplied by Gateway.
  Loopback/wildcard host derivation preserves scheme, port and path; explicit
  overrides handle deployment-specific exposure.
- Automatic uses a cooperative direct page only after readiness from its exact
  frame/origin/nonce; after four seconds without confirmation it falls back
  once. Links without `direct_ready` use Proxy. Polling preserves established
  frames and route preferences survive reload. Switching does not replay work.
- Video/desktop directory refresh preserves an unchanged connection and retries
  failed connections. RTSP uses WebRTC signaling and VNC uses the binary bridge.

### Perception

- Every discovered subscribable output stays visible, including custom fields
  and unavailable/undecodable sources. Unsupported combinations carry a reason.
- Sources open on the first read, share an upstream subscription and close when
  idle. Provider disappearance, stale samples and recovery have visible states.
- Manual kind/mapping validates a fresh sample before saving. Invalid mappings
  report a reason and preserve the previous view. Automatic clears the override;
  another reader's choice is unaffected.
- Binary image/scan/grid/point-cloud data stays complete despite field-preview
  truncation. Each response's layout, sequence and timestamp match its payload.
  Depth bounds/legends use meters while retaining original raw bytes.
- Camera, map and status presets work alongside individual-source views.
  Switching sources or mappings cannot apply an older request to a new view.

### Control and calls

- Perception sends no motion. Control publishes only within advertised limits
  (configured or default); nonfinite/oversized commands and unavailable
  controllers are rejected.
- ROS 2 twist supports held keys, combined axes, release/focus/page-change stop.
  Bounded gRPC move performs one distance or angle step per press. Text inputs
  retain normal keyboard behavior. Continuous controllers have initial priority;
  users can select another ready controller before arming. Speed presets respect
  advertised limits and an armed controller cannot be switched.
- Read-only query APIs validate JSON objects and preserve errors; generic input
  publishing and write actions are not exposed.
  Browser writes pass through Client's same-origin relay. Query labels do not
  guarantee that an operation is side-effect free.
- Queries with status/cancel companions are excluded from the query catalog and rejected before dispatch.
- Standard camera snapshots retain the Perception Capture view; each capture
  performs one RPC. gRPC server streams forward request/response frames; unsupported stream
  modes cannot be invoked as unary calls.

## Latest local verification: 2026-11-29

- Gateway: 63 Python tests passed. Chassis feedback: 8 tests passed.
- Client: 141 Python tests and 13 subtests passed; 4 frontend unit tests passed.
- Desktop/mobile browser suite: 147 passed, 3 conditional skips. Six focused
  regressions also passed after the final scan/grid yaw and thumbnail changes.
- Five application E2E cases ran real Client and Gateway processes with
  controlled Atlas/provider channels and no browser request interception.
  They cover rendering preferences, Capture, conditional data, stale/recreated
  sources, provider inputs/errors, silent disconnects and stream capacity reuse.
- An isolated Webots driver completed a measured 0.09650 m backward step and
  14.60 degree turn through the browser. Both passed stopped-odometry checks.
  Cold depth and Capture also passed. The odometry reference point moved
  0.0353 m during the turn; strict drift-free rotation was not accepted.
- Real H264 on desktop/mobile passed continuous 320x240 decoding and explicit
  WHEP cleanup through Client/Gateway. The RTSP source was controlled test video.
- Real Soma limits returned through Gateway without Client-to-Atlas access.
- ESM bundles/shared chunks built and were included in the Client wheel.

The WSL simulation advanced at about 0.03-0.04 times wall speed. The Webots
example pairs `move_timeout_s: 75` with Gateway `action_timeout_s: 90`.
General defaults remain 25/30 seconds. Completion requires measured travel and
stopping; an insufficient budget returns an error and zero velocity.

Single-browser 15-second samples measured Gateway CPU at 1.59% of one core
when cold/idle, 5.57% for RGB, 5.51% for depth and 8.43% for the combined map.
Gateway RSS averaged 101.7/144.8/149.4/166.5 MiB respectively. After 12 view
switches and idle expiry all 15 sources returned to idle. These samples do not
establish long-running or multi-user capacity, or a hard process RSS ceiling.

The primary deployment was not restarted. No code was committed or pushed,
and remote CI was not run. The paired-revision integration workflow and local
commands are documented in Client CONTRIBUTING.md.

## Pending deployment acceptance

- Independent Client machine over LAN, including proxy WebSockets and control.
- Real VNC framebuffer updates, physical-camera RTSP compatibility and recovery.
- Hardware GPU rendering and sustained multi-reader/resource pressure.
- Graceful stop/crash/provider restore and Atlas outage/recovery latency.
- Abrupt process/network loss and the real chassis watchdog.
- Spatial/time alignment and lower-priority transport fallback remain limited.
