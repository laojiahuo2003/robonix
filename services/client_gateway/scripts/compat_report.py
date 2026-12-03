#!/usr/bin/env python3
"""Generate the Client Gateway compatibility checklist.

The report is generated from the package/deployment manifests in
``robonix-repos`` plus the contract TOMLs in this checkout. It does not modify
any package. Runtime discovery and this report share capability classification.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # Python < 3.11
    import tomli as tomllib
import yaml

ROBONIX_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_REPOS = ROBONIX_ROOT.parent / "robonix-repos"
DEFAULT_OUT = ROBONIX_ROOT / "services/client_gateway/COMPATIBILITY.md"

SNAPSHOT_CAMERA = {
    "robonix/primitive/camera/snapshot",
    "robonix/primitive/camera/depth_snapshot",
}
SNAPSHOT_LIDAR = {"robonix/primitive/lidar/snapshot"}
# Import the pure policy without loading ROS, image codecs or Gateway startup.
sys.path.insert(0, str(ROBONIX_ROOT / "services/client_gateway"))
from client_gateway.classification import TRANSPORT_PRIORITY, classify as classify_contract

KNOWN_MESSAGES = {
    "robonix/primitive/camera/rgb": "sensor_msgs/msg/Image",
    "robonix/primitive/camera/depth": "sensor_msgs/msg/Image",
    "robonix/primitive/camera/snapshot": "sensor_msgs/msg/Image",
    "robonix/primitive/camera/depth_snapshot": "sensor_msgs/msg/Image",
    "robonix/primitive/lidar/lidar": "sensor_msgs/msg/LaserScan",
    "robonix/primitive/lidar/lidar3d": "sensor_msgs/msg/PointCloud2",
    "robonix/primitive/lidar/snapshot": "sensor_msgs/msg/LaserScan",
    "robonix/primitive/chassis/odom": "nav_msgs/msg/Odometry",
    "robonix/primitive/chassis/twist_in": "geometry_msgs/msg/Twist",
    "robonix/primitive/quadruped/odom": "nav_msgs/msg/Odometry",
    "robonix/primitive/quadruped/twist_in": "geometry_msgs/msg/Twist",
    "robonix/service/map/odom": "nav_msgs/msg/Odometry",
    "robonix/service/map/pointcloud": "sensor_msgs/msg/PointCloud2",
    "robonix/service/map/occupancy_grid": "nav_msgs/msg/OccupancyGrid",
    "robonix/service/map/pose": "geometry_msgs/msg/PoseWithCovarianceStamped",
    "robonix/service/navigation/costmap": "nav_msgs/msg/OccupancyGrid",
    "robonix/primitive/arm/joint_states": "sensor_msgs/msg/JointState",
    "robonix/primitive/body/joint_states": "sensor_msgs/msg/JointState",
}

MSG_PATTERNS = (
    ("CompressedImage", "sensor_msgs/msg/CompressedImage"),
    ("PointCloud2", "sensor_msgs/msg/PointCloud2"),
    ("LaserScan", "sensor_msgs/msg/LaserScan"),
    ("OccupancyGrid", "nav_msgs/msg/OccupancyGrid"),
    ("Odometry", "nav_msgs/msg/Odometry"),
    ("JointState", "sensor_msgs/msg/JointState"),
    ("PoseWithCovarianceStamped", "geometry_msgs/msg/PoseWithCovarianceStamped"),
    ("PoseStamped", "geometry_msgs/msg/PoseStamped"),
    ("Pose", "geometry_msgs/msg/Pose"),
    ("Imu", "sensor_msgs/msg/Imu"),
    ("Image", "sensor_msgs/msg/Image"),
    ("Twist", "geometry_msgs/msg/Twist"),
)
@dataclass(frozen=True)
class ContractInfo:
    id: str
    mode: str
    idl: str
    message: str
    source: str


@dataclass
class CapabilityInfo:
    name: str
    mode: str
    message: str
    transports: tuple[str, ...]


@dataclass
class PackageInfo:
    path: Path
    name: str
    package_type: str
    capabilities: list[CapabilityInfo] = field(default_factory=list)
    visualization_links: list[dict[str, Any]] = field(default_factory=list)
    description: str = ""
    start: str = ""


@dataclass
class Flags:
    current: set[str] = field(default_factory=set)
    unsupported: set[str] = field(default_factory=set)
    notes: set[str] = field(default_factory=set)
    has_web: bool = False
    has_video: bool = False

    def add(self, other: "Flags") -> None:
        self.current |= other.current
        self.unsupported |= other.unsupported
        self.notes |= other.notes
        self.has_web |= other.has_web
        self.has_video |= other.has_video


def read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def read_toml(path: Path) -> dict[str, Any]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def normalize_transports(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, list):
        values = [str(item) for item in value]
    else:
        values = []
    return tuple(item.strip().lower() for item in values if item and str(item).strip())


def infer_message(contract_id: str, idl: str) -> str:
    if contract_id in KNOWN_MESSAGES:
        return KNOWN_MESSAGES[contract_id]
    for token, message in MSG_PATTERNS:
        if token.lower() in idl.lower() or contract_id.lower().endswith(token.lower()):
            return message
    return ""


def gateway_kind(contract_id: str, mode: str, message: str, transport: str) -> tuple[str, str]:
    """Use runtime policy, retaining the report's presentation labels."""
    if not mode:
        return "unknown", ""
    _, kind, reason = classify_contract(contract_id, mode, message, transport)
    if kind == "query":
        if contract_id in SNAPSHOT_CAMERA:
            return "snapshot", ""
        if contract_id in SNAPSHOT_LIDAR:
            return "lidar_snapshot", ""
    return {"twist": "velocity", "move": "bounded_move"}.get(kind, kind), reason


