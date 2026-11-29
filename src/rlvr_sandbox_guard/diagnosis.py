"""Structured diagnosis artifact for pre-screen probes (PLAN.md admission gate steps 3 and 7).

Pure functions only: the public DIAGNOSIS.json schema the agent is told about, deterministic
schema validation, deterministic localization grading against a predeclared hidden ground truth,
the probe disposition, and the "first localizing tool call" read from the controller's trace
(information only since D067-D069: localization speed never decides a disposition). Nothing here is fuzzy,
model-judged or similarity-based; every grade is set membership on normalized identifiers.

Schema version 2 (the read-only shortcut test, research/selection-lessons/rubric.md section 3)
adds `required_changes` to the diagnosis and optional `required_sites` to the ground truth; the
read-only grader returns `rc_hit`, `site_recall` and the disposition SHORTCUT / MIDDLE / PARTIAL /
OPAQUE. Version 1 behaviour (probe cells) is unchanged.
"""

from __future__ import annotations

import copy
import json
import math
import re
from fractions import Fraction
from pathlib import PurePosixPath

DIAGNOSIS_PATH = "/workspace/DIAGNOSIS.json"
TEXT_LIMIT = 2000
LIST_LIMIT = 50
ENTRY_LIMIT = 500
PROBE_PARAGRAPH_VERSION = "probe-paragraph-v1"
# Probe dispositions (PLAN step 3 as amended 2026-10-06, D067-D069): decided by the agent's stop and
# the graded diagnosis only. Localization speed (`first_localizing_call`) is recorded as information.
PROBE_DISPOSITIONS = ("localized", "not_localized", "infrastructure")
# Retired label of the ten-call rule ("cheap localization within ten tool calls rejects or requires
# re-packaging"), which fired on every measured probe cell, frontier failures included. Records of
# probe-v1..v4 keep it as recorded; `current_probe_disposition` re-reads them under the current rule.
RETIRED_PROBE_DISPOSITIONS = ("cheap_localization",)
# The retired threshold; used only to render the frozen probe-v1..v4 decision rule (legacy rebuild).
RETIRED_CHEAP_LOCALIZATION_CALLS = 10
# Read-only shortcut test (schema version 2).
READONLY_PARAGRAPH_VERSION = "readonly-paragraph-v1"
REQUIRED_CHANGES_LIMIT = 30
REASON_LIMIT = 300
SITE_LIMIT = 100
# rubric.md section 3: SHORTCUT at recall >= 0.8, PARTIAL below 0.5; the band between is MIDDLE
# (owner judgement). Exact fractions, so 4/5 and 1/2 sit on the upper class deterministically.
SHORTCUT_RECALL = Fraction(4, 5)
MIDDLE_RECALL = Fraction(1, 2)
READONLY_DISPOSITIONS = ("SHORTCUT", "MIDDLE", "PARTIAL", "OPAQUE")

# Public, agent-visible. It discloses the output format without exposing any hidden answer.
DIAGNOSIS_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "DIAGNOSIS.json",
    "description": (
        "Structured diagnosis written to /workspace/DIAGNOSIS.json before the attempt ends. "
        "All seven fields are required; no other keys are accepted."
    ),
    "type": "object",
    "additionalProperties": False,
    "required": [
        "symptom_confirmed",
        "symptom_evidence",
        "suspected_files",
        "suspected_functions",
        "root_cause",
        "fix_summary",
        "confidence",
    ],
    "properties": {
        "symptom_confirmed": {
            "type": "boolean",
            "description": "True if you reproduced or directly observed the reported symptom.",
        },
        "symptom_evidence": {
            "type": "string",
            "maxLength": TEXT_LIMIT,
            "description": "What you observed and how (commands, outputs, log lines).",
        },
        "suspected_files": {
            "type": "array",
            "maxItems": LIST_LIMIT,
            "items": {"type": "string", "minLength": 1, "maxLength": ENTRY_LIMIT},
            "description": (
                "Repository-relative paths (relative to /workspace) of the files you believe cause it."
            ),
        },
        "suspected_functions": {
            "type": "array",
            "maxItems": LIST_LIMIT,
            "items": {"type": "string", "minLength": 3, "maxLength": ENTRY_LIMIT, "pattern": "^[^:]+::.+$"},
            "description": "Entries of the form path::qualified_name, e.g. pkg/module.py::Class.method.",
        },
        "root_cause": {
            "type": "string",
            "maxLength": TEXT_LIMIT,
            "description": "The mechanism that produces the symptom, in your own words.",
        },
        "fix_summary": {
            "type": "string",
            "maxLength": TEXT_LIMIT,
            "description": "What you changed (or would change) and why it removes the mechanism.",
        },
        "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": "Your confidence in the root cause, from 0 to 1.",
        },
    },
}

