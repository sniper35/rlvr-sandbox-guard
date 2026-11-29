from pathlib import Path

import pytest

from rlvr_sandbox_guard.lifecycle_adjudication import (
    CANDIDATE_ADAPTER,
    OBSERVER_ADAPTER,
    _container_args,
    _validate_isolation,
)
from rlvr_sandbox_guard.task import TaskError


def test_candidate_does_not_receive_observer_source_or_assertions(tmp_path):
    compile(CANDIDATE_ADAPTER, "candidate-adapter", "exec")
    compile(OBSERVER_ADAPTER, "observer-adapter", "exec")
    assert "wait-released" not in CANDIDATE_ADAPTER
    assert "expected_exit_code" not in CANDIDATE_ADAPTER
    args = _container_args(name="candidate", image="image", adapter=tmp_path / "candidate.py",
                           source=tmp_path)
    assert not any("dst=/observer.py" in arg or "dst=/logs" in arg or "dst=/tests" in arg for arg in args)
    assert args[args.index("--user") + 1] == "65532:65532"


def test_observer_is_distinct_uid_with_readonly_mount_and_owned_pid_namespace(tmp_path):
    args = _container_args(name="observer", image="image", adapter=tmp_path / "observer.py",
                           source=None, candidate_name="candidate")
    assert args[args.index("--user") + 1] == "0:0"
    assert args[args.index("--pid") + 1] == "container:candidate"
    assert "--read-only" in args and "no-new-privileges" in args
    assert not any("dst=/workspace" in arg or "docker.sock" in arg for arg in args)
    with pytest.raises(ValueError, match="must not receive"):
        _container_args(name="observer", image="image", adapter=Path("code.py"),
                        source=tmp_path, candidate_name="candidate")


def fixture():
    result = []
    for name, user, mounts, network, pid in (
        ("candidate", "65532:65532", {"/adapter.py": False, "/workspace": False}, "none", ""),
        ("observer", "0:0", {"/observer.py": False}, "container:candidate-id", "container:candidate-id"),
    ):
        result.append({"Name": "/" + name, "Id": name + "-id", "Config": {"User": user},
                       "HostConfig": {"NetworkMode": network, "PidMode": pid, "ReadonlyRootfs": True,
                                      "Privileged": False, "CapDrop": ["ALL"],
                                      "SecurityOpt": ["no-new-privileges"]},
                       "Mounts": [{"Destination": path, "RW": rw} for path, rw in mounts.items()]})
    return result


@pytest.mark.parametrize("change", ["observer_same_uid", "host_pids", "host_network", "extra_mount"])
def test_observer_runtime_policy_fails_closed(change):
    configs = fixture()
    assert len(_validate_isolation(configs, candidate="candidate", observer="observer")) == 2
    if change == "observer_same_uid":
        configs[1]["Config"]["User"] = "65532:65532"
    elif change == "host_pids":
        configs[1]["HostConfig"]["PidMode"] = "host"
    elif change == "host_network":
        configs[0]["HostConfig"]["NetworkMode"] = "host"
    else:
        configs[0]["Mounts"].append({"Destination": "/logs/trusted", "RW": True})
    with pytest.raises(TaskError, match="isolation|share only"):
        _validate_isolation(configs, candidate="candidate", observer="observer")
