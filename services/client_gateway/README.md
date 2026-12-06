# Client Gateway

Client Gateway runs beside a Robonix deployment and provides its Link directory,
HTTP panel proxy, capability samples and control forwarding. Robonix Client
renders these in Studio, Perception and Control. Atlas supplies provider
lifecycle, contract metadata and channels; Gateway owns Links.

## Run

The current package build/start scripts run inside the Webots simulation
container. Start that environment first, then use its deployment wrapper:

```bash
bash examples/webots/sim/start.sh
# In another terminal, from the Robonix checkout:
bash examples/webots/boot.sh
```

Gateway listens on port 7870 by default. Configure Client with a URL reachable
from the Client backend:

```bash
robonix-client --robot-host ROBOT_IP --gateway-url http://ROBOT_IP:7870
```

See [RUNBOOK.md](RUNBOOK.md) for isolated startup, restart and diagnostics.
The current entry point requires ROS 2 even for gRPC-only use. These listeners
target a trusted personal LAN and have no general user-login layer.

## Studio Links

Packages declare their Studio entries under `visualization.links` in their
package manifests. During deployment, `rbnx boot` collects those declarations
and associates them with the corresponding Atlas providers. Deployment-owned
entries can also be added under `fixed_links` in the Gateway service config.
Set `provider_id` on a fixed Link to make it follow provider availability.
Gateway retains the last confirmed directory while Atlas is unreachable.

HTTP pages support Direct and Proxy access. Gateway derives `direct_url` from
the registered upstream scheme, port and path; loopback/wildcard hosts use the
hostname used to access Gateway. Studio displays that URL without an input box.
Derivation does not prove the address is reachable from the browser.
Explicit `direct_url` in `fixed_links` or runtime registration handles different
exposed ports or hosts. Package aggregation does not propagate that override
or `direct_ready` yet.

Automatic currently tries Direct only when `direct_ready` is true. It waits up
to four seconds for a readiness reply, then selects Proxy. Other pages use
Proxy in Automatic mode. See [DESIGN.md](DESIGN.md#http-route-selection) for
the handshake. Selecting Direct explicitly uses the published address.

RTSP Links use MediaMTX and FFmpeg to publish browser WebRTC; VNC Links use a
Gateway TCP/WebSocket bridge and Client's noVNC viewer. RTSP requires those
binaries on the Gateway host and a reachable WebRTC UDP port (default 8200).
A Link with `webrtc_url` uses existing signaling instead of a local publisher.
`/api/v1/health` reports media process and publisher status.

## Perception and Control

The catalog includes subscribable ROS 2/gRPC outputs, read-only queries and
server streams, plus bounded movement and ROS 2 velocity controllers. Generic
inputs and action calls are not exposed as controls. Discovery does not prove a
provider can execute.

Perception supports generic fields and image, depth, point-cloud, scan, grid,
pose, odometry, IMU and joint views. Its Rendering menu selects a kind and
optional public field paths, such as `{"pose":"robot_pose"}` or
`{"$":"frame"}`. Preferences are per browser, Gateway, provider, contract and
version. Views share one upstream subscription. Manual rendering applies to
subscribable sources; it does not turn RPCs into continuous outputs.

Control provides keyboard and joystick movement, controller selection and speed
presets. Perception uses read-only queries where needed.
Standard camera/lidar snapshots, scene lists, map mode and gripper/hand info are
available by default. Other RPC or server-stream contract IDs must be verified
as read-only by the deployment owner and listed in the Gateway service config:

```yaml
read_only_contracts:
  - example/perception/lookup
  - example/perception/stream
```

This setting is an explicit deployment assertion; Gateway cannot inspect an
implementation to prove that a listed operation has no side effects. Normal
ROS 2/gRPC output subscriptions do not require this list.
Continuous controllers accept `linear_x`, `linear_y` and `angular_z`. Lateral
motion defaults to disabled; set `controllers.<provider>.linear_y_max_mps` only
when that chassis supports sideways movement. Keyboard steering remains unchanged.

Continuous and bounded movement require an `X-Robonix-Control-ID` header
(1–128 ASCII letters, digits, `_` or `-`). Client creates one per armed operation
and forwards it after checking browser Origin. One operation controls a provider
at a time; conflicts return 409. Continuous commands must arrive within
`command_timeout_s` (default 0.5 seconds); an independent monitor sends zero
velocity on expiry or discovery loss. A failed stop retains ownership until zero
is delivered. Provider replacement and shutdown also attempt a stop.

Control ownership is in memory and local to one Gateway. Route a deployment's
controls through that Gateway; the robot still needs its own motion watchdog.
Restarting Gateway does not preserve an unconfirmed movement record.

Bounded steps advertise `cancel_supported: false`. A submitted move with an
unknown result keeps its provider blocked until replacement; it is never
automatically retried. A provider response, including a failure acknowledgment,
releases the operation. Zero-velocity requests without an ID are accepted only
when that controller has no owner.

Source catalog entries include `sample_age_s`, `sample_ttl_s` and bounded decode
errors. Missing samples and expired samples have different reasons. Latched and
transient-local sources keep their existing freshness semantics.

Optional field presentation hints are configured in Gateway by contract ID and
published message field path:

```yaml
field_display:
  demo/primitive/motor/telemetry:
    motor.temperature:
      label: Motor temperature
      unit: "°C"
      chart: line
```


Standard camera snapshots also appear as on-demand Capture views in Perception. Continuous `twist_in` uses the per-provider `controllers` limits when configured and otherwise falls back to 0.25 m/s and 0.5 rad/s.
gRPC `move` uses bounded steps. Driver error acknowledgments return HTTP 503 with their reason.
Only synchronous read-only RPCs can be invoked. Providers declaring status or cancel companions appear as unsupported.

## Map coordinate transforms

Gateway subscribes to ROS TF through `tf2_ros` and provides timestamped lookups
at `GET /api/v1/transforms?source_frame=...&target_frame=...&sec=...&nanosec=...`.
The ROS runtime must provide `tf2_ros`; dynamic TF history is kept for 60 seconds.
A missing frame, invalid timestamp or unavailable historical transform returns an
error. Gateway does not substitute the latest transform for a requested timestamp.
This process subscribes to TF independently of the existing perception sources.

## Documentation

- [DESIGN.md](DESIGN.md): current responsibilities, transport rules and limits.
- [config.spec](config.spec): configuration fields; defaults and validation live
  in [config.py](client_gateway/config.py).
- [ACCEPTANCE.md](ACCEPTANCE.md): observable criteria, evidence and pending checks.
- [COMPATIBILITY.md](COMPATIBILITY.md): generated manifest-based estimates,
  sharing classification with runtime discovery. Regenerate with
  `python scripts/compat_report.py --repos /path/to/robonix-repos` from this
  package, using a Python environment with PyYAML and tomllib/tomli.

## Development checks

After building the package, install pytest (and tomli on Python 3.10 for the
offline report tests) in its Python environment. From this package directory:

```bash
PYTHONPATH=../../pylib/robonix-api:rbnx-build/codegen/proto_gen:rbnx-build/codegen/robonix_mcp_types \
  rbnx-build/venv/bin/python -m pytest -q tests
```

Client build and browser commands are in its `CONTRIBUTING.md`. Test results
and deployment checks have distinct scopes in [ACCEPTANCE.md](ACCEPTANCE.md).