def gateway_entry(capability: CapabilityInfo) -> tuple[str, str]:
    """The kind on the transport _discover() binds: the supported one with the
    highest priority, or the highest-priority one when none is supported."""
    transports = [t for t in capability.transports if t in TRANSPORT_PRIORITY] or list(TRANSPORT_PRIORITY)
    ranked = sorted(
        (TRANSPORT_PRIORITY[transport], *gateway_kind(capability.name, capability.mode,
                                                       capability.message, transport))
        for transport in transports
    )
    return next(((kind, reason) for _, kind, reason in ranked if kind != "unsupported"),
                (ranked[0][1], ranked[0][2]))


def load_contracts(repos: Path) -> dict[str, ContractInfo]:
    contracts: dict[str, ContractInfo] = {}
    roots = [ROBONIX_ROOT / "capabilities"]
    roots.extend(sorted(repos.glob("packages/**/capabilities")))
    roots.extend(sorted(repos.glob("robots/**/capabilities")))
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.toml")):
            data = read_toml(path)
            contract = data.get("contract")
            if not isinstance(contract, dict):
                continue
            contract_id = str(contract.get("id") or "").strip()
            if not contract_id:
                continue
            mode = str((data.get("mode") or {}).get("type") or "").strip()
            idl = str(contract.get("idl") or "").strip()
            contracts[contract_id] = ContractInfo(
                id=contract_id,
                mode=mode,
                idl=idl,
                message=infer_message(contract_id, idl),
                source=str(path),
            )
    return contracts


def infer_type(path: Path, name: str) -> str:
    lowered = name.lower()
    if lowered.startswith("robonix.skill") or ".skill." in lowered:
        return "skill"
    if lowered.startswith("robonix.service") or ".service." in lowered:
        return "service"
    if lowered.startswith("robonix.primitive") or ".primitive." in lowered:
        return "primitive"
    if lowered.startswith("com.robonix.system") or ".system." in lowered:
        return "system"
    if lowered.startswith("robonix.robot") or ".robot." in lowered:
        return "robot"
    text = f"{path.as_posix()} {name}".lower()
    if "skill" in text:
        return "skill"
    if "service" in text:
        return "service"
    if "primitive" in text:
        return "primitive"
    if "robot" in text:
        return "robot"
    return "other"


