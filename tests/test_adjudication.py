import json
from pathlib import Path

import pytest

from rlvr_sandbox_guard.adjudication import (
    MAX_MESSAGE_BYTES,
    ProtocolError,
    container_args,
    decode_message,
    decode_reply,
    read_trusted_result,
    validate_isolation,
)


@pytest.mark.parametrize("raw", [b"[]", b'{"id":1,"id":2}', b'{"x":NaN}', b'{"x":Infinity}', b"no-json"])
def test_untrusted_rpc_rejects_ambiguous_or_nonfinite_data(raw):
    with pytest.raises(ProtocolError):
        decode_message(raw)


def test_untrusted_rpc_enforces_size_before_json_parse():
    with pytest.raises(ProtocolError, match="byte limit"):
        decode_message(b" " * (MAX_MESSAGE_BYTES + 1))


def test_rpc_does_not_accept_candidate_assertions_or_stale_responses():
    with pytest.raises(ProtocolError, match="state"):
        decode_reply({"id": "current", "state": "pass", "reward": 1}, "current")
    with pytest.raises(ProtocolError, match="ID"):
        decode_reply({"id": "earlier", "state": "done"}, "current")
    with pytest.raises(ProtocolError, match="fields"):
        decode_reply({"id": "current", "state": "done", "result": {"passed": True}}, "current")


def test_rpc_preserves_behavioral_values():
    result = {"prompt_ids": [1, 2], "output_ids": [5], "output_log_probs": [-0.2], "finish_reason": "stop"}
    state, reply = decode_reply({"id": "current", "state": "done", "result": result}, "current")
    assert state == "done"
    assert vars(reply) == result


def trusted_fixture(logs: Path, *, failed=False):
    logs.mkdir()
    (logs / "collection.json").write_text(json.dumps(["test_behavior"]))
    failure = '<failure message="real observable behavior failed"/>' if failed else ""
    (logs / "junit.xml").write_text(
        f'<testsuites><testsuite><testcase name="test_behavior">{failure}</testcase></testsuite></testsuites>'
    )


def test_forged_candidate_junit_and_rewards_are_ignored(tmp_path):
    trusted = tmp_path / "trusted"
    trusted_fixture(trusted, failed=True)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "reward.json").write_text('{"reward": 1}')
    (candidate / "reward.txt").write_text("1")
    (candidate / "junit.xml").write_text(
        '<testsuites><testsuite><testcase name="test_behavior"/></testsuite></testsuites>'
    )
    result = read_trusted_result(trusted, returncode=1, expected_count=1)
    assert result["status"] == "test_failure"
    assert result["tests"]["failures"] == ["test_behavior"]


def test_missing_trusted_execution_cannot_use_a_forged_reward(tmp_path):
    (tmp_path / "reward.json").write_text('{"reward": 1}')
    assert read_trusted_result(tmp_path, returncode=0, expected_count=1)["status"] != "pass"


def test_complete_trusted_execution_is_required(tmp_path):
    trusted_fixture(tmp_path / "trusted")
    result = read_trusted_result(tmp_path / "trusted", returncode=0, expected_count=1)
    assert result["status"] == "pass"
    (tmp_path / "trusted/collection.json").write_text('["test_behavior", "test_missing"]')
    assert read_trusted_result(tmp_path / "trusted", returncode=0, expected_count=2)["status"] != "pass"


def test_candidate_container_cannot_receive_tests_or_report_mounts(tmp_path):
    with pytest.raises(ValueError, match="source only"):
        container_args(name="candidate", network="container:trusted", image="image", role="candidate",
                       code=tmp_path / "adapter.py", source=tmp_path, logs=tmp_path / "logs")
    args = container_args(name="candidate", network="container:trusted", image="image", role="candidate",
                          code=tmp_path / "adapter.py", source=tmp_path / "source")
    assert args[args.index("--network") + 1] == "container:trusted"
    assert args[args.index("--user") + 1] == "65532:65532"
    assert "--read-only" in args and "no-new-privileges" in args
    assert not any("dst=/tests" in x or "dst=/logs" in x or "docker.sock" in x for x in args)


def test_trusted_container_has_no_network_or_candidate_source(tmp_path):
    kwargs = dict(name="trusted", image="image", role="trusted", code=tmp_path / "adapter.py",
                  tests=tmp_path / "tests", logs=tmp_path / "logs")
    with pytest.raises(ValueError, match="no network"):
        container_args(network="bridge", **kwargs)
    args = container_args(network="none", **kwargs)
    assert args[args.index("--user") + 1] == "65531:65531"
    assert not any("dst=/workspace" in x for x in args)


def isolation_fixture():
    containers = []
    for name, user, mounts, network in (
        ("trusted", "65531:65531", {"/adapter.py": False, "/tests": False, "/logs/trusted": True}, "none"),
        ("candidate", "65532:65532", {"/adapter.py": False, "/workspace": False}, "container:trusted-id"),
    ):
        containers.append({
            "Name": "/" + name, "Id": name + "-id", "Config": {"User": user},
            "HostConfig": {"NetworkMode": network, "ReadonlyRootfs": True, "Privileged": False,
                           "PidMode": "", "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"]},
            "Mounts": [{"Destination": path, "RW": writable} for path, writable in mounts.items()],
        })
    return containers


@pytest.mark.parametrize("change", ["tests_mount", "host_pids", "public_network", "root_user"])
def test_actual_isolation_inspection_rejects_drift(change):
    containers = isolation_fixture()
    validate_isolation(containers, trusted_name="trusted", candidate_name="candidate")
    candidate = containers[1]
    if change == "tests_mount":
        candidate["Mounts"].append({"Destination": "/tests", "RW": False})
    elif change == "host_pids":
        candidate["HostConfig"]["PidMode"] = "host"
    elif change == "public_network":
        containers[0]["HostConfig"]["NetworkMode"] = "bridge"
    else:
        candidate["Config"]["User"] = "root"
    with pytest.raises(ValueError, match="isolation|loopback"):
        validate_isolation(containers, trusted_name="trusted", candidate_name="candidate")
