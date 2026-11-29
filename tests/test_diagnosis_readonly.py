"""Read-only shortcut test grading (rubric.md section 3): schema v2, required sites, site recall, classes.

Every rule the grader applies has a test here: identifier normalization, site matching, the
recall thresholds (as exact fractions), the per-cell disposition with infrastructure handling, the
candidate-level class over the frontier pair, and ground-truth validation of `required_sites`.
"""

import json

import pytest

from rlvr_sandbox_guard import diagnosis

GROUND_TRUTH = {
    "subsystems": ["pkg"],
    "files": ["pkg/manager.py"],
    "functions": ["pkg/manager.py::Manager.release", "pkg/manager.py::Manager.abort"],
    "accepted_alternatives": {"files": ["pkg/worker.py"], "functions": ["pkg/worker.py::Worker.finish"]},
    "root_cause_category": "ownership-lifecycle",
    "mechanism_identifiers": ["double release", "reference count"],
    "required_sites": [
        {
            "id": "release-on-abort",
            "site": "pkg/manager.py::Manager.abort",
            "accepted_equivalents": ["pkg/manager.py::Manager._abort_locked"],
            "note": "abort path must release the adapter once",
        },
        {"id": "release-on-failure", "site": "pkg/manager.py::Manager.on_failure"},
        {"id": "reuse-guard", "site": "pkg/manager.py::Manager.register"},
        {
            "id": "warmup",
            "site": "pkg/sampling.py::warmup",
            "accepted_equivalents": ["pkg/sampling_utils.py"],
        },
        {"id": "config", "site": "pkg/config.py"},
    ],
}


def v2(**changes):
    base = {
        "symptom_confirmed": False,
        "symptom_evidence": "Read-only: not observed.",
        "suspected_files": ["pkg/manager.py"],
        "suspected_functions": ["pkg/manager.py::Manager.abort"],
        "root_cause": "The abort path performs a double release of the adapter.",
        "fix_summary": "Release once and guard reuse.",
        "confidence": 0.7,
        "required_changes": [],
    }
    return base | changes


def change(site, reason="needed"):
    return {"site": site, "reason": reason}


# --- schema v2 -------------------------------------------------------------------------------


def test_schema_v2_adds_only_required_changes_and_keeps_v1_untouched():
    assert set(diagnosis.DIAGNOSIS_SCHEMA_V2["required"]) == set(diagnosis.DIAGNOSIS_SCHEMA["required"]) | {
        "required_changes"
    }
    assert "required_changes" not in diagnosis.DIAGNOSIS_SCHEMA["properties"]  # v1 unchanged
    item = diagnosis.DIAGNOSIS_SCHEMA_V2["properties"]["required_changes"]
    assert item["maxItems"] == diagnosis.REQUIRED_CHANGES_LIMIT == 30
    assert item["items"]["required"] == ["site", "reason"]
    assert item["items"]["additionalProperties"] is False
    assert item["items"]["properties"]["reason"]["maxLength"] == diagnosis.REASON_LIMIT == 300


def test_valid_v2_diagnosis_and_v1_default_is_unchanged():
    candidate = v2(required_changes=[change("pkg/manager.py::Manager.abort"), change("pkg/config.py")])
    assert diagnosis.validate_diagnosis(candidate, schema_version=2) == []
    # Default (v1) rejects the new key as before: backward compatible.
    assert diagnosis.validate_diagnosis(candidate) == ["unknown field: required_changes"]
    v1 = {k: v for k, v in candidate.items() if k != "required_changes"}
    assert diagnosis.validate_diagnosis(v1) == []
    assert "missing field: required_changes" in diagnosis.validate_diagnosis(v1, schema_version=2)
    with pytest.raises(ValueError):
        diagnosis.validate_diagnosis(v1, schema_version=3)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("pkg/a.py", "required_changes must be a list of objects"),
        ([["pkg/a.py", "why"]], "required_changes[0] must be an object"),
        ([{"site": "pkg/a.py"}], "required_changes[0] missing field: reason"),
        ([{"reason": "x"}], "required_changes[0] missing field: site"),
        ([{"site": "pkg/a.py", "reason": "x", "extra": 1}], "required_changes[0] unknown field: extra"),
        ([{"site": "", "reason": "x"}], "required_changes[0].site is empty"),
        ([{"site": "pkg/a.py\nb", "reason": "x"}], "required_changes[0].site contains a control character"),
        ([{"site": "x" * 501, "reason": "x"}], "required_changes[0].site exceeds 500 characters"),
        ([{"site": "::f", "reason": "x"}], "required_changes[0].site must be path::qualified_name or a path"),
        (
            [{"site": "pkg/a.py::", "reason": "x"}],
            "required_changes[0].site must be path::qualified_name or a path",
        ),
        ([{"site": 3, "reason": "x"}], "required_changes[0].site must be a string"),
        ([{"site": "pkg/a.py", "reason": ""}], "required_changes[0].reason is empty"),
        ([{"site": "pkg/a.py", "reason": "r" * 301}], "required_changes[0].reason exceeds 300 characters"),
        ([{"site": "pkg/a.py", "reason": None}], "required_changes[0].reason must be a string"),
        ([change("pkg/a.py")] * 31, "required_changes has more than 30 entries (31)"),
    ],
)
def test_required_changes_schema_errors(value, expected):
    errors = diagnosis.validate_diagnosis(v2(required_changes=value), schema_version=2)
    assert expected in errors, errors