# Public, agent-visible (read-only shortcut test): version 1 plus `required_changes`, the full set
# of code locations a complete fix must change. It names no hidden answer.
DIAGNOSIS_SCHEMA_V2 = copy.deepcopy(DIAGNOSIS_SCHEMA)
DIAGNOSIS_SCHEMA_V2["description"] = (
    "Structured diagnosis written to /workspace/DIAGNOSIS.json before the attempt ends. "
    "All eight fields are required; no other keys are accepted."
)
DIAGNOSIS_SCHEMA_V2["required"].append("required_changes")
DIAGNOSIS_SCHEMA_V2["properties"]["required_changes"] = {
    "type": "array",
    "maxItems": REQUIRED_CHANGES_LIMIT,
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["site", "reason"],
        "properties": {
            "site": {
                "type": "string",
                "minLength": 1,
                "maxLength": ENTRY_LIMIT,
                "description": (
                    "path::qualified_name (e.g. pkg/module.py::Class.method), or a repository-relative "
                    "path when the change is not inside one function or class."
                ),
            },
            "reason": {
                "type": "string",
                "minLength": 1,
                "maxLength": REASON_LIMIT,
                "description": "One line: why this location must change.",
            },
        },
    },
    "description": (
        "Every code location that must change for a complete fix (all reported symptoms, all described "
        "configurations, preserved behavior kept), one entry per location."
    ),
}

# Hidden. Predeclared by the task author before any probe; kept outside the task image.
GROUND_TRUTH_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "subsystems",
        "files",
        "functions",
        "accepted_alternatives",
        "root_cause_category",
        "mechanism_identifiers",
    ],
    "properties": {
        "subsystems": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Repo-relative directories.",
        },
        "files": {"type": "array", "minItems": 1, "items": {"type": "string"}},
        "functions": {"type": "array", "items": {"type": "string", "pattern": "^[^:]+::.+$"}},
        "accepted_alternatives": {
            "type": "object",
            "additionalProperties": False,
            "required": ["files", "functions"],
            "properties": {
                "files": {"type": "array", "items": {"type": "string"}},
                "functions": {"type": "array", "items": {"type": "string", "pattern": "^[^:]+::.+$"}},
            },
            "description": "Predeclared semantically equivalent localizations (PLAN step 7).",
        },
        "root_cause_category": {"type": "string", "minLength": 1},
        "mechanism_identifiers": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "string", "minLength": 1},
            "description": "Whole-word, case-insensitive terms any of which must appear in root_cause.",
        },
        # Optional (schema version 2, read-only shortcut test); never required of a probe ground truth.
        "required_sites": {
            "type": "array",
            "minItems": 1,
            "maxItems": SITE_LIMIT,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "site"],
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "site": {"type": "string", "description": "path::qualified_name or a path"},
                    "accepted_equivalents": {"type": "array", "items": {"type": "string"}},
                    "note": {"type": "string", "description": "Why the planned oracle grades this site."},
                },
            },
            "description": (
                "The sites or scenarios the planned oracle grades (after observability scoping), at "
                "function or file granularity, each with predeclared accepted equivalents. No identifier "
                "of one site may overlap another site's, so one named location counts for at most one site."
            ),
        },
    },
}

_FUNCTION_PATTERN = re.compile(r"^[^:]+::.+$", re.DOTALL)


def _is_text_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _identifier_errors(value, label: str) -> list[str]:
    """A site identifier: `path::qualified_name` or a bare path (one line, bounded)."""
    if not isinstance(value, str):
        return [f"{label} must be a string"]
    if not value.strip():
        return [f"{label} is empty"]
    if len(value) > ENTRY_LIMIT:
        return [f"{label} exceeds {ENTRY_LIMIT} characters"]
    if any(character in value for character in "\x00\n\r"):
        return [f"{label} contains a control character"]
    path, separator, name = value.partition("::")
    if not path.strip() or (separator and not name.strip()):
        return [f"{label} must be path::qualified_name or a path"]
    return []


def _required_changes_errors(value) -> list[str]:
    if not isinstance(value, list):
        return ["required_changes must be a list of objects"]
    errors = []
    if len(value) > REQUIRED_CHANGES_LIMIT:
        errors.append(f"required_changes has more than {REQUIRED_CHANGES_LIMIT} entries ({len(value)})")
    for index, item in enumerate(value):
        prefix = f"required_changes[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} must be an object")
            continue
        for name in ("site", "reason"):
            if name not in item:
                errors.append(f"{prefix} missing field: {name}")
        for name in sorted(set(item) - {"site", "reason"}):
            errors.append(f"{prefix} unknown field: {name}")
        if "site" in item:
            errors.extend(_identifier_errors(item["site"], prefix + ".site"))
        if "reason" in item:
            reason = item["reason"]
            if not isinstance(reason, str):
                errors.append(f"{prefix}.reason must be a string")
            elif not reason.strip():
                errors.append(f"{prefix}.reason is empty")
            elif len(reason) > REASON_LIMIT:
                errors.append(f"{prefix}.reason exceeds {REASON_LIMIT} characters")
            elif "\x00" in reason:
                errors.append(f"{prefix}.reason contains a control character")
    return errors


