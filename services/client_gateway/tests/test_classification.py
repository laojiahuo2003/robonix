import pytest

from scripts import compat_report
from scripts.compat_report import gateway_kind


@pytest.mark.parametrize("contract_id,mode,message,transport,expected", [
    ("robonix/primitive/quadruped/posture", "rpc", "", "grpc", "unsupported"),
    ("robonix/primitive/gripper/info", "rpc", "", "grpc", "query"),
    ("robonix/primitive/hand/info", "rpc", "", "grpc", "query"),
    ("robonix/primitive/gripper/move", "rpc", "", "grpc", "unsupported"),
    ("robonix/primitive/camera/depth", "topic_out", "sensor_msgs/msg/Image", "ros2", "depth"),
    ("custom/output", "topic_out", "custom/Frame", "grpc", "fields"),
    ("custom/input", "topic_in", "custom/Command", "grpc", "unsupported"),
    ("custom/input", "topic_in", "custom/Command", "ros2", "unsupported"),
    ("robonix/primitive/chassis/twist_in", "topic_in", "geometry_msgs/msg/Twist", "ros2", "velocity"),
    ("robonix/primitive/chassis/move", "rpc", "", "grpc", "bounded_move"),
    ("robonix/primitive/quadruped/twist_in", "topic_in", "geometry_msgs/msg/Twist", "ros2", "velocity"),
    ("robonix/primitive/quadruped/move", "rpc", "", "grpc", "bounded_move"),
    ("robonix/primitive/camera/depth_snapshot", "rpc", "", "mcp", "snapshot"),
])
def test_report_uses_runtime_policy(contract_id, mode, message, transport, expected):
    kind, reason = gateway_kind(contract_id, mode, message, transport)
    assert kind == expected
    assert bool(reason) == (expected == "unsupported")


@pytest.mark.parametrize("invalid", [False, True])
def test_report_validates_inputs_without_fixed_historical_counts(monkeypatch, tmp_path, invalid):
    package = tmp_path / "packages/example/package_manifest.yaml"
    robot = tmp_path / "robots/example/robonix_manifest.yaml"
    package.parent.mkdir(parents=True)
    robot.parent.mkdir(parents=True)
    package.write_text("package: {name: example}\n")
    robot.write_text("[" if invalid else "name: example\n")
    output = tmp_path / "report.md"
    monkeypatch.setattr("sys.argv", ["compat_report.py", "--repos", str(tmp_path), "--out", str(output)])
    assert compat_report.main() == (1 if invalid else 0)
    assert output.exists() is not invalid


def test_custom_rpc_and_stream_require_explicit_read_only_configuration():
    from client_gateway.classification import classify

    for mode in ("rpc", "rpc_server_stream"):
        contract = "custom/get_and_reset"
        assert classify(contract, mode, "", "grpc")[1] == "unsupported"
        expected = "query" if mode == "rpc" else "stream"
        assert classify(contract, mode, "", "grpc", {contract})[1] == expected
    assert classify("custom/lookup", "rpc", "", "grpc", {"custom/lookup"})[1] == "query"