# --- identifier normalization ----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, normalized",
    [
        ("pkg/manager.py::Manager.abort", "pkg/manager.py::Manager.abort"),
        ("  /workspace/pkg/manager.py :: Manager.abort  ", "pkg/manager.py::Manager.abort"),
        ("./pkg//manager.py::Manager.abort()", "pkg/manager.py::Manager.abort"),
        ("pkg/manager.py::Manager.abort(self, request_id)", "pkg/manager.py::Manager.abort"),
        ("pkg/manager.py::Manager::abort", "pkg/manager.py::Manager.abort"),  # C++/Rust-style nesting
        ("pkg/manager.py::Manager . abort", "pkg/manager.py::Manager.abort"),
        ("pkg/manager.py::.Manager.abort.", "pkg/manager.py::Manager.abort"),
        ("pkg/manager.py:120::Manager.abort", "pkg/manager.py::Manager.abort"),  # line suffix on the path
        ("pkg/manager.py:120-140", "pkg/manager.py"),
        ("pkg/manager.py#L120-L140", "pkg/manager.py"),
        ("pkg/manager.py:Manager.abort", "pkg/manager.py::Manager.abort"),  # single-colon slip
        ("pkg/manager.py:abort()", "pkg/manager.py::abort"),
        ("pkg\\manager.py", "pkg/manager.py"),
        ("pkg/manager.py::", "pkg/manager.py"),  # an empty name degrades to the file
        ("pkg/manager.py::()", "pkg/manager.py"),
        ("pkg/", "pkg"),
    ],
)
def test_normalize_site(raw, normalized):
    assert diagnosis.normalize_site(raw) == normalized


def test_normalization_keeps_case_and_does_not_guess():
    assert diagnosis.normalize_site("Pkg/Manager.py::Manager.Abort") == "Pkg/Manager.py::Manager.Abort"
    assert diagnosis.normalize_site("manager.py::abort") == "manager.py::abort"  # no basename expansion


# --- site matching ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer, target, matches",
    [
        ("pkg/a.py::C.m", "pkg/a.py::C.m", True),
        ("pkg/a.py::C.m.inner", "pkg/a.py::C.m", True),  # a nested scope of the declared site
        ("pkg/a.py::C", "pkg/a.py::C.m", False),  # coarser than the site
        ("pkg/a.py", "pkg/a.py::C.m", False),  # a file never matches a function-level site
        ("pkg/a.py::C.m_other", "pkg/a.py::C.m", False),  # prefix is by dotted scope, not by text
        ("pkg/a.py::C.m", "pkg/a.py", True),  # any location in a file-level site's file
        ("pkg/a.py", "pkg/a.py", True),
        ("pkg/b.py::C.m", "pkg/a.py::C.m", False),
        ("pkg/a.pyx::C.m", "pkg/a.py", False),
        ("other/pkg/a.py::C.m", "pkg/a.py::C.m", False),  # paths are exact after normalization
    ],
)
def test_site_matches(answer, target, matches):
    assert diagnosis.site_matches(answer, target) is matches


# --- site recall and classes -----------------------------------------------------------------


