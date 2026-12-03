"""Export the catalog the Gateway really produces for every known contract.

Tests load this snapshot instead of hand-writing catalogs, so mock shapes cannot
drift from runtime classification.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from client_gateway.capabilities import Capabilities  # noqa: E402
from client_gateway.config import GatewayConfig  # noqa: E402
from robonix_api.atlas_types import (  # noqa: E402
    Capability, CapabilityProvider, ContractDescriptor, FieldSpec, Kind, LifecycleState, Transport,
)
from scripts.compat_report import ROBONIX_ROOT, load_contracts  # noqa: E402

PRIMITIVE_TYPES = {"bool", "byte", "char", "string", "int8", "uint8", "int16", "uint16", "int32",
                   "uint32", "int64", "uint64", "float32", "float64"}
TOPIC_MODES = {"topic_in", "topic_out"}


LIB_ROOTS: list[Path] = [ROBONIX_ROOT / "capabilities" / "lib"]


def request_fields(idl: str) -> tuple[FieldSpec, ...]:
    path = next((root / idl for root in LIB_ROOTS if (root / idl).is_file()), None)
    if not idl.endswith(".srv") or path is None:
        return ()
    fields = []
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        if line == "---":
            break
        parts = line.split()
        if len(parts) >= 2:
            array = parts[0].endswith("[]")
            type_name = parts[0].removesuffix("[]")
            fields.append(FieldSpec(parts[1], type_name, type_name in PRIMITIVE_TYPES, array))
    return tuple(fields)


class ExportAtlas:
    def __init__(self, contracts):
        self.descriptors = []
        self.capabilities = {}
        for info in contracts.values():
            parts = info.id.split("/")
            if len(parts) < 4 or parts[1] not in {"primitive", "service"} or parts[-1] == "driver":
                continue
            topic = info.mode in TOPIC_MODES
            self.descriptors.append(ContractDescriptor(
                info.id, "1", mode=info.mode,
                io_msg_type=info.message if topic else "",
                srv_request_fields=() if topic else request_fields(info.idl)))
            transport = Transport.ROS2 if topic else Transport.GRPC
            kind = Kind.PRIMITIVE if parts[1] == "primitive" else Kind.SERVICE
            self.capabilities.setdefault((parts[2], kind), []).append(
                Capability(parts[2], kind, info.id, transport))

    def list_contracts(self, prefix):
        return [item for item in self.descriptors if item.id.startswith(prefix)]

    def query(self, **kwargs):
        return [CapabilityProvider(name, kind, "export", state=LifecycleState.ACTIVE,
                                   registration_id="export", capabilities=tuple(caps))
                for (name, kind), caps in self.capabilities.items()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repos", type=Path, default=Path("/home/uos/code/robonix-repos"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    LIB_ROOTS.extend(sorted(args.repos.glob("packages/**/capabilities/lib")))
    LIB_ROOTS.extend(sorted(args.repos.glob("robots/**/capabilities/lib")))
    contracts = load_contracts(args.repos)
    caps = Capabilities(ExportAtlas(contracts), "export", GatewayConfig())
    caps.refresh()
    catalog = caps.catalog()
    args.out.write_text(json.dumps(catalog, indent=1, default=str))
    print("wrote", args.out, {key: len(value) for key, value in catalog.items() if isinstance(value, list)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