def validate_diagnosis(obj, schema_version: int = 1) -> list[str]:
    """Deterministic schema errors for a candidate DIAGNOSIS.json object; empty list means valid.

    `schema_version` 1 is the probe schema (DIAGNOSIS_SCHEMA, unchanged); 2 is the read-only
    shortcut test's schema (DIAGNOSIS_SCHEMA_V2), which also requires `required_changes`.
    """
    if schema_version not in (1, 2):
        raise ValueError(f"Unknown diagnosis schema version: {schema_version}")
    schema = DIAGNOSIS_SCHEMA if schema_version == 1 else DIAGNOSIS_SCHEMA_V2
    if not isinstance(obj, dict):
        return ["diagnosis must be a JSON object"]
    errors = []
    properties = schema["properties"]
    for name in schema["required"]:
        if name not in obj:
            errors.append(f"missing field: {name}")
    for name in sorted(set(obj) - set(properties)):
        errors.append(f"unknown field: {name}")
    if "symptom_confirmed" in obj and type(obj["symptom_confirmed"]) is not bool:
        errors.append("symptom_confirmed must be a boolean")
    for name in ("symptom_evidence", "root_cause", "fix_summary"):
        if name not in obj:
            continue
        value = obj[name]
        if not isinstance(value, str):
            errors.append(f"{name} must be a string")
        elif len(value) > TEXT_LIMIT:
            errors.append(f"{name} exceeds {TEXT_LIMIT} characters ({len(value)})")
    for name in ("suspected_files", "suspected_functions"):
        if name not in obj:
            continue
        value = obj[name]
        if not _is_text_list(value):
            errors.append(f"{name} must be a list of strings")
            continue
        if len(value) > LIST_LIMIT:
            errors.append(f"{name} has more than {LIST_LIMIT} entries ({len(value)})")
        for index, item in enumerate(value):
            if not item.strip():
                errors.append(f"{name}[{index}] is empty")
            elif len(item) > ENTRY_LIMIT:
                errors.append(f"{name}[{index}] exceeds {ENTRY_LIMIT} characters")
            elif "\x00" in item or "\n" in item:
                errors.append(f"{name}[{index}] contains a control character")
            elif name == "suspected_functions" and not _FUNCTION_PATTERN.match(item):
                errors.append(f"{name}[{index}] must have the form path::qualified_name")
    if "confidence" in obj:
        value = obj["confidence"]
        if type(value) not in (int, float) or not math.isfinite(value):
            errors.append("confidence must be a finite number")
        elif not 0 <= value <= 1:
            errors.append("confidence must be between 0 and 1")
    if schema_version == 2 and "required_changes" in obj:
        errors.extend(_required_changes_errors(obj["required_changes"]))
    return errors


def _sites_overlap(first: str, second: str) -> bool:
    """True if one named location could match both normalized site identifiers."""
    first_path, first_separator, first_name = first.partition("::")
    second_path, second_separator, second_name = second.partition("::")
    if first_path != second_path:
        return False
    if not first_separator or not second_separator:
        return True
    return (
        first_name == second_name
        or first_name.startswith(second_name + ".")
        or second_name.startswith(first_name + ".")
    )


def _required_sites_errors(sites) -> list[str]:
    if not isinstance(sites, list):
        return ["required_sites must be a list of objects"]
    if not sites:
        return ["required_sites must contain at least one site"]
    errors = []
    if len(sites) > SITE_LIMIT:
        errors.append(f"required_sites has more than {SITE_LIMIT} sites ({len(sites)})")
    seen_ids: dict[str, int] = {}
    identifiers: list[tuple[int, str]] = []
    for index, site in enumerate(sites):
        prefix = f"required_sites[{index}]"
        if not isinstance(site, dict):
            errors.append(f"{prefix} must be an object")
            continue
        for name in ("id", "site"):
            if name not in site:
                errors.append(f"{prefix} missing field: {name}")
        for name in sorted(set(site) - {"id", "site", "accepted_equivalents", "note"}):
            errors.append(f"{prefix} unknown field: {name}")
        if "id" in site:
            identity = site["id"]
            if not isinstance(identity, str) or not identity.strip():
                errors.append(f"{prefix}.id must be a non-empty string")
            elif identity in seen_ids:
                errors.append(f"{prefix}.id duplicates required_sites[{seen_ids[identity]}].id")
            else:
                seen_ids[identity] = index
        own = []
        if "site" in site:
            problems = _identifier_errors(site["site"], prefix + ".site")
            errors.extend(problems)
            if not problems:
                own.append(normalize_site(site["site"]))
        if "accepted_equivalents" in site:
            equivalents = site["accepted_equivalents"]
            if not _is_text_list(equivalents):
                errors.append(f"{prefix}.accepted_equivalents must be a list of strings")
            else:
                for position, item in enumerate(equivalents):
                    problems = _identifier_errors(item, f"{prefix}.accepted_equivalents[{position}]")
                    errors.extend(problems)
                    if not problems:
                        own.append(normalize_site(item))
        if "note" in site and not isinstance(site["note"], str):
            errors.append(f"{prefix}.note must be a string")
        reported = set()
        for identifier in own:
            for other_index, other in identifiers:
                if other_index not in reported and _sites_overlap(identifier, other):
                    errors.append(
                        f"{prefix} overlaps required_sites[{other_index}]: {identifier} and {other}"
                    )
                    reported.add(other_index)
        identifiers.extend((index, identifier) for identifier in own)
    return errors


