import json
from pathlib import Path

import pytest

from rlvr_sandbox_guard.patches import validate_patch
from rlvr_sandbox_guard.results import classify, read_junit
from rlvr_sandbox_guard.task import Task, TaskError


def patch_for(path: str) -> str:
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"


def test_patch_allows_only_declared_source(tmp_path: Path):
    patch = tmp_path / "submission.patch"
    patch.write_text(patch_for("package/module.py"))
    assert validate_patch(patch, {"package/module.py"}) == ["package/module.py"]
    patch.write_text(patch_for("tests/test_contract.py"))
    with pytest.raises(TaskError, match="undeclared"):
        validate_patch(patch, {"package/module.py"})


@pytest.mark.parametrize("path", ["../outside.py", "/absolute.py", "package/../../outside.py"])
def test_patch_rejects_escaping_paths(tmp_path: Path, path: str):
    patch = tmp_path / "submission.patch"
    patch.write_text(patch_for(path))
    with pytest.raises(TaskError):
        validate_patch(patch, {path})


def test_patch_rejects_symlink_creation(tmp_path: Path):
    patch = tmp_path / "symlink.patch"
    patch.write_text(
        "diff --git a/module.py b/module.py\nnew file mode 120000\n"
        "--- /dev/null\n+++ b/module.py\n@@ -0,0 +1 @@\n+/tests/test_contract.py\n"
    )
    with pytest.raises(TaskError, match="120000"):
        validate_patch(patch, {"module.py"})


@pytest.mark.parametrize("mode", ["120000", "160000"])
def test_patch_rejects_existing_symlink_or_submodule_mode(tmp_path: Path, mode: str):
    patch = tmp_path / "unsupported.patch"
    patch.write_text(
        "diff --git a/module.py b/module.py\n"
        f"index abc123..def456 {mode}\n"
        "--- a/module.py\n+++ b/module.py\n@@ -1 +1 @@\n-old\n+new\n"
    )
    with pytest.raises(TaskError, match=mode):
        validate_patch(patch, {"module.py"})


@pytest.mark.parametrize(
    "source_line",
    [
        "limit = 120000",
        "limit = 160000",
        "# rename from old_name",
        'message = "GIT binary patch"',
        'message = "Binary files differ"',
    ],
)
def test_patch_accepts_feature_like_text_inside_source(tmp_path: Path, source_line: str):
    patch = tmp_path / "ordinary.patch"
    patch.write_text(patch_for("module.py").replace("+new\n", f"+{source_line}\n"))
    assert validate_patch(patch, {"module.py"}) == ["module.py"]


@pytest.mark.parametrize("metadata", ["GIT binary patch", "rename from original.py", "copy from original.py"])
def test_patch_still_rejects_unsupported_diff_metadata(tmp_path: Path, metadata: str):
    patch = tmp_path / "unsupported.patch"
    patch.write_text(patch_for("module.py").replace("--- a/", f"{metadata}\n--- a/", 1))
    with pytest.raises(TaskError, match="Unsupported patch feature"):
        validate_patch(patch, {"module.py"})


def sealed_minimal_task(path: Path) -> Task:
    source = path / "environment/repo/module.py"
    source.parent.mkdir(parents=True)
    source.write_text("value = 1\n")
    task = Task(path, {}, {})
    (path / "manifest.json").write_text(json.dumps({"files": task.hashes()}))
    return task


@pytest.mark.parametrize(
    "unsealed_path",
    [
        ".git",
        ".git/objects/future-solution",
        "package/__pycache__/module.cpython-312.pyc",
        ".pytest_cache/v/cache/nodeids",
        "module.pyc",
        "module.pyo",
    ],
)
def test_source_metadata_and_bytecode_cannot_bypass_seal(tmp_path: Path, unsealed_path: str):
    task = sealed_minimal_task(tmp_path)
    added = tmp_path / "environment/repo" / unsealed_path
    added.parent.mkdir(parents=True, exist_ok=True)
    added.write_bytes(b"must not reach an evaluated workspace")
    with pytest.raises(TaskError, match="Source snapshot contains forbidden"):
        task.verify_manifest()


def test_source_git_symlink_is_rejected_before_transport(tmp_path: Path):
    task = sealed_minimal_task(tmp_path / "task")
    outside = tmp_path / "future-history"
    outside.mkdir()
    (task.path / "environment/repo/.git").symlink_to(outside, target_is_directory=True)
    with pytest.raises(TaskError, match="Source snapshot contains forbidden"):
        task.verify_manifest()


def test_external_pytest_caches_do_not_change_task_seal(tmp_path: Path):
    task = sealed_minimal_task(tmp_path)
    digest = task.digest()
    cache = tmp_path / "tests/__pycache__/test_contract.cpython-312.pyc"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"local verifier development cache")
    task.verify_manifest()
    assert task.digest() == digest


def test_junit_classifies_expected_failure_vs_environment_failure(tmp_path: Path):
    path = tmp_path / "junit.xml"
    path.write_text(
        '<testsuites><testsuite><testcase classname="contract" name="behavior">'
        '<failure message="assertion failed"/></testcase></testsuite></testsuites>'
    )
    report = read_junit(path)
    assert classify(1, report) == "test_failure"
    assert report["failures"] == ["contract::behavior"]
    path.write_text(
        '<testsuites><testsuite><testcase name="collection">'
        '<error message="ImportError"/></testcase></testsuite></testsuites>'
    )
    assert classify(2, read_junit(path)) == "infrastructure_error"


@pytest.mark.parametrize(
    "xml",
    ["<testsuites/>", "broken xml", '<testsuite><testcase name="gpu"><skipped/></testcase></testsuite>'],
)
def test_missing_or_skipped_execution_cannot_qualify(tmp_path: Path, xml: str):
    path = tmp_path / "junit.xml"
    path.write_text(xml)
    assert classify(0, read_junit(path)) == "infrastructure_error"


def test_missing_junit_and_timeout_are_not_test_failures(tmp_path: Path):
    assert classify(1, read_junit(tmp_path / "absent.xml")) == "infrastructure_error"
    assert classify(1, {}, timed_out=True) == "timeout"
