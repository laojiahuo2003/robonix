#!/usr/bin/env bash
set -euo pipefail

PKG="${RBNX_PACKAGE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
ROOT="$(cd "$PKG/../.." && pwd)"
SIM_CT="${ROBONIX_SIM_CONTAINER:-robonix_tiago_sim}"
CONTAINER_PKG="${ROBONIX_GATEWAY_CONTAINER_PKG:-/robonix_pkgs/client_gateway}"
cd "$ROOT"
bash examples/webots/scripts/run_python_codegen.sh "$PKG" --mcp
mkdir -p "$PKG/rbnx-build"
uv export --quiet --locked --package robonix-client-gateway --no-emit-workspace --no-dev \
    --output-file "$PKG/rbnx-build/requirements.txt"

docker exec -e PKG="$CONTAINER_PKG" "$SIM_CT" bash -lc '
    set -eo pipefail
    source /opt/ros/humble/setup.bash
    cd "$PKG"
    python3 -m venv --without-pip --system-site-packages rbnx-build/venv
    rbnx-build/venv/bin/python -m pip install --disable-pip-version-check -r rbnx-build/requirements.txt
    rbnx-build/venv/bin/python -c "import fastapi, rclpy; from sensor_msgs.msg import Image; from nav_msgs.msg import Odometry; from geometry_msgs.msg import Twist"
'