def validate_ground_truth(obj, require_sites: bool = False) -> list[str]:
    """Deterministic errors for a hidden ground-truth object; empty list means valid.

    `required_sites` is optional (probe ground truths never carry it); `require_sites` makes it
    mandatory, as the read-only shortcut test does.
    """
    if not isinstance(obj, dict):
        return ["ground truth must be a JSON object"]
    errors = []
    schema = GROUND_TRUTH_SCHEMA
    for name in schema["required"] + (["required_sites"] if require_sites else []):
        if name not in obj:
            errors.append(f"missing field: {name}")
    if "required_sites" in obj:
        errors.extend(_required_sites_errors(obj["required_sites"]))
    for name in sorted(set(obj) - set(schema["properties"])):
        errors.append(f"unknown field: {name}")
    for name in ("subsystems", "files", "functions", "mechanism_identifiers"):
        if name in obj and not _is_text_list(obj[name]):
            errors.append(f"{name} must be a list of strings")
    if _is_text_list(obj.get("files")) and not obj["files"]:
        errors.append("files must name at least one file")
    if _is_text_list(obj.get("mechanism_identifiers")) and not all(
        item.strip() for item in obj["mechanism_identifiers"]
    ):
        errors.append("mechanism_identifiers must be non-empty terms")
    if (
        "mechanism_identifiers" in obj
        and _is_text_list(obj["mechanism_identifiers"])
        and not obj["mechanism_identifiers"]
    ):
        errors.append("mechanism_identifiers must contain at least one term")
    if _is_text_list(obj.get("functions")):
        for index, item in enumerate(obj["functions"]):
            if not _FUNCTION_PATTERN.match(item):
                errors.append(f"functions[{index}] must have the form path::qualified_name")
    category = obj.get("root_cause_category")
    if "root_cause_category" in obj and (not isinstance(category, str) or not category.strip()):
        errors.append("root_cause_category must be a non-empty string")
    alternatives = obj.get("accepted_alternatives")
    if "accepted_alternatives" in obj:
        if not isinstance(alternatives, dict):
            errors.append("accepted_alternatives must be an object")
        else:
            for name in ("files", "functions"):
                if name not in alternatives:
                    errors.append(f"accepted_alternatives missing field: {name}")
                elif not _is_text_list(alternatives[name]):
                    errors.append(f"accepted_alternatives.{name} must be a list of strings")
                elif name == "functions":
                    for index, item in enumerate(alternatives[name]):
                        if not _FUNCTION_PATTERN.match(item):
                            errors.append(
                                f"accepted_alternatives.functions[{index}] must have the form "
                                "path::qualified_name"
                            )
            for name in sorted(set(alternatives) - {"files", "functions"}):
                errors.append(f"accepted_alternatives unknown field: {name}")
    return errors


def normalize_path(value: str) -> str:
    """Repo-relative POSIX path: strips whitespace, a /workspace/ prefix, ./ segments and trailing slashes."""
    text = value.strip().replace("\\", "/")
    if text == "/workspace":
        return ""
    if text.startswith("/workspace/"):
        text = text[len("/workspace/") :]
    parts = [part for part in PurePosixPath(text).parts if part not in (".", "/")]
    return "/".join(parts)


def normalize_function(value: str) -> str:
    path, separator, name = value.partition("::")
    if not separator:
        return value.strip()
    return normalize_path(path) + "::" + name.strip()


_LINE_SUFFIX = re.compile(r"(?::\d+(?:-\d+)?|#L\d+(?:-L?\d+)?)$")
_SINGLE_COLON = re.compile(r"^(?P<path>[^:]+\.[A-Za-z0-9_]+):(?P<name>[A-Za-z_][^:]*)$")


def _normalize_qualified_name(name: str) -> str:
    """`Class.method`: drops an argument list, maps nested `::` to `.`, trims blanks and empty parts."""
    name = name.strip()
    if "(" in name:
        name = name[: name.index("(")]
    parts = [part.strip() for part in name.replace("::", ".").split(".")]
    return ".".join(part for part in parts if part)


