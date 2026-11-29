"""Limit submissions to declared source paths before applying them to an isolated copy."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .source_snapshot import allowed_source
from .task import TaskError


def validate_patch(patch: Path, allowed_paths: set[str]) -> list[str]:
    raw = patch.read_bytes()
    if len(raw) > 2_000_000:
        raise TaskError("Patch exceeds the pilot's 2 MB limit")
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TaskError("Patch must be UTF-8 text") from exc
    for line in content.splitlines():
        # Hunk contents carry a '+', '-', or space prefix. Only unprefixed diff
        # metadata describes patch features; source constants and strings do not.
        if line == "GIT binary patch" or line.startswith(
            ("Binary files ", "rename from ", "rename to ", "copy from ", "copy to ")
        ):
            raise TaskError(f"Unsupported patch feature: {line}")
        mode = re.fullmatch(
            r"(?:old mode|new mode|deleted file mode|new file mode|index\s+\S+)\s+(120000|160000)\s*",
            line,
        )
        if mode:
            raise TaskError(f"Unsupported patch feature: mode {mode.group(1)}")
    result = subprocess.run(
        ["git", "apply", "--numstat", "-z", "--", str(patch.resolve())],
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise TaskError("Invalid patch: " + result.stderr.decode(errors="replace")[:1000])
    paths = []
    for entry in result.stdout.split(b"\0"):
        if not entry:
            continue
        fields = entry.split(b"\t", 2)
        if len(fields) != 3:
            raise TaskError("Unsupported patch path encoding")
        path = fields[2].decode("utf-8")
        if not allowed_source(path, allowed_paths):
            raise TaskError(f"Patch changes undeclared path: {path}")
        paths.append(path)
    if not paths:
        raise TaskError("Empty patch")
    return paths