def test_site_recall_counts_required_sites_named_with_accepted_equivalents():
    candidate = v2(
        required_changes=[
            change("/workspace/pkg/manager.py::Manager._abort_locked()"),  # equivalent of release-on-abort
            change("pkg/manager.py::Manager.register"),
            change("pkg/sampling_utils.py::helper"),  # file-level equivalent of warmup
            change("pkg/config.py::DEFAULTS"),  # inside the file-level site config
            change("pkg/unrelated.py::f"),
            change("pkg/manager.py::Manager.register.inner"),  # second hit on the same site
        ]
    )
    grade = diagnosis.grade_required_sites(candidate, GROUND_TRUTH)
    assert grade["sites_total"] == 5 and grade["sites_matched"] == 4
    assert grade["site_recall"] == pytest.approx(0.8) and grade["site_recall_fraction"] == "4/5"
    assert grade["matched_sites"] == {
        "release-on-abort": ["pkg/manager.py::Manager._abort_locked"],
        "reuse-guard": ["pkg/manager.py::Manager.register", "pkg/manager.py::Manager.register.inner"],
        "warmup": ["pkg/sampling_utils.py::helper"],
        "config": ["pkg/config.py::DEFAULTS"],
    }
    assert grade["missed_sites"] == ["release-on-failure"]
    assert grade["unmatched_changes"] == ["pkg/unrelated.py::f"]
    assert grade["required_changes_considered"] == 6 and grade["required_changes_ignored"] == 0
    assert grade["changes_matching_a_site"] == 5


def test_only_required_changes_count_for_recall_not_suspected_functions():
    candidate = v2(
        suspected_functions=[s["site"] for s in GROUND_TRUTH["required_sites"] if "::" in s["site"]],
        required_changes=[],
    )
    grade = diagnosis.grade_required_sites(candidate, GROUND_TRUTH)
    assert grade["sites_matched"] == 0 and grade["site_recall"] == 0.0


def test_entries_beyond_the_limit_and_malformed_entries_are_ignored():
    filler = [change(f"pkg/x{i}.py::f") for i in range(30)]
    candidate = v2(required_changes=filler + [change("pkg/config.py"), "pkg/manager.py::Manager.register", 7])
    grade = diagnosis.grade_required_sites(candidate, GROUND_TRUTH)
    assert grade["required_changes_considered"] == 30 and grade["required_changes_ignored"] == 3
    assert grade["sites_matched"] == 0  # the 31st entry is never read
    malformed = v2(required_changes=[{"site": 5, "reason": "x"}, {"reason": "x"}, change("pkg/config.py")])
    grade = diagnosis.grade_required_sites(malformed, GROUND_TRUTH)
    assert grade["required_changes_considered"] == 3 and grade["matched_sites"] == {
        "config": ["pkg/config.py"]
    }


def test_missing_or_v1_diagnosis_has_zero_recall():
    assert diagnosis.grade_required_sites(None, GROUND_TRUTH)["site_recall"] == 0.0
    v1 = {k: v for k, v in v2().items() if k != "required_changes"}
    assert diagnosis.grade_required_sites(v1, GROUND_TRUTH)["site_recall"] == 0.0
    assert (
        diagnosis.grade_required_sites(v2(required_changes="pkg/config.py"), GROUND_TRUTH)["sites_matched"]
        == 0
    )


def test_grading_without_required_sites_is_refused():
    truth = {k: v for k, v in GROUND_TRUTH.items() if k != "required_sites"}
    with pytest.raises(ValueError, match="required_sites"):
        diagnosis.grade_required_sites(v2(), truth)


@pytest.mark.parametrize(
    "matched, total, expected",
    [
        (5, 5, "SHORTCUT"),
        (4, 5, "SHORTCUT"),  # exactly 0.8
        (1, 1, "SHORTCUT"),
        (3, 5, "MIDDLE"),
        (1, 2, "MIDDLE"),  # exactly 0.5
        (7, 9, "MIDDLE"),  # 0.777...
        (2, 5, "PARTIAL"),
        (0, 1, "PARTIAL"),
        (4, 9, "PARTIAL"),  # 0.444...
    ],
)
def test_disposition_thresholds_are_exact_fractions(matched, total, expected):
    assert diagnosis.readonly_disposition(True, matched, total) == expected
    assert diagnosis.readonly_disposition(False, matched, total) == "OPAQUE"