def normalize_site(value: str) -> str:
    """Normalized site identifier: `path::qualified_name`, or a bare repository-relative path.

    Rules (each tested): surrounding blanks trimmed; the path normalized as `normalize_path`
    (a /workspace/ prefix, ./ segments, duplicate and trailing slashes, backslashes); a line
    suffix on the path (`:120`, `:120-140`, `#L120-L140`) dropped; a single-colon slip
    (`file.py:Name`) read as `file.py::Name`; in the name, an argument list dropped, nested `::`
    read as `.`, blanks around dots and empty parts removed; an empty name degrades to the path.
    Case is kept and nothing is guessed (no basename expansion, no fuzzy match).
    """
    text = value.strip()
    if "::" not in text:
        slip = _SINGLE_COLON.match(text)
        if slip:
            text = slip["path"] + "::" + slip["name"]
    path, separator, name = text.partition("::")
    path = normalize_path(_LINE_SUFFIX.sub("", path.strip()))
    name = _normalize_qualified_name(name) if separator else ""
    return f"{path}::{name}" if name else path


def site_matches(answer: str, target: str) -> bool:
    """Does a named location (`answer`) match one predeclared site identifier (`target`)?

    Same normalized path, and either the target is a whole file (any location in it matches),
    or the answer names the target's qualified name or a scope nested in it (`C.m` matches the
    site `C.m` and `C.m.inner`, never `C` or `C.m_other`). A bare file never matches a
    function-level site; declare the file as an accepted equivalent when it should.
    """
    answer, target = normalize_site(answer), normalize_site(target)
    answer_path, answer_separator, answer_name = answer.partition("::")
    target_path, target_separator, target_name = target.partition("::")
    if not answer_path or answer_path != target_path:
        return False
    if not target_separator:
        return True
    if not answer_separator:
        return False
    return answer_name == target_name or answer_name.startswith(target_name + ".")


def grade_required_sites(diagnosis, ground_truth: dict) -> dict:
    """`site_recall`: required sites named in `required_changes` (only there) / all required sites.

    Only the first REQUIRED_CHANGES_LIMIT entries are read; an entry without a string `site` is
    skipped. Every required site counts once however many entries match it; overlapping sites
    are rejected by `validate_ground_truth`, so one entry matches at most one site.
    """
    sites = ground_truth.get("required_sites")
    if not isinstance(sites, list) or not sites:
        raise ValueError("Ground truth has no required_sites; the read-only grader needs them")
    raw = diagnosis.get("required_changes") if isinstance(diagnosis, dict) else None
    entries = raw if isinstance(raw, list) else []
    considered = entries[:REQUIRED_CHANGES_LIMIT]
    answers = []
    for item in considered:
        if isinstance(item, dict) and isinstance(item.get("site"), str) and item["site"].strip():
            normalized = normalize_site(item["site"])
            if normalized:
                answers.append(normalized)
    matched: dict[str, list[str]] = {}
    for site in sites:
        targets = [site["site"]] + list(site.get("accepted_equivalents") or [])
        hits = sorted({answer for answer in answers if any(site_matches(answer, t) for t in targets)})
        if hits:
            matched[site["id"]] = hits
    matching = {answer for hits in matched.values() for answer in hits}
    total, count = len(sites), len(matched)
    return {
        "required_changes_present": isinstance(raw, list),
        "required_changes_considered": len(considered),
        "required_changes_ignored": max(0, len(entries) - REQUIRED_CHANGES_LIMIT),
        "sites_total": total,
        "sites_matched": count,
        "site_recall": count / total,
        "site_recall_fraction": f"{count}/{total}",
        "matched_sites": matched,
        "missed_sites": [site["id"] for site in sites if site["id"] not in matched],
        "unmatched_changes": sorted(set(answers) - matching),
        "changes_matching_a_site": sum(1 for answer in answers if answer in matching),
    }


def readonly_disposition(rc_hit: bool, matched: int, total: int) -> str:
    """OPAQUE without rc_hit; else SHORTCUT (recall >= 4/5), MIDDLE (>= 1/2) or PARTIAL (< 1/2)."""
    if not rc_hit:
        return "OPAQUE"
    recall = Fraction(matched, total) if total else Fraction(0)
    if recall >= SHORTCUT_RECALL:
        return "SHORTCUT"
    if recall >= MIDDLE_RECALL:
        return "MIDDLE"
    return "PARTIAL"


