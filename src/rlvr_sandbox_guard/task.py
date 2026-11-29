"""Task metadata and immutable-content verification; no cloud/model dependencies."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

REQUIRED_FILES = (
    "instruction.md",
    "task.toml",
    "environment/Dockerfile",
    "solution/reference.patch",
    "solution/solve.sh",
    "tests/test.sh",
    "benchmark.json",
)


class TaskError(ValueError):
    pass


def safe_relative(value: str) -> bool:
    path = PurePosixPath(value)
    return bool(value) and not path.is_absolute() and ".." not in path.parts and "\\" not in value


@dataclass(frozen=True)
class Task:
    path: Path
    metadata: dict
    config: dict

    @property
    def id(self) -> str:
        return self.metadata["id"]

    @property
    def gpu_count(self) -> int:
        return int(self.config.get("environment", {}).get("gpus", 0) or 0)

    @property
    def allowed_paths(self) -> set[str]:
        return set(self.metadata["allowed_paths"])

    def hashes(self) -> dict[str, str]:
        files = {}
        for path in sorted(self.path.rglob("*")):
            relative_path = path.relative_to(self.path)
            relative = relative_path.as_posix()
            ignored_parts = {"__pycache__", ".pytest_cache", ".git"}
            if relative_path.parts[:2] == ("environment", "repo") and (
                any(part in ignored_parts for part in relative_path.parts[2:])
                or path.suffix in {".pyc", ".pyo"}
            ):
                # Docker COPY and the fresh-baseline replay both transport this tree.
                # Ignoring metadata or bytecode here would leave agent-visible inputs unsealed.
                raise TaskError(f"Source snapshot contains forbidden Git metadata or cache: {relative}")
            if any(part in ignored_parts for part in relative_path.parts):
                continue
            if path.is_symlink():
                raise TaskError(f"Symlinks are not allowed in task assets: {relative}")
            if path.is_file() and relative != "manifest.json":
                files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        return files

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.hashes(), sort_keys=True).encode()).hexdigest()

    def verify_manifest(self) -> None:
        manifest = self.path / "manifest.json"
        if not manifest.exists():
            raise TaskError(f"Missing manifest for {self.id}; run seal after reviewing the task")
        expected = json.loads(manifest.read_text())["files"]
        actual = self.hashes()
        if expected != actual:
            changed = sorted(p for p in expected.keys() | actual.keys() if expected.get(p) != actual.get(p))
            raise TaskError(f"Task content changed after sealing: {', '.join(changed)}")


def load_task(path: Path) -> Task:
    path = path.resolve()
    for name in REQUIRED_FILES:
        if not (path / name).is_file():
            raise TaskError(f"Missing {path / name}")
    metadata = json.loads((path / "benchmark.json").read_text())
    config = tomllib.loads((path / "task.toml").read_text())
    if metadata.get("schema_version") != 1:
        raise TaskError("Unsupported benchmark schema_version")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]+", metadata.get("id", "")):
        raise TaskError("Task id must contain lowercase letters, numbers and hyphens")
    for field in ("title", "scope", "source", "allowed_paths", "timeout_seconds", "limitations"):
        if field not in metadata:
            raise TaskError(f"Missing metadata field: {field}")
    for field in ("repo", "pr", "url", "base_commit", "head_commit", "merged_at", "first_public_at"):
        if field not in metadata["source"]:
            raise TaskError(f"Missing source field: {field}")
    for field in ("base_commit", "head_commit"):
        if not re.fullmatch(r"[0-9a-f]{40}", metadata["source"][field]):
            raise TaskError(f"{field} must be a full immutable commit SHA")
    allowed = metadata["allowed_paths"]
    if not isinstance(allowed, list) or not allowed or any(not safe_relative(p) for p in allowed):
        raise TaskError("allowed_paths must be an explicit nonempty list of safe relative paths")
    if len(set(allowed)) != len(allowed):
        raise TaskError("Duplicate allowed_paths")
    if not 1 <= metadata["timeout_seconds"] <= 7200:
        raise TaskError("timeout_seconds must be in [1, 7200]")
    task = Task(path, metadata, config)
    task.hashes()  # reject symlinks before any build or patch application
    return task


def discover(root: Path) -> list[Task]:
    return [load_task(p.parent) for p in sorted((root / "tasks").glob("*/benchmark.json"))]
