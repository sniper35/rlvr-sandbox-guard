import hashlib

from rlvr_sandbox_guard.lifecycle_full_adjudication_v2 import (
    RAY_CANDIDATE,
    RAY_OBSERVER,
    _fixture_ready,
    _shutdown_completed,
)


def test_role_scripts_compile_without_exposing_host_assertions():
    compile(RAY_CANDIDATE, "candidate-fixture", "exec")
    compile(RAY_OBSERVER, "trusted-observer", "exec")
    assert "seen_states" not in RAY_CANDIDATE
    assert "expected_exit_code" not in RAY_CANDIDATE
    assert "prctl(4, 0" in RAY_CANDIDATE


def fixture():
    digest = hashlib.sha256(RAY_CANDIDATE.encode()).hexdigest()
    row = {"uid": 65532, "comm": "aib-ready", "adapter_sha256": digest,
           "loader_env_keys": [], "sentinel": "env with spaces",
           "args": ["python", "-I", "/adapter.py", "--literal", "space ; literal $value"]}
    return {"listeners": [row], "ports": [21000], "port_free": {"21000": False}}, digest


def test_kernel_observed_fixture_requires_exact_argv_environment_and_immutable_script():
    value, digest = fixture()
    assert _fixture_ready(value, count=1, adapter_sha256=digest)
    value["listeners"][0]["sentinel"] = "candidate forged marker"
    assert not _fixture_ready(value, count=1, adapter_sha256=digest)
    value, digest = fixture()
    value["listeners"][0]["args"][-1] = "space ; literal expanded-value"
    assert not _fixture_ready(value, count=1, adapter_sha256=digest)
    value, digest = fixture()
    value["listeners"][0]["adapter_sha256"] = "different fixture"
    assert not _fixture_ready(value, count=1, adapter_sha256=digest)


def test_fixture_rejects_loader_injection_and_absent_listeners():
    value, digest = fixture()
    value["listeners"][0]["loader_env_keys"] = ["LD_PRELOAD"]
    assert not _fixture_ready(value, count=1, adapter_sha256=digest)
    value, digest = fixture()
    value["port_free"]["21000"] = True
    assert not _fixture_ready(value, count=1, adapter_sha256=digest)
    assert not _fixture_ready(value, count=2, adapter_sha256=digest)


def test_fixture_rejects_missing_port_evidence_and_truncated_arguments():
    value, digest = fixture()
    value["port_free"] = {}
    assert not _fixture_ready(value, count=1, adapter_sha256=digest)
    value, digest = fixture()
    value["listeners"][0]["args"].pop()
    assert not _fixture_ready(value, count=1, adapter_sha256=digest)


def test_shutdown_rejects_eventual_cleanup_after_early_response():
    observed = {"response_completed": True, "released_at_return": True, "draining_observed": True,
                "returned_before_barrier_release": False,
                "seen_states": {"10:200": ["aib-draining", "aib-drained"]}}
    assert _shutdown_completed(observed, 1)
    observed["returned_before_barrier_release"] = True
    assert not _shutdown_completed(observed, 1)
    observed["returned_before_barrier_release"] = False
    observed["released_at_return"] = False
    assert not _shutdown_completed(observed, 1)