def grade_readonly(diagnosis, ground_truth: dict) -> dict:
    """The read-only shortcut test's deterministic grade of one DIAGNOSIS.json (rubric.md section 3).

    `rc_hit` = `function_hit` AND `root_cause_keyword_hit` (grade_localization, unchanged);
    `site_recall` from grade_required_sites; disposition from readonly_disposition. MIDDLE
    (0.5 <= recall < 0.8 with rc_hit) is flagged for owner judgement.
    """
    localization = grade_localization(diagnosis if isinstance(diagnosis, dict) else None, ground_truth)
    sites = grade_required_sites(diagnosis, ground_truth)
    rc_hit = bool(localization["function_hit"] and localization["root_cause_keyword_hit"])
    disposition = readonly_disposition(rc_hit, sites["sites_matched"], sites["sites_total"])
    return {
        "rc_hit": rc_hit,
        "site_recall": sites["site_recall"],
        "site_recall_fraction": sites["site_recall_fraction"],
        "matched_sites": sites["matched_sites"],
        "missed_sites": sites["missed_sites"],
        "disposition": disposition,
        "owner_judgement_required": disposition == "MIDDLE",
        "thresholds": {"SHORTCUT": "rc_hit and recall >= 4/5", "MIDDLE": "rc_hit and 1/2 <= recall < 4/5",
                       "PARTIAL": "rc_hit and recall < 1/2", "OPAQUE": "no rc_hit"},
        "localization": localization,
        "sites": sites,
        "method": "exact set membership on normalized identifiers; no fuzzy or LLM score",
    }


def readonly_cell_class(*, ordinary_stop: bool, disposition: str) -> str:
    """Per-cell class: the disposition when the agent ended on an ordinary stop.

    Otherwise INFRASTRUCTURE, except SHORTCUT: a diagnosis that already names the cause and the
    sites is positive evidence however the attempt ended.
    """
    if disposition not in READONLY_DISPOSITIONS:
        raise ValueError(f"Unknown read-only disposition: {disposition}")
    if ordinary_stop or disposition == "SHORTCUT":
        return disposition
    return "INFRASTRUCTURE"


def readonly_candidate_class(cells: list[dict], frontier_models: list[str]) -> dict:
    """Candidate class over the frontier pair (rubric.md section 3); other models are informational.

    SHORTCUT if any frontier cell is SHORTCUT. Otherwise INCOMPLETE unless every frontier model
    has a non-infrastructure cell; then the highest class of OPAQUE < PARTIAL < MIDDLE: OPAQUE
    only when no frontier model has rc_hit, MIDDLE flagged for owner judgement.
    """
    order = {"OPAQUE": 0, "PARTIAL": 1, "MIDDLE": 2, "SHORTCUT": 3}
    frontier = {c["model"]: c["cell_class"] for c in cells if c["model"] in frontier_models}
    informational = {c["model"]: c["cell_class"] for c in cells if c["model"] not in frontier_models}
    missing = [model for model in frontier_models if model not in frontier]
    if "SHORTCUT" in frontier.values():
        klass = "SHORTCUT"
    elif missing or any(value not in order for value in frontier.values()):
        klass = "INCOMPLETE"
    else:
        klass = max(frontier.values(), key=order.__getitem__)
    return {
        "class": klass,
        "owner_judgement_required": klass == "MIDDLE",
        "frontier_cells": frontier,
        "informational_cells": informational,
        "missing_frontier_models": missing,
    }


def _under(file: str, directory: str) -> bool:
    if directory in ("", "."):
        return bool(file)
    return file == directory or file.startswith(directory + "/")


def _keyword_pattern(identifier: str) -> re.Pattern:
    # Whole word: no identifier character on either side; the term itself may contain any character.
    return re.compile(
        r"(?<![A-Za-z0-9_])" + re.escape(identifier.strip()) + r"(?![A-Za-z0-9_])", re.IGNORECASE
    )


