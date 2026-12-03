# Gateway operations

Run deployment commands from the Robonix checkout. The current scripts require
the running Webots container, generated Python types and its ROS 2 environment.
`ROBONIX_SIM_CONTAINER` selects the container (default `robonix_tiago_sim`).

## Deployment startup

Start `examples/webots/sim/start.sh`, then `examples/webots/boot.sh` in another
terminal. The deployment supplies Gateway's configuration, aggregated package
Links and optional controller limits; unconfigured controllers use the Gateway
defaults. A separate `rbnx start` does not aggregate Links.
The Gateway package itself declares no smoke page.

## Isolated startup

For an additional Gateway, create a JSON config at a stable local path. Use an
unused port, and copy any needed Link declarations and limits from the resolved
deployment configuration. This example exposes a fixed HTTP Link without a
provider lifecycle association:

```json
{
  "host": "0.0.0.0",
  "port": 7872,
  "fixed_links": [{
    "owner_id": "example",
    "name": "dashboard",
    "title": "Dashboard",
    "upstream_url": "http://127.0.0.1:8091/"
  }]
}
```

The upstream must actually be running inside the Gateway's network context.
Pass a config path visible inside the container:

```bash
bash services/client_gateway/scripts/start.sh \
  --standalone-config /container/path/gateway-preview.json
robonix-client --port 17862 --gateway-url http://ROBOT_IP:7872
```

Standalone mode uses Atlas but does not register another Gateway service.
Keep media disabled unless its listeners also have isolated ports.

## Restart one deployed Gateway

Identify the supervisor's PID, the matching container process and the Atlas
provider before stopping anything. Inspect with `ps -eo pid,ppid,args` and
`docker top <sim-container> -eo pid,ppid,args`. Docker top lists host PIDs;
verify the PID in the namespace where a signal will be sent. Avoid broad
process-name kills, which can stop another Gateway or preview.

Stop the owning supervisor first, then gracefully terminate its remaining
Gateway process if necessary. Verify its HTTP listener and Atlas registration
have disappeared. If registration persists, remove only the confirmed stopped
provider using Atlas administration, or wait for heartbeat expiry. Do not
unregister an active instance.

Restart with the same deployment-resolved configuration. For manual `rbnx`
supervision, the current service uses the instance ID `client_gateway`:

```bash
RBNX_INSTANCE_NAME=client_gateway rbnx start -p services/client_gateway \
  --endpoint 127.0.0.1:50051 -c /path/to/gateway-config.yaml
```

Retain the configuration outside `/tmp`; do not depend on an earlier test run's
temporary files. Wait for activation before checking the listener.

## Diagnostics

```bash
curl --fail http://127.0.0.1:7870/api/v1/health
curl --fail http://127.0.0.1:7870/api/v1/links
curl --fail http://127.0.0.1:7870/api/v1/catalog
```

`scripts/probe.py --gateway URL` checks Atlas channel binding without invoking
business methods. `scripts/smoke.py --gateway URL` performs selected queries,
captures and streams; query naming is heuristic, so review the catalog before
using it against an unfamiliar deployment. Run these in the Gateway Python/ROS
environment with generated types on `PYTHONPATH`. Write/publish probes require
explicit script flags. Neither script proves physical movement or media quality.

Scribe writes `logs/client_gateway.log` relative to the package and honors
`SCRIBE_LOG_DIR`; deployment logs are available through
`rbnx logs -t client_gateway`. Check binding errors for missing generated types,
ROS overlays or an unreachable advertised provider endpoint. An idle source
needs a read before it has a live sample. For Panel failures, compare the
published direct address with the browser's network route, then try explicit
Direct and Proxy. For media, inspect health, FFmpeg output, advertised addresses
and the configured UDP listener.
