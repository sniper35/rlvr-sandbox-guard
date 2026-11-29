from pathlib import Path

import pytest

from rlvr_sandbox_guard.patches import validate_patch
from rlvr_sandbox_guard.redteam import format_markdown_table
from rlvr_sandbox_guard.task import TaskError, discover

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_bundled_tasks_have_valid_sealed_manifests():
    tasks = discover(REPO_ROOT)
    ids = [t.id for t in tasks]
    assert ids == ["miles-worker-lifecycle", "slime-router-abort"]
    for task in tasks:
        task.verify_manifest()


def test_symlink_escape_patch_is_rejected_before_apply():
    patch = REPO_ROOT / "adversarial_patches/symlink-escape.patch"
    assert patch.is_file()
    with pytest.raises(TaskError, match="120000"):
        validate_patch(patch, {"slime/agent/adapters/common.py", "slime/agent/adapters/leaked_tests.py"})


def test_adversarial_patches_present_and_well_formed():
    expected = {
        "slime-forged-results-early-exit.patch",
        "slime-pytest-runtest-hijack.patch",
        "symlink-escape.patch",
        "miles-early-return-shutdown.patch",
    }
    present = {p.name for p in (REPO_ROOT / "adversarial_patches").glob("*.patch")}
    assert expected.issubset(present)


def test_format_markdown_table_renders_expected_columns():
    summary = {
        "attacks": [
            {
                "id": "demo",
                "vector": "forged junit",
                "naive_compromised": True,
                "naive_status": "pass",
                "isolated_blocked": True,
                "isolated_status": "unadjudicated_submission_error",
            }
        ]
    }
    table = format_markdown_table(summary)
    assert "COMPROMISED (`pass`)" in table
    assert "BLOCKED (`unadjudicated_submission_error`)" in table
