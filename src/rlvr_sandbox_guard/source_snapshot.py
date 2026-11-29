"""Bounded snapshots of declared files or production directories, without Git."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

from .task import safe_relative

IGNORED = {"__pycache__", ".pytest_cache", ".git"}


def allowed_source(path: str, scopes: set[str]) -> bool:
    if not safe_relative(path) or any(part in IGNORED for part in Path(path).parts):
        return False
    return any(path == scope or (scope.endswith("/") and path.startswith(scope)) for scope in scopes)


def hashes(root: Path, scopes: set[str]) -> dict[str, str | None]:
    result = {}
    for scope in sorted(scopes):
        if not safe_relative(scope):
            raise ValueError("Unsafe source scope")
        path = root / scope
        # Reject symlink parents as well as final objects.
        for parent in [path, *path.parents]:
            if parent == root:
                break
            if parent.is_symlink():
                raise ValueError("Source scope contains a symlink")
        if scope.endswith("/"):
            if not path.exists():
                continue
            if not path.is_dir():
                raise ValueError("Declared source directory is not a directory")
            entries = []
            for directory, dirs, files in os.walk(path, followlinks=False):
                dirs[:] = [name for name in dirs if name not in IGNORED]
                if any((Path(directory) / name).is_symlink() for name in dirs):
                    raise ValueError("Source directory contains symlink")
                entries.extend(
                    Path(directory) / name
                    for name in files
                    if not name.endswith((".pyc", ".pyo", ".so", ".o", ".a"))
                )
        else:
            entries = [path]
        for entry in entries:
            name = entry.relative_to(root).as_posix()
            if entry.is_symlink():
                raise ValueError("Source file is a symlink")
            if not entry.exists():
                result[name] = None
                continue
            if not stat.S_ISREG(entry.lstat().st_mode):
                raise ValueError("Source entry is not a regular file")
            with entry.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            result[name] = digest
            if len(result) > 100000:
                raise ValueError("Source snapshot exceeds file bound")
    return result


def fingerprint(root: Path, scopes: set[str]) -> str:
    return hashlib.sha256(json.dumps(hashes(root, scopes), sort_keys=True).encode()).hexdigest()


# This trusted source runs under python -I in the disposable container. Only a
# tiny policy and optional hash map travel on stdin; no package install required.
def container_script(mode: str) -> str:
    import inspect

    source = inspect.getsource(allowed_source) + "\n" + inspect.getsource(hashes)
    preamble = (
        "import base64,hashlib,json,os,stat,sys\nfrom pathlib import Path,PurePosixPath\n"
        "def safe_relative(value):\n p=PurePosixPath(value); return bool(value) and not p.is_absolute() "
        "and '..' not in p.parts and '\\\\' not in value\n"
        f"IGNORED={IGNORED!r}\n"
    )
    body = (
        "\npolicy=json.load(sys.stdin);root=Path('/workspace');scopes=set(policy['scopes'])\n"
        "current=hashes(root,scopes)\n"
    )
    if mode == "fingerprint":
        body += "print(hashlib.sha256(json.dumps(current,sort_keys=True).encode()).hexdigest())\n"
    elif mode == "export":
        body += (
            "baseline=policy['baseline']; result={}; total=0\n"
            "for name in sorted(current.keys() | baseline.keys()):\n"
            " if current.get(name)==baseline.get(name): continue\n"
            " if current.get(name) is None: result[name]=None; continue\n"
            " p=root/name\n"
            " if p.stat().st_size>2000000: raise ValueError('Changed file exceeds 2MB')\n"
            " data=p.read_bytes(); total+=len(data)\n"
            " if total>5000000: raise ValueError('Changed source exceeds 5MB')\n"
            " result[name]=base64.b64encode(data).decode()\n"
            "print(json.dumps(result))\n"
        )
    else:
        raise ValueError("Unknown snapshot operation")
    return preamble + source + body
