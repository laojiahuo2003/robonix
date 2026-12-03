import pytest

from client_gateway.capabilities import Capabilities, CommandError, instance_id
from client_gateway.config import GatewayConfig
from robonix_api.atlas_types import ContractDescriptor
from test_capabilities import FakeAtlas, FakeChannel, provider

SNAPSHOT = "robonix/primitive/camera/snapshot"


@pytest.mark.parametrize("suffix", ["status", "cancel"])
def test_companion_excludes_even_a_configured_query(suffix):
    companion = SNAPSHOT + "/" + suffix
    atlas = FakeAtlas()
    atlas.extra_contracts = [ContractDescriptor(cid, "1", mode="rpc") for cid in (SNAPSHOT, companion)]
    atlas.providers = [provider("camera", SNAPSHOT, companion)]
    caps = Capabilities(atlas, "test", GatewayConfig(read_only_contracts={companion}))
    caps.refresh()
    assert caps.catalog()["queries"] == []
    assert len(caps.catalog()["unsupported"]) == 2
    with pytest.raises(CommandError):
        caps.snapshot_query(instance_id("camera", SNAPSHOT))
    assert not atlas.channels


@pytest.mark.parametrize("snapshot", [True, False])
def test_connected_async_query_is_closed_before_dispatch(snapshot):
    atlas = FakeAtlas()
    atlas.extra_contracts = [ContractDescriptor(SNAPSHOT, "1", mode="rpc")]
    atlas.providers = [provider("camera", SNAPSHOT)]
    channel = FakeChannel()
    channel.is_async = True
    atlas.connect_channel = lambda **kwargs: channel
    caps = Capabilities(atlas, "test", GatewayConfig())
    caps.refresh()
    ident = caps.catalog()["queries"][0]["id"]
    with pytest.raises(CommandError) as error:
        if snapshot:
            caps.snapshot_query(ident)
        else:
            caps.invoke(ident, {})
    assert error.value.status == 409
    assert channel.closed