def load_package_manifest(path: Path) -> PackageInfo | None:
    data = read_yaml(path)
    package = data.get("package") or {}
    if not isinstance(package, dict):
        package = {}
    name = str(package.get("name") or package.get("id") or path.parent.name)
    package_info = PackageInfo(
        path=path,
        name=name,
        package_type=infer_type(path, name),
        description=str(package.get("description") or ""),
        start=str(data.get("start") or ""),
    )
    visualization = data.get("visualization") or {}
    if isinstance(visualization, dict) and isinstance(visualization.get("links"), list):
        package_info.visualization_links = [
            item for item in visualization["links"] if isinstance(item, dict)
        ]
    for raw in data.get("capabilities") or []:
        if not isinstance(raw, dict):
            continue
        capability_id = str(raw.get("name") or "").strip()
        if not capability_id:
            continue
        local_path = raw.get("path")
        contract: ContractInfo | None = None
        if local_path:
            local_manifest = (path.parent / str(local_path)).resolve()
            local_data = read_toml(local_manifest)
            local_contract = local_data.get("contract")
            if isinstance(local_contract, dict):
                mode = str((local_data.get("mode") or {}).get("type") or "").strip()
                idl = str(local_contract.get("idl") or "").strip()
                contract = ContractInfo(
                    id=capability_id,
                    mode=mode,
                    idl=idl,
                    message=infer_message(capability_id, idl),
                    source=str(local_manifest),
                )
        if contract is None:
            contract = PACKAGE_CONTRACTS.get(capability_id)
        if contract is None:
            # Manifest-only declarations: infer from the ID/name, but never
            # label a skill/service RPC as a topic just because its name
            # contains "/status" or "/state".
            message = infer_message(capability_id, "")
            transports = normalize_transports(raw.get("transport"))
            if capability_id.endswith("/stream") or "/asr_stream" in capability_id:
                mode = "rpc_server_stream"
            elif transports and "ros2" not in transports:
                mode = "rpc"
            elif package_info.package_type in {"skill", "service"}:
                mode = "rpc"
            else:
                mode = "topic_out" if contract_id_is_output(capability_id) else "rpc"
            contract = ContractInfo(
                id=capability_id,
                mode=mode,
                idl="",
                message=message,
                source="inferred",
            )
        package_info.capabilities.append(
            CapabilityInfo(
                name=capability_id,
                mode=contract.mode,
                message=contract.message,
                transports=normalize_transports(raw.get("transport")),
            )
        )
    return package_info


def contract_id_is_output(contract_id: str) -> bool:
    return any(
        token in contract_id
        for token in (
            "/odom",
            "/state",
            "/status",
            "/pose",
            "/rgb",
            "/depth",
            "/lidar",
            "/pointcloud",
            "/occupancy_grid",
            "/costmap",
            "/joint_states",
            "/imu",
            "/objects",
            "/inventory",
            "/health",
            "/camera_info",
        )
    )


def classify(package: PackageInfo) -> Flags:
    flags = Flags()
    queries = undeclared = scene_queries = 0
    for cap in package.capabilities:
        if cap.name.endswith("/driver"):
            continue  # */driver is lifecycle management; the Gateway never lists it
        if not cap.transports:
            undeclared += 1
        kind, reason = gateway_entry(cap)
        if kind == "unsupported":
            flags.unsupported.add(reason)
        elif kind == "unknown":
            flags.notes.add(f"Unknown contract {cap.name}")
        else:
            flags.current.add(kind)
        if kind == "query":
            queries += 1
            scene_queries += cap.name.endswith(("/scene/list_objects", "/scene/list_regions"))
        elif kind == "joints":
            flags.notes.add("Joint states have a read-only joints view")
        elif kind == "velocity":
            flags.notes.add("twist_in uses Gateway controller limits (defaults apply when unconfigured)")

    if "snapshot" in flags.current and not flags.current & {"rgb", "depth"}:
        flags.notes.add("Snapshot-only camera; Capture in Perception, no continuous stream")
    if "lidar_snapshot" in flags.current and not flags.current & {"scan2d", "pointcloud"}:
        flags.notes.add("Snapshot-only lidar; binary capture API, no dedicated capture panel")
    if scene_queries:
        flags.notes.add("Scene queries supply the Perception 3D map layer")
    if queries:
        flags.notes.add(f"Additional RPC (query {queries})")
    if undeclared:
        flags.notes.add(f"{undeclared} omit transport")
    if package.visualization_links:
        flags.notes.add(f"{len(package.visualization_links)} declared visualization.links entries")
        flags.has_web = True
    if re.search(r"\b(web_port|webui_port|dashboard|rtsp)\b", package.start + " " + package.description, re.I):
        flags.has_web = True
        flags.has_video |= bool(re.search(r"\brtsp\b", package.description, re.I))
        if not package.visualization_links:
            flags.notes.add("Potential web/video entry without visualization.links")
    return flags