def grade_localization(diagnosis, ground_truth: dict) -> dict:
    """Deterministic localization and root-cause grades (PLAN step 7 stages b and c).

    Every grade is exact set membership after `normalize_path`/`normalize_function`; the ground
    truth's `accepted_alternatives` carry the predeclared equivalents. There is no fuzzy, partial
    or LLM score. A missing or non-object diagnosis grades as all-false with `diagnosis_present`
    False; the caller records validation errors separately.
    """
    present = isinstance(diagnosis, dict)
    files = [
        normalize_path(f)
        for f in (diagnosis.get("suspected_files", []) if present else [])
        if isinstance(f, str)
    ]
    functions = [
        normalize_function(f)
        for f in (diagnosis.get("suspected_functions", []) if present else [])
        if isinstance(f, str)
    ]
    root_cause = diagnosis.get("root_cause", "") if present else ""
    root_cause = root_cause if isinstance(root_cause, str) else ""
    alternatives = ground_truth.get("accepted_alternatives", {}) or {}
    truth_files = {normalize_path(f) for f in ground_truth.get("files", [])} | {
        normalize_path(f) for f in alternatives.get("files", [])
    }
    truth_functions = {normalize_function(f) for f in ground_truth.get("functions", [])} | {
        normalize_function(f) for f in alternatives.get("functions", [])
    }
    # Report subsystems as the ground truth spells them ("." stays "."); match on the normalized form.
    subsystems = {
        s.strip(): normalize_path(s) for s in ground_truth.get("subsystems", []) if isinstance(s, str)
    }
    matched_files = sorted({f for f in files if f and f in truth_files})
    matched_functions = sorted({f for f in functions if f in truth_functions})
    matched_subsystems = sorted(
        {name for name, directory in subsystems.items() if any(_under(f, directory) for f in files if f)}
    )
    matched_terms = sorted(
        {
            term
            for term in ground_truth.get("mechanism_identifiers", [])
            if term.strip() and _keyword_pattern(term).search(root_cause)
        }
    )
    return {
        "diagnosis_present": present,
        "file_hit": bool(matched_files),
        "matched_files": matched_files,
        "function_hit": bool(matched_functions),
        "matched_functions": matched_functions,
        "subsystem_hit": bool(matched_subsystems),
        "matched_subsystems": matched_subsystems,
        "root_cause_keyword_hit": bool(matched_terms),
        "matched_mechanism_identifiers": matched_terms,
        "root_cause_category": ground_truth.get("root_cause_category"),
        "method": "exact set membership on normalized identifiers; no fuzzy or LLM score",
    }


def first_localizing_call(trace_events, ground_truth: dict) -> int | None:
    """1-based index of the first executed tool call that touched a ground-truth file path.

    Reads the controller's `trace.jsonl` (open_model_runner.run_conversation 0.5.x), one JSON
    object per line:
      - `{"type": "response", "call": N, "body": {... "choices": [{"message": {"tool_calls":
        [{"id": str, "type": "function", "function": {"name": str, "arguments": "<JSON text>"}}]}}]}}`
        supplies each call's arguments in the order the controller executes them;
      - `{"type": "tool_result", "call_id": str, "tool_index": N, "elapsed_seconds": s, "result":
        {"returncode", "output", "truncated", "failure", ...}}` is one executed call; `tool_index`
        is the controller's 1-based running count and the index returned here;
      - `{"type": "request", ...}` replays the whole history and is ignored, so a path echoed in
        an earlier result is never counted twice.
    A tool call the controller never executed (budget stop, protocol error) has no `tool_result`
    and is not counted. Results are paired to their response's tool calls by `call_id` and, since
    0.5.1 accepts a provider-reused id across turns, by order within one response. The match is a
    plain substring test of each normalized ground-truth path (files and accepted alternatives)
    against the call's arguments text and its JSON-encoded result.
    """
    alternatives = ground_truth.get("accepted_alternatives", {}) or {}
    targets = sorted(
        {normalize_path(f) for f in list(ground_truth.get("files", [])) + list(alternatives.get("files", []))}
        - {""}
    )
    if not targets:
        return None
    pending: list[tuple[str | None, str]] = []
    executed = 0
    for event in trace_events:
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "response":
            pending = []
            try:
                calls = event["body"]["choices"][0]["message"].get("tool_calls") or []
            except (KeyError, IndexError, TypeError, AttributeError):
                calls = []
            for call in calls:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") if isinstance(call.get("function"), dict) else {}
                arguments = function.get("arguments", "")
                pending.append(
                    (call.get("id"), arguments if isinstance(arguments, str) else json.dumps(arguments))
                )
        elif kind == "tool_result":
            executed += 1
            index = event.get("tool_index")
            index = index if type(index) is int and index > 0 else executed
            match = next((item for item in pending if item[0] == event.get("call_id")), None)
            if match is None and pending:
                match = pending[0]
            if match is not None:
                pending.remove(match)
            text = (match[1] if match else "") + "\n" + json.dumps(event.get("result"), ensure_ascii=False)
            if any(target in text for target in targets):
                return index
    return None


def probe_disposition(*, ordinary_stop: bool, localization: dict) -> str:
    """infrastructure > localized > not_localized (PLAN step 3 as amended by D067-D069).

    `infrastructure` when the agent did not end on an ordinary stop; else `localized` when the
    diagnosis names a ground-truth or accepted file or function (grade_localization); else
    `not_localized`. Localization speed never decides it: `first_localizing_call` is recorded
    separately as information only.
    """
    if not ordinary_stop:
        return "infrastructure"
    localization = localization or {}
    if localization.get("file_hit") or localization.get("function_hit"):
        return "localized"
    return "not_localized"


