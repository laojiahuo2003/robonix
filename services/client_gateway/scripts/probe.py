#!/usr/bin/env python3
"""L0 static binding probe: every ACTIVE contract must prepare a channel.

This script never invokes a business method. It answers one question per
(provider, contract, transport): can the Python client bind it? Failures here
mean "the directory lists it but nothing can call it".

Usage:
    probe.py --atlas 127.0.0.1:50051
    probe.py --gateway http://127.0.0.1:7870 --json

Exit code is 1 when any supported binding fails. SKIP rows always carry a
reason; they never hide a failure.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# Gateway renders these modes through typed or generic routes. Client and
# bidirectional streams are intentionally unsupported today.
GATEWAY_MODES = {
    "rpc",
    "rpc_server_stream",
    "topic_in",
    "topic_out",
}


@dataclass
class Row:
    provider: str
    contract: str
    transport: str
    mode: str
    status: str
    reason: str = ""


def fetch_catalog(gateway: str, timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(gateway.rstrip("/") + "/api/v1/catalog")
    with NO_PROXY.open(request, timeout=timeout) as response:
        return json.load(response)


def catalog_pairs(catalog: dict[str, Any]) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for section in ("sources", "controllers", "actions", "queries", "rpcs",
                    "inputs", "streams"):
        for entry in catalog.get(section, []):
            provider = entry.get("provider_id")
            contract = entry.get("contract_id")
            if provider and contract:
                pairs.add((provider, contract))
    return pairs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--atlas", default="127.0.0.1:50051")
    parser.add_argument("--gateway", default="")
    parser.add_argument("--timeout", type=float, default=5.0,
                        help="Discovery, HTTP and close timeout in seconds. Channel preparation uses the SDK deadline.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--include-driver", action="store_true",
                        help="also prepare lifecycle Driver channels")
    args = parser.parse_args()

    import grpc
    from robonix_api.atlas import _Atlas
    from robonix_api.atlas_types import LifecycleState, Transport

    atlas = _Atlas(args.atlas)
    try:
        contracts = {c.id: c for c in atlas.list_contracts("", timeout=args.timeout, strict=True)}
        providers = atlas.query(timeout=args.timeout, strict=True)
    except grpc.RpcError as exc:
        detail = f"Atlas discovery failed: {exc.code().name}: {exc.details()}"
        if args.json:
            print(json.dumps({"atlas": args.atlas, "error": detail}))
        else:
            print(detail, file=sys.stderr)
        return 1
    catalog = fetch_catalog(args.gateway, args.timeout) if args.gateway else None
    in_catalog = catalog_pairs(catalog) if catalog is not None else set()

    rows: list[Row] = []
    active_pairs: set[tuple[str, str]] = set()
    for provider in providers:
        if provider.state != LifecycleState.ACTIVE:
            continue
        for capability in provider.capabilities:
            contract = contracts.get(capability.contract_id)
            if contract is None:
                if "/builtin/" in capability.contract_id:
                    rows.append(Row(provider.id, capability.contract_id, "?", "?",
                                    "SKIP", "executor internal tool has no contract descriptor"))
                else:
                    rows.append(Row(provider.id, capability.contract_id, "?", "?",
                                    "FAIL", "contract metadata missing from Atlas"))
                continue
            if capability.contract_id.endswith("/driver") and not args.include_driver:
                continue
            active_pairs.add((provider.id, capability.contract_id))
            transport = Transport(capability.transport)
            row = Row(provider.id, capability.contract_id, transport.name,
                      contract.mode, "PASS")
            if contract.mode not in GATEWAY_MODES:
                row.status, row.reason = "SKIP", f"gateway does not support mode {contract.mode}"
                rows.append(row)
                continue
            channel = None
            try:
                channel = atlas.connect_channel(
                    consumer_id="probe",
                    provider_id=provider.id,
                    contract_id=capability.contract_id,
                    transport=transport,
                )
            except ModuleNotFoundError as exc:
                row.status = "FAIL"
                row.reason = f"missing generated types: {exc}"
            except ImportError as exc:
                row.status = "FAIL"
                row.reason = f"import failed: {exc}"
            except Exception as exc:  # noqa: BLE001 - probe reports every failure
                row.status = "FAIL"
                row.reason = f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
            finally:
                if channel is not None:
                    try:
                        channel.close(timeout=args.timeout)
                    except Exception:  # noqa: BLE001 - close is best effort
                        pass
            rows.append(row)

    missing = [] if catalog is None else sorted(active_pairs - in_catalog)
    unknown = [] if catalog is None else sorted(in_catalog - active_pairs)
    failures = [row for row in rows if row.status == "FAIL"]

    report = {
        "atlas": args.atlas,
        "gateway": args.gateway or None,
        "counts": {
            "rows": len(rows),
            "pass": sum(row.status == "PASS" for row in rows),
            "fail": len(failures),
            "skip": sum(row.status == "SKIP" for row in rows),
        },
        "rows": [row.__dict__ for row in rows],
        "catalog_missing": missing,
        "catalog_unknown": unknown,
    }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for row in rows:
            detail = f" · {row.reason}" if row.reason else ""
            print(f"{row.status:4} {row.provider:18} {row.transport:5} "
                  f"{row.mode:18} {row.contract}{detail}")
        counts = report["counts"]
        print(f"\n{counts['pass']} PASS · {counts['fail']} FAIL · {counts['skip']} SKIP")
        if catalog is not None:
            if missing:
                print(f"catalog missing ({len(missing)}):")
                for provider, contract in missing:
                    print(f"  - {provider} {contract}")
            if unknown:
                print(f"catalog entries not ACTIVE in Atlas ({len(unknown)}):")
                for provider, contract in unknown:
                    print(f"  - {provider} {contract}")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