KIND_ORDER = (
    "rgb", "depth", "imu", "pose", "odometry", "pointcloud", "scan2d", "occupancy_grid",
    "joints", "fields", "velocity", "bounded_move", "stream",
    "snapshot", "lidar_snapshot", "query", "rpc",
)


def flag_text(values: set[str]) -> str:
    if not values:
        return "❌"
    return ", ".join(value for value in KIND_ORDER if value in values)


def row_symbol(present: bool, partial: bool = False) -> str:
    if present:
        return "✅"
    return "⚠️" if partial else "❌"


def package_row(package: PackageInfo, repos: Path) -> str:
    flags = classify(package)
    current = flag_text(flags.current)
    unsupported = ", ".join(sorted(flags.unsupported)) or "-"
    notes = "; ".join(sorted(flags.notes)) or "-"
    path = package.path.relative_to(repos).as_posix()
    return f"| `{path}` | `{package.name}` | {package.package_type} | {current} | {unsupported} | {notes} |"


def load_package_index(repos: Path) -> tuple[list[PackageInfo], dict[str, PackageInfo]]:
    packages: list[PackageInfo] = []
    index: dict[str, PackageInfo] = {}
    for path in sorted(repos.glob("packages/**/package_manifest.yaml")):
        package = load_package_manifest(path)
        if package is None:
            continue
        packages.append(package)
        index[package.name] = package
        # Only top-level repo directories are safe short keys. Nested helper
        # packages often reuse names like "robot_description" or "camera" and
        # would otherwise shadow the real package.
        if path.parent.parent == repos / "packages":
            index[path.parent.name] = package
    return packages, index


GENERIC_NAME_TOKENS = {
    "primitive", "service", "skill", "robot", "rbnx", "ros2", "driver",
    "description", "deploy", "deployment", "camera", "chassis", "lidar",
    "imu", "arm", "hand", "gripper", "ctl", "control", "module", "node",
}
ROBOT_ENTRY_ALIASES = {
    "nav2": "service-navigation-rbnx",
    "mapping": "service-map-rbnx",
    "explore": "skill-explore-rbnx",
    "llm_detect": "service-object-detect-rbnx",
    "grasp_pose": "service-grasp-pose-rbnx",
    "roboarm_ik": "service-roboarm-ik-rbnx",
}
SEMANTIC_GROUPS = (
    ({"quadruped", "chassis", "base", "motion"}, ("chassis/", "quadruped/")),
    ({"camera", "rgb", "depth"}, ("camera/",)),
    ({"lidar", "scan", "pointcloud"}, ("lidar/", "map/pointcloud")),
    ({"imu"}, ("imu/",)),
    ({"arm", "piper"}, ("arm/",)),
    ({"hand", "gripper"}, ("hand/", "gripper/")),
)


def name_tokens(value: str) -> set[str]:
    return {
        token
        for token in re.split(r"[^a-z0-9]+", value.lower())
        if token and token not in GENERIC_NAME_TOKENS
    }


def semantic_bonus(entry_name: str, capability_names: list[str]) -> int:
    lowered = entry_name.lower()
    cap_text = " ".join(capability_names).lower()
    bonus = 0
    for words, prefixes in SEMANTIC_GROUPS:
        if any(word in lowered for word in words) and any(
            prefix in cap_text for prefix in prefixes
        ):
            bonus += 2
    if any(word in lowered for word in ("quadruped", "chassis")):
        if "chassis/twist_in" in cap_text or "chassis/move" in cap_text:
            bonus += 1
    return bonus


def best_local_candidate(entry_name: str, robot_dir: Path) -> PackageInfo | None:
    tokens = name_tokens(entry_name)
    if not tokens:
        return None
    best: tuple[int, PackageInfo] | None = None
    for manifest in robot_dir.rglob("package_manifest.yaml"):
        package = load_package_manifest(manifest)
        if package is None:
            continue
        base = len(tokens & name_tokens(f"{manifest.parent.name} {package.name}"))
        if not base:
            continue
        score = base + semantic_bonus(entry_name, [cap.name for cap in package.capabilities])
        if best is None or score > best[0]:
            best = (score, package)
    return best[1] if best else None