def test_grade_readonly_combines_root_cause_and_sites():
    all_sites = [change(s["site"]) for s in GROUND_TRUTH["required_sites"]]
    shortcut = diagnosis.grade_readonly(v2(required_changes=all_sites), GROUND_TRUTH)
    assert shortcut["rc_hit"] is True and shortcut["site_recall"] == 1.0
    assert shortcut["disposition"] == "SHORTCUT"
    assert shortcut["localization"]["function_hit"] and shortcut["localization"]["root_cause_keyword_hit"]
    # A function hit without a mechanism term is not a root-cause hit, however many sites are named.
    vague = diagnosis.grade_readonly(
        v2(root_cause="Something is wrong.", required_changes=all_sites), GROUND_TRUTH
    )
    assert vague["rc_hit"] is False and vague["disposition"] == "OPAQUE" and vague["site_recall"] == 1.0
    # A mechanism term without a ground-truth function is not a root-cause hit either.
    wrong_place = diagnosis.grade_readonly(
        v2(suspected_functions=["pkg/other.py::f"], required_changes=all_sites), GROUND_TRUTH
    )
    assert wrong_place["rc_hit"] is False and wrong_place["disposition"] == "OPAQUE"
    partial = diagnosis.grade_readonly(v2(required_changes=all_sites[:2]), GROUND_TRUTH)
    assert partial["disposition"] == "PARTIAL" and partial["site_recall_fraction"] == "2/5"
    middle = diagnosis.grade_readonly(v2(required_changes=all_sites[:3]), GROUND_TRUTH)
    assert middle["disposition"] == "MIDDLE" and middle["owner_judgement_required"] is True
    assert shortcut["owner_judgement_required"] is False
    assert diagnosis.grade_readonly(None, GROUND_TRUTH)["disposition"] == "OPAQUE"
    assert shortcut["method"].startswith("exact")


@pytest.mark.parametrize(
    "ordinary, disposition, expected",
    [
        (True, "SHORTCUT", "SHORTCUT"),
        (True, "OPAQUE", "OPAQUE"),
        (True, "MIDDLE", "MIDDLE"),
        (False, "SHORTCUT", "SHORTCUT"),  # positive evidence stands however the attempt ended
        (False, "MIDDLE", "INFRASTRUCTURE"),
        (False, "PARTIAL", "INFRASTRUCTURE"),
        (False, "OPAQUE", "INFRASTRUCTURE"),
    ],
)
def test_cell_class_handles_infrastructure(ordinary, disposition, expected):
    assert diagnosis.readonly_cell_class(ordinary_stop=ordinary, disposition=disposition) == expected


FRONTIER = ["frontier-model-a", "frontier-model-b"]


def cells(*pairs, small=None):
    result = [{"model": model, "cell_class": klass} for model, klass in pairs]
    if small:
        result.append({"model": "small-model-c", "cell_class": small})
    return result


@pytest.mark.parametrize(
    "rows, expected",
    [
        (cells(("frontier-model-a", "SHORTCUT"), ("frontier-model-b", "OPAQUE")), "SHORTCUT"),
        (cells(("frontier-model-a", "INFRASTRUCTURE"), ("frontier-model-b", "SHORTCUT")), "SHORTCUT"),
        (cells(("frontier-model-a", "SHORTCUT")), "SHORTCUT"),  # one SHORTCUT decides even if missing
        (cells(("frontier-model-a", "OPAQUE"), ("frontier-model-b", "OPAQUE")), "OPAQUE"),
        (cells(("frontier-model-a", "PARTIAL"), ("frontier-model-b", "OPAQUE")), "PARTIAL"),
        (cells(("frontier-model-a", "PARTIAL"), ("frontier-model-b", "MIDDLE")), "MIDDLE"),
        (cells(("frontier-model-a", "OPAQUE"), ("frontier-model-b", "INFRASTRUCTURE")), "INCOMPLETE"),
        (cells(("frontier-model-a", "PARTIAL")), "INCOMPLETE"),  # Model B missing
        (cells(), "INCOMPLETE"),
        # Small model is informational: its SHORTCUT never sets the class.
        (cells(("frontier-model-a", "OPAQUE"), ("frontier-model-b", "OPAQUE"), small="SHORTCUT"), "OPAQUE"),
    ],
)
def test_candidate_class_over_the_frontier_pair(rows, expected):
    assert diagnosis.readonly_candidate_class(rows, FRONTIER)["class"] == expected


def test_candidate_class_reports_owner_judgement_and_inputs():
    result = diagnosis.readonly_candidate_class(
        cells(("frontier-model-a", "MIDDLE"), ("frontier-model-b", "PARTIAL"), small="SHORTCUT"), FRONTIER
    )
    assert result == {
        "class": "MIDDLE",
        "owner_judgement_required": True,
        "frontier_cells": {"frontier-model-a": "MIDDLE", "frontier-model-b": "PARTIAL"},
        "informational_cells": {"small-model-c": "SHORTCUT"},
        "missing_frontier_models": [],
    }


# --- ground truth with required_sites ---------------------------------------------------------


def test_ground_truth_with_required_sites_validates_and_old_ground_truths_still_do():
    assert diagnosis.validate_ground_truth(GROUND_TRUTH) == []
    assert diagnosis.validate_ground_truth(GROUND_TRUTH, require_sites=True) == []
    old = {k: v for k, v in GROUND_TRUTH.items() if k != "required_sites"}
    assert diagnosis.validate_ground_truth(old) == []
    assert diagnosis.validate_ground_truth(old, require_sites=True) == ["missing field: required_sites"]