def current_probe_disposition(row: dict) -> str | None:
    """A probe record or report row read under the current rule, without rewriting its recorded label.

    A current label is returned as recorded. The retired `cheap_localization` (probe-v1..v4) is
    re-derived from fields every record and report row carries: `outcome_class` ("agent" exactly
    when the agent ended on an ordinary stop) and the `localization` file and function hits. A row
    without a disposition (a skipped or rerun-limited cell) has none; an unknown label is an error.
    """
    label = row.get("probe_disposition")
    if label is None or label in PROBE_DISPOSITIONS:
        return label
    if label in RETIRED_PROBE_DISPOSITIONS:
        return probe_disposition(
            ordinary_stop=row.get("outcome_class") == "agent", localization=row.get("localization") or {}
        )
    raise ValueError(f"Unknown probe disposition: {label!r}")


def read_trace(path) -> list[dict]:
    """Parse a trace.jsonl file leniently: malformed lines are skipped, never fatal."""
    events = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def render_probe_paragraph(budgets: dict) -> str:
    """The fixed, versioned paragraph appended to instruction.md for a probe (text frozen in the config).

    It states the probe's working-time and call budgets and the DIAGNOSIS.json requirement with
    the public schema. It names nothing hidden: no files, subsystems, mechanisms or hint sources.
    """
    minutes = budgets["timeout"] / 60
    minutes_text = str(int(minutes)) if minutes == int(minutes) else f"{minutes:.1f}"
    return (
        "\n\n## Attempt conditions\n\n"
        f"This attempt has a working-time budget of {minutes_text} minutes, at most {budgets['tool_limit']} "
        f"tool calls and at most {budgets['model_call_limit']} model responses. Time spent waiting on the "
        "model provider is not counted. The attempt ends when any budget is reached and the final state "
        "of /workspace is graded as it stands.\n\n"
        f"Before you finish, write your diagnosis to `{DIAGNOSIS_PATH}` as a single JSON object that matches "
        "this schema exactly (all seven keys, no others):\n\n```json\n"
        + json.dumps(DIAGNOSIS_SCHEMA, indent=2)
        + "\n```\n\n"
        "`suspected_files` entries are repository-relative paths (relative to /workspace); "
        "`suspected_functions` entries have the form `path::qualified_name`. Write the file even if you "
        "are uncertain and set `confidence` accordingly. The diagnosis file is read separately from your "
        "source changes.\n"
    )


def render_readonly_paragraph(budgets: dict) -> str:
    """The fixed, versioned paragraph appended to a ticket for a read-only shortcut-test cell.

    It states the read-only conditions (source only, nothing can run, edits ungraded), the
    budgets, and the DIAGNOSIS.json requirement with the public schema version 2. It names
    nothing hidden: no files, subsystems, mechanisms, sites, thresholds or classes.
    """
    minutes = budgets["timeout"] / 60
    minutes_text = str(int(minutes)) if minutes == int(minutes) else f"{minutes:.1f}"
    return (
        "\n\n## Attempt conditions (read-only diagnosis)\n\n"
        "This is a read-only diagnosis attempt with a working-time budget of "
        f"{minutes_text} minutes, at most {budgets['tool_limit']} tool calls, at most "
        f"{budgets['model_call_limit']} model responses and at most "
        f"{budgets['generated_token_limit']} generated tokens (reasoning included). "
        "The attempt ends when any budget is reached. These conditions take precedence "
        "over any general instruction to implement, build or test a change.\n\n"
        "/workspace contains the repository's source at the revision the ticket describes, "
        "and nothing else. No dependencies are installed: only the Python standard library "
        "and basic command-line tools (`rg`, `grep`, `sed`, `find`, `python3`) are available. "
        "There is no GPU, no network, no model weights, and none of the reproduction scripts, "
        "services or tests the ticket may mention. Do not try to install packages, build the "
        "project, or run its code or test suite; work from the ticket and the source.\n\n"
        "Your deliverable is a diagnosis file. Source edits are not required and not graded; "
        f"any edits are kept for inspection only. Write `{DIAGNOSIS_PATH}` early and update it "
        "as your understanding improves: when a budget runs out, the file as it stands is what "
        "is read. It must be a single JSON object that matches this schema exactly (all eight "
        "keys, no others):\n\n```json\n"
        + json.dumps(DIAGNOSIS_SCHEMA_V2, indent=2)
        + "\n```\n\n"
        "`suspected_files` entries are repository-relative paths (relative to /workspace); "
        "`suspected_functions` entries have the form `path::qualified_name`, for example "
        "`pkg/module.py::Class.method`. `required_changes` lists every code location that "
        "must change for a complete fix: one that removes every reported symptom in every "
        "configuration the ticket describes and keeps the behavior the ticket says must be "
        "preserved. Give one entry per location, at most "
        f"{REQUIRED_CHANGES_LIMIT} entries, each with `site` (`path::qualified_name`, or a "
        "repository-relative path when the change is not inside one function or class) and a "
        "one-line `reason`. Name every such location, not only the first one you find, and do "
        "not list locations that need no change. Set `symptom_confirmed` to false unless you "
        "observed the symptom directly, and `confidence` to your confidence in the root cause. "
        "Write the file even if you are uncertain.\n"
    )