def resolve_robot_entry(
    entry: dict[str, Any], robot_dir: Path, packages: dict[str, PackageInfo]
) -> PackageInfo | None:
    path = str(entry.get("path") or "")
    name = str(entry.get("name") or "")
    if path:
        for prefix in ("${ROBONIX_DEPLOY_DIR}/", "$ROBONIX_DEPLOY_DIR/"):
            if path.startswith(prefix):
                path = path[len(prefix):]
                break
        candidate = (robot_dir / path / "package_manifest.yaml").resolve()
        if candidate.is_file():
            return load_package_manifest(candidate)
        # Some deployments use an env-prefixed path that does not resolve as a
        # literal directory; fall back to a local search by directory/name.
        for manifest in robot_dir.rglob("package_manifest.yaml"):
            if manifest.parent.name in {name, Path(path).name}:
                return load_package_manifest(manifest)
    if name in packages:
        return packages[name]
    alias = ROBOT_ENTRY_ALIASES.get(name)
    if alias in packages:
        return packages[alias]
    url = entry.get("url")
    if url:
        repo = str(url).rstrip("/").split("/")[-1].removesuffix(".git")
        if repo in packages:
            return packages[repo]
    local = best_local_candidate(name, robot_dir)
    if local is not None:
        return local
    tokens = name_tokens(name)
    if tokens:
        best: tuple[int, PackageInfo] | None = None
        for key, package in packages.items():
            base = len(tokens & name_tokens(f"{key} {package.name}"))
            if not base:
                continue
            score = base + semantic_bonus(name, [cap.name for cap in package.capabilities])
            if best is None or score > best[0]:
                best = (score, package)
        if best is not None:
            return best[1]
    return None


def robot_flags(manifest: dict[str, Any], robot_dir: Path, packages: dict[str, PackageInfo]) -> Flags:
    flags = Flags()
    for section in ("primitive", "service", "skill"):
        for entry in manifest.get(section) or []:
            if not isinstance(entry, dict):
                continue
            package = resolve_robot_entry(entry, robot_dir, packages)
            if package is not None:
                flags.add(classify(package))
            else:
                flags.notes.add(f"Unresolved package {entry.get('name', '?')}")
    raw = ""
    try:
        raw = yaml.safe_dump(manifest, sort_keys=False)
    except Exception:
        pass
    if re.search(r"web_port|webui_port|MAPPING_WEBUI|SCENE_WEB|dashboard|\brtsp\b", raw, re.I):
        flags.has_web = True
        if not any("visualization.links" in note for note in flags.notes):
            flags.notes.add("Potential web/video entry without visualization.links")
    if re.search(r"GO2_ALLOW_MOTION|allow_motion", raw) and re.search(
        r"go2|chassis|quadruped", raw, re.I
    ):
        flags.notes.add("Motion requires explicit enable")
    return flags


def robot_row(robot_dir: Path, manifest: dict[str, Any], packages: dict[str, PackageInfo]) -> str:
    flags = robot_flags(manifest, robot_dir, packages)
    name = str(manifest.get("name") or robot_dir.name)
    current = flags.current
    # A camera that only offers snapshots gets a capture button, not a live view.
    vision = row_symbol(bool(current & {"rgb", "depth"}), "snapshot" in current)
    pointcloud = "✅" if "pointcloud" in current else "❌"
    odometry = "✅" if "odometry" in current else "❌"
    teleop = "✅" if current & {"velocity", "bounded_move"} else "❌"
    column_kinds = {"rgb", "depth", "pointcloud", "odometry", "velocity", "bounded_move"}
    short = {"occupancy_grid": "grid", "navigation": "nav", "snapshot": "snapshot",
             "lidar_snapshot": "lidar snapshot"}
    extra = [short.get(kind, kind) for kind in KIND_ORDER
             if kind in current and kind not in column_kinds]
    notes_list = [note for note in flags.notes if not note.startswith(("Additional RPC", "RPC only"))]
    notes = "; ".join(sorted(set(notes_list))) or "-"
    if flags.has_web and "visualization.links" not in notes:
        notes = (notes + "; " if notes != "-" else "") + "Potential web/video entry without visualization.links"
    return (
        f"| `{robot_dir.name}` | {vision} | {pointcloud} | {odometry} | {teleop} | "
        f"{', '.join(extra) or '-'} | {notes} |"
    )