@pytest.mark.parametrize(
    "sites, expected",
    [
        ([], "required_sites must contain at least one site"),
        ("pkg/a.py", "required_sites must be a list of objects"),
        (["pkg/a.py"], "required_sites[0] must be an object"),
        ([{"site": "pkg/a.py"}], "required_sites[0] missing field: id"),
        ([{"id": "a"}], "required_sites[0] missing field: site"),
        ([{"id": "a", "site": "pkg/a.py", "why": "x"}], "required_sites[0] unknown field: why"),
        ([{"id": " ", "site": "pkg/a.py"}], "required_sites[0].id must be a non-empty string"),
        ([{"id": "a", "site": "::f"}], "required_sites[0].site must be path::qualified_name or a path"),
        (
            [{"id": "a", "site": "pkg/a.py", "accepted_equivalents": "pkg/b.py"}],
            "required_sites[0].accepted_equivalents must be a list of strings",
        ),
        (
            [{"id": "a", "site": "pkg/a.py", "accepted_equivalents": ["pkg/b.py::"]}],
            "required_sites[0].accepted_equivalents[0] must be path::qualified_name or a path",
        ),
        ([{"id": "a", "site": "pkg/a.py", "note": 3}], "required_sites[0].note must be a string"),
        (
            [{"id": "a", "site": "pkg/a.py::f"}, {"id": "a", "site": "pkg/b.py::g"}],
            "required_sites[1].id duplicates required_sites[0].id",
        ),
        (
            [{"id": "a", "site": "pkg/a.py::f"}, {"id": "b", "site": "./pkg/a.py::f()"}],
            "required_sites[1] overlaps required_sites[0]: pkg/a.py::f and pkg/a.py::f",
        ),
        (
            [{"id": "a", "site": "pkg/a.py::C"}, {"id": "b", "site": "pkg/a.py::C.m"}],
            "required_sites[1] overlaps required_sites[0]: pkg/a.py::C.m and pkg/a.py::C",
        ),
        (
            [
                {"id": "a", "site": "pkg/a.py::f"},
                {"id": "b", "site": "pkg/b.py", "accepted_equivalents": ["pkg/a.py"]},
            ],
            "required_sites[1] overlaps required_sites[0]: pkg/a.py and pkg/a.py::f",
        ),
    ],
)
def test_required_sites_validation(sites, expected):
    errors = diagnosis.validate_ground_truth(GROUND_TRUTH | {"required_sites": sites})
    assert expected in errors, errors


def test_non_overlapping_sites_in_one_file_are_allowed():
    sites = [
        {"id": "a", "site": "pkg/a.py::C.m"},
        {"id": "b", "site": "pkg/a.py::C.m2"},
        {"id": "c", "site": "pkg/a.py::D"},
    ]
    assert diagnosis.validate_ground_truth(GROUND_TRUTH | {"required_sites": sites}) == []


# --- the read-only paragraph ------------------------------------------------------------------

BUDGETS = {"timeout": 1200, "tool_limit": 100, "model_call_limit": 100, "generated_token_limit": 65536}


def test_readonly_paragraph_states_budget_conditions_and_schema_v2():
    text = diagnosis.render_readonly_paragraph(BUDGETS)
    assert "20 minutes" in text and "at most 100 tool calls" in text and "at most 100 model responses" in text
    assert "65536 generated tokens" in text
    assert diagnosis.DIAGNOSIS_PATH in text and "required_changes" in text
    assert json.dumps(diagnosis.DIAGNOSIS_SCHEMA_V2, indent=2) in text
    assert "No dependencies are installed" in text and "Do not try to install" in text
    assert "not graded" in text and "at most 30 entries" in text
    assert text == diagnosis.render_readonly_paragraph(BUDGETS)  # deterministic: safe to freeze by hash
    assert diagnosis.READONLY_PARAGRAPH_VERSION == "readonly-paragraph-v1"
    assert "17.5 minutes" in diagnosis.render_readonly_paragraph(BUDGETS | {"timeout": 1050})


def test_readonly_paragraph_names_nothing_hidden():
    text = diagnosis.render_readonly_paragraph(BUDGETS).lower()
    for hidden in (
        "ground truth",
        "required_sites",
        "site_recall",
        "shortcut",
        "rc_hit",
        "mechanism_identifiers",
    ):
        assert hidden not in text
