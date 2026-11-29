"""Do not count missing, skipped or broken tests as successful controls."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path


def read_junit(path: Path) -> dict:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        return {"valid": False, "reason": f"Missing or malformed JUnit report: {exc}"}
    cases = list(root.iter("testcase"))
    if not cases:
        return {"valid": False, "reason": "No tests were collected"}
    failures, errors, skips = [], [], []
    for case in cases:
        name = f"{case.get('classname', '')}::{case.get('name', '')}"
        if case.find("failure") is not None:
            failures.append(name)
        if case.find("error") is not None:
            errors.append(name)
        if case.find("skipped") is not None:
            skips.append(name)
    return {"valid": True, "tests": len(cases), "failures": failures, "errors": errors, "skips": skips}


def classify(returncode: int, report: dict, *, timed_out: bool = False) -> str:
    if timed_out:
        return "timeout"
    if not report.get("valid") or report.get("errors") or report.get("skips"):
        return "infrastructure_error"
    if returncode == 0 and not report["failures"]:
        return "pass"
    if returncode == 1 and report["failures"]:
        return "test_failure"
    return "infrastructure_error"