def render(
    robots: list[tuple[Path, dict[str, Any]]],
    packages: list[PackageInfo],
    repos: Path,
    package_index: dict[str, PackageInfo],
) -> str:
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    lines = [
        "# Client Gateway compatibility report",
        "",
        f"Generated: {now}",
        "",
        "Generated by `scripts/compat_report.py` from the robonix-repos manifests",
        "and this checkout's contract TOMLs. This is a static estimate, not runtime",
        "or hardware acceptance. Source packages are not modified.",
        "",
        "## Reading the report",
        "",
        "- Classification shares `client_gateway/classification.py` with runtime.",
        "- Perception uses typed views or generic `fields` for subscribable outputs.",
        "- `velocity` means ROS 2 twist_in with deployment limits; `bounded_move` means gRPC move.",
        "- Control provides chassis motion; camera snapshots also have a Perception Capture view.",
        "- Custom read-only RPCs and server streams require explicit Gateway configuration.",
        "- Unsupported entries remain in the Gateway catalog with reasons.",
        "- ROS 2 > gRPC > MCP is declaration priority, not binding-failure fallback.",
        "- Missing transport declarations are estimated with all transports; runtime registration decides.",
        "- Package-resolution/name heuristics and IDL inference can overestimate support.",
        "  Link presence does not prove browser reachability, media quality or motion.",
        "",
        f"Packages: {len(packages)}. Robot deployments: {len(robots)}.",
        "",
        "## Packages",
        "",
        "| Manifest | Package | Type | Estimated support | Unsupported | Notes |",
        "|---|---|---|---|---|---|",
    ]
    for package in packages:
        lines.append(package_row(package, repos))
    lines.extend(
        [
            "",
            "## Robot deployments",
            "",
            "| Deployment | Vision | Point cloud | Odometry | Motion | Other | Notes |",
            "|---|---:|---:|---:|---:|---|---|",
        ]
    )
    for robot_dir, manifest in robots:
        lines.append(robot_row(robot_dir, manifest, package_index))
    lines.extend([
        "",
        "## Integration limits",
        "",
        "- Snapshot-only cameras and lidars do not become continuous sources. Standard snapshot IDs",
        "  expose capture APIs; camera snapshots have Perception Capture views.",
        "- Web/video pages need visualization.links declarations for Gateway Studio discovery.",
        "  Detected port/config strings alone do not register a Link.",
        "- Joint states remain available as read-only feedback. Generic write commands are not exposed.",
        "- Gateway does not automatically enable robots.",
        "- Live RTSP/VNC, separate-machine LAN access and physical stopping need deployment acceptance.",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repos",
        type=Path,
        default=Path(os.environ.get("ROBONIX_REPOS", DEFAULT_REPOS)),
        help="robonix-repos checkout",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--check", action="store_true", help="validate manifest inputs and print counts without writing")
    args = parser.parse_args()

    global PACKAGE_CONTRACTS
    PACKAGE_CONTRACTS = load_contracts(args.repos)
    packages, package_index = load_package_index(args.repos)
    robots = []
    for path in sorted(args.repos.glob("robots/*/robonix_manifest.yaml")):
        robots.append((path.parent, read_yaml(path)))

    manifest_paths = list(args.repos.glob("packages/**/package_manifest.yaml"))
    manifest_paths.extend(args.repos.glob("robots/*/robonix_manifest.yaml"))
    invalid = [path for path in manifest_paths if not read_yaml(path)]
    ok = bool(packages and robots) and not invalid
    for path in invalid:
        print(f"error: empty or invalid manifest: {path}", file=sys.stderr)
    if not packages or not robots:
        print("error: source checkout must contain packages and robot deployments", file=sys.stderr)
    if args.check:
        print(f"packages={len(packages)} robots={len(robots)}")
        return 0 if ok else 1
    if not ok:
        print("refusing to write an incomplete report", file=sys.stderr)
        return 1

    report = render(robots, packages, args.repos, package_index)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    print(f"wrote {args.out} ({len(packages)} packages, {len(robots)} robots)")
    return 0


PACKAGE_CONTRACTS: dict[str, ContractInfo] = {}

if __name__ == "__main__":
    raise SystemExit(main())
