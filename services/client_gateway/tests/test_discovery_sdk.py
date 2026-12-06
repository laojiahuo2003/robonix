"""Exercise Gateway discovery and the probe against the public SDK signatures."""

from unittest.mock import Mock, create_autospec

import grpc
import pytest

from client_gateway.capabilities import Capabilities
from client_gateway.config import GatewayConfig
from robonix_api.atlas import _Atlas
from scripts import probe
from test_capabilities import FakeAtlas, TWIST, provider


@pytest.mark.parametrize("method", ["ListContracts", "Query"])
def test_failed_discovery_retains_catalog_until_confirmed_empty(method):
    populated = FakeAtlas()
    populated.providers = [provider("base", TWIST)]
    caps = Capabilities(populated, "test", GatewayConfig())
    caps.refresh()
    previous = caps.catalog()["controllers"][0]["id"]

    atlas = _Atlas()
    atlas._stub = Mock()
    atlas._pb = Mock()
    atlas._stub.ListContracts.return_value.contracts = []
    atlas._stub.Query.return_value.providers = []
    rpc = getattr(atlas._stub, method)
    rpc.side_effect = grpc.RpcError()
    caps.atlas = atlas
    caps.refresh()
    assert rpc.call_args.kwargs["timeout"] == caps.config.discovery_timeout_s
    assert not caps.discovery_ok
    assert caps.catalog()["controllers"][0]["id"] == previous
    assert caps.active_provider_ids == {"base"}

    # Existing SDK callers retain the empty-list fallback.
    assert (atlas.list_contracts() if method == "ListContracts" else atlas.query()) == []
    rpc.side_effect = None
    caps.refresh()
    assert caps.discovery_ok
    assert caps.catalog()["controllers"] == []
    assert caps.active_provider_ids == set()


def test_probe_prepares_and_closes_channel_with_public_api(monkeypatch):
    atlas = create_autospec(_Atlas, instance=True)
    atlas.list_contracts.return_value = FakeAtlas().list_contracts("", strict=True, timeout=1)
    atlas.query.return_value = [provider("base", TWIST)]
    monkeypatch.setattr("robonix_api.atlas._Atlas", lambda endpoint: atlas)
    monkeypatch.setattr("sys.argv", ["probe.py", "--timeout", "1"])
    assert probe.main() == 0
    atlas.connect_channel.assert_called_once_with(
        consumer_id="probe", provider_id="base", contract_id=TWIST,
        transport=atlas.query.return_value[0].capabilities[0].transport,
    )
    atlas.connect_channel.return_value.close.assert_called_once_with(timeout=1)
