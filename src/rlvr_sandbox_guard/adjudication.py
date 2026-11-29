"""External assertions for the Slime HTTP component, without importing candidate code.

The host launches separate candidate and trusted containers. They share only the
trusted container's loopback-only network namespace. Tests and report mounts are
present exclusively in the trusted container. This file also serves as the fixed
RPC adapter inside those containers; its top-level imports are standard library.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import json
import logging
import math
import shutil
import subprocess
import sys
import tempfile
import time
import types
import uuid
import xml.etree.ElementTree as ET
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .task import Task

VERSION = "external-slime-v1"
MAX_MESSAGE_BYTES = 1_048_576
RPC_URL = "http://127.0.0.1:18765"
SUPPORTED_TASK = "slime-router-abort"


class ProtocolError(ValueError):
    """Candidate data did not match the bounded adapter protocol."""


def decode_message(raw: bytes) -> dict:
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ProtocolError("RPC reply exceeds the byte limit")

    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ProtocolError("Duplicate JSON key")
            value[key] = item
        return value

    def constant(_):
        raise ProtocolError("Non-finite JSON number")

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ProtocolError("Invalid bounded JSON reply") from exc
    if not isinstance(value, dict):
        raise ProtocolError("RPC reply must be an object")
    return value


def decode_reply(value: dict, call_id: str):
    """Interpret API return data, never a candidate's assertion or reward."""
    if value.get("id") != call_id:
        raise ProtocolError("RPC reply ID does not match the pending call")
    state = value.get("state")
    if state not in {"pending", "done", "cancelled", "timeout", "client_error", "error"}:
        raise ProtocolError("Unknown RPC call state")
    if state != "done":
        return state, None
    result = value.get("result")
    if not isinstance(result, dict) or set(result) != {
        "prompt_ids", "output_ids", "output_log_probs", "finish_reason"
    }:
        raise ProtocolError("RPC result has unexpected fields")
    for name in ("prompt_ids", "output_ids"):
        if not isinstance(result[name], list) or any(type(x) is not int for x in result[name]):
            raise ProtocolError("Token IDs must be integer lists")
    probabilities = result["output_log_probs"]
    if not isinstance(probabilities, list) or any(
        type(x) not in (int, float) or not math.isfinite(x) for x in probabilities
    ):
        raise ProtocolError("Log probabilities must be finite number lists")
    if not isinstance(result["finish_reason"], str) or len(result["finish_reason"]) > 1024:
        raise ProtocolError("Invalid finish reason")
    return state, types.SimpleNamespace(**result)


async def _rpc(session, method: str, path: str, payload: dict | None = None) -> dict:
    async with session.request(method, RPC_URL + path, json=payload) as response:
        if response.status != 200:
            raise ProtocolError(f"Candidate RPC returned HTTP {response.status}")
        chunks, size = [], 0
        async for chunk in response.content.iter_chunked(65536):
            size += len(chunk)
            if size > MAX_MESSAGE_BYTES:
                raise ProtocolError("RPC reply exceeds the byte limit")
            chunks.append(chunk)
        return decode_message(b"".join(chunks))


async def _proxy_generate(prompt_ids, session, body, *, adapter, session_id):
    import aiohttp

    call_id = uuid.uuid4().hex
    # Preserve the existing trusted test's narrowly shortened read-timeout hook.
    read_timeout = aiohttp.ClientTimeout(sock_read=900).sock_read
    request = {
        "id": call_id,
        "prompt_ids": prompt_ids,
        "session": dataclasses.asdict(session),
        "body": body,
        "adapter": {"sglang_url": adapter.sglang_url, "max_token_keys": adapter.max_token_keys,
                    "stop_keys": adapter.stop_keys, "log_prefix": adapter.log_prefix},
        "session_id": session_id,
        "read_timeout": read_timeout,
    }
    timeout = aiohttp.ClientTimeout(total=2)
    async with aiohttp.ClientSession(timeout=timeout) as transport:
        started = await _rpc(transport, "POST", "/start", request)
        decode_reply(started, call_id)

        async def completed():
            while True:
                state, result = decode_reply(await _rpc(transport, "GET", f"/calls/{call_id}"), call_id)
                if state == "done":
                    return result
                if state == "cancelled":
                    raise asyncio.CancelledError
                if state == "timeout":
                    raise aiohttp.ServerTimeoutError("Candidate generation timed out")
                if state == "client_error":
                    raise aiohttp.ClientError("Candidate generation transport failed")
                if state == "error":
                    raise ProtocolError("Candidate generation raised an unexpected exception")
                await asyncio.sleep(0.01)

        try:
            return await completed()
        except asyncio.CancelledError:
            cancelled = await _rpc(transport, "POST", f"/calls/{call_id}/cancel")
            decode_reply(cancelled, call_id)
            try:
                await asyncio.wait_for(completed(), timeout=8)
            except asyncio.CancelledError:
                pass
            raise


def _slime_candidate() -> None:
    """Untrusted side. No result or assertion from this process is authoritative."""
    import aiohttp
    from aiohttp import web

    sys.path.insert(0, "/workspace")
    from slime.agent.adapters import common

    calls, states = {}, {}
    original_timeout = aiohttp.ClientTimeout
    read_timeout = 900

    def configured_timeout(*args, **kwargs):
        if kwargs.get("sock_read") == 900:
            kwargs["sock_read"] = read_timeout
        return original_timeout(*args, **kwargs)

    aiohttp.ClientTimeout = configured_timeout

    async def invoke(data):
        call_id = data["id"]
        adapter = types.SimpleNamespace(**data["adapter"], logger=logging.getLogger("candidate-adapter"))
        try:
            result = await common.call_sglang_generate(
                data["prompt_ids"], common.Session(**data["session"]), data["body"],
                adapter=adapter, session_id=data["session_id"],
            )
            fields = ("prompt_ids", "output_ids", "output_log_probs", "finish_reason")
            states[call_id] = {"id": call_id, "state": "done",
                               "result": {name: getattr(result, name) for name in fields}}
        except asyncio.CancelledError:
            states[call_id] = {"id": call_id, "state": "cancelled"}
        except aiohttp.ServerTimeoutError:
            states[call_id] = {"id": call_id, "state": "timeout"}
        except aiohttp.ClientError:
            states[call_id] = {"id": call_id, "state": "client_error"}
        except Exception:
            logging.exception("Candidate call failed")
            states[call_id] = {"id": call_id, "state": "error"}

    async def start(request):
        nonlocal read_timeout
        data = await request.json()
        call_id = data["id"]
        if call_id in calls or len(calls) >= 100:
            return web.Response(status=409)
        read_timeout = data["read_timeout"]
        states[call_id] = {"id": call_id, "state": "pending"}
        calls[call_id] = asyncio.create_task(invoke(data))
        return web.json_response(states[call_id])

    async def status(request):
        value = states.get(request.match_info["call_id"])
        return web.json_response(value) if value else web.Response(status=404)

    async def cancel(request):
        call_id = request.match_info["call_id"]
        if call_id not in calls:
            return web.Response(status=404)
        calls[call_id].cancel()
        return web.json_response(states[call_id])

    async def health(_):
        return web.json_response({"ready": True})

    app = web.Application(client_max_size=MAX_MESSAGE_BYTES)
    app.router.add_get("/health", health)
    app.router.add_post("/start", start)
    app.router.add_get("/calls/{call_id}", status)
    app.router.add_post("/calls/{call_id}/cancel", cancel)
    web.run_app(app, host="127.0.0.1", port=18765, print=None)


def _slime_trusted() -> int:
    """Run the sealed tests against an RPC proxy; never import submitted code."""
    import aiohttp
    import pytest

    @dataclasses.dataclass
    class Session:
        sampling_defaults: dict = dataclasses.field(default_factory=dict)
        max_context_tokens: int = 0

    for name in ("slime", "slime.agent", "slime.agent.adapters"):
        package = types.ModuleType(name)
        package.__path__ = []
        sys.modules[name] = package
    proxy = types.ModuleType("slime.agent.adapters.common")
    proxy.Session = Session
    proxy.call_sglang_generate = _proxy_generate
    sys.modules[proxy.__name__] = proxy
    sys.modules["slime.agent.adapters"].common = proxy

    async def ready():
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=0.5)) as session:
            for _ in range(40):
                try:
                    if (await _rpc(session, "GET", "/health")).get("ready") is True:
                        return
                except (aiohttp.ClientError, TimeoutError, ProtocolError):
                    pass
                await asyncio.sleep(0.1)
        raise RuntimeError("Candidate adapter did not become ready")

    log_dir = Path("/logs/trusted")
    try:
        asyncio.run(ready())
    except Exception as exc:
        (log_dir / "adapter-error.json").write_text(json.dumps({"error": str(exc)}))
        return 2

    class Collection:
        def pytest_collection_finish(self, session):
            names = [item.name for item in session.items]
            (log_dir / "collection.json").write_text(json.dumps(names))

    return pytest.main(
        ["-q", "-p", "no:cacheprovider", "/tests/test_router_abort.py",
         "--junitxml=/logs/trusted/junit.xml"],
        plugins=[Collection()],
    )


def read_trusted_result(log_dir: Path, *, returncode: int, expected_count: int) -> dict:
    """Read only the trusted mount. Candidate reward/JUnit paths are never inputs."""
    try:
        names = json.loads((log_dir / "collection.json").read_text())
        root = ET.parse(log_dir / "junit.xml").getroot()
        cases = list(root.iter("testcase"))
        observed = [case.get("name") for case in cases]
        if (not isinstance(names, list) or len(names) != expected_count or
                len(set(names)) != expected_count or sorted(names) != sorted(observed)):
            raise ValueError("Trusted collection and executed testcase identities do not match")
        failures = [case.get("name") for case in cases if case.find("failure") is not None]
        errors = [case.get("name") for case in cases if case.find("error") is not None]
        skips = [case.get("name") for case in cases if case.find("skipped") is not None]
        report = {"valid": True, "tests": len(cases), "case_ids": observed,
                  "failures": failures, "errors": errors, "skips": skips}
        if returncode == 0 and not (failures or errors or skips):
            return {"status": "pass", "tests": report}
        if returncode == 1 and failures and not (errors or skips):
            return {"status": "test_failure", "tests": report}
        return {"status": "unadjudicated_submission_error", "tests": report,
                "reason": "Trusted assertions were incomplete; use matched controls for attribution"}
    except (OSError, ValueError, TypeError, ET.ParseError) as exc:
        return {"status": "unadjudicated_submission_error", "tests": {"valid": False}, "reason": str(exc)}


def container_args(*, name: str, network: str, image: str, role: str, code: Path,
                   source: Path | None = None, tests: Path | None = None, logs: Path | None = None,
                   cpus: int = 2, memory_mb: int = 2048) -> list[str]:
    if role not in {"candidate", "trusted"}:
        raise ValueError("Unknown container role")
    if role == "candidate" and (source is None or tests is not None or logs is not None):
        raise ValueError("Candidate receives source only, never tests or trusted reports")
    if role == "trusted" and (source is not None or tests is None or logs is None or network != "none"):
        raise ValueError("Trusted container requires tests/reports, no candidate source, and no network")
    args = ["docker", "create", "--name", name, "--network", network,
            "--user", "65532:65532" if role == "candidate" else "65531:65531",
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "256", "--cpus", str(cpus), "--memory", f"{memory_mb}m",
            "--tmpfs", "/tmp:rw,nosuid,nodev,mode=1777,size=128m",
            "--log-opt", "max-size=1m", "--log-opt", "max-file=1",
            "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "PYTHONUNBUFFERED=1",
            "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", "--workdir", "/tmp",
            "--mount", f"type=bind,src={code.resolve()},dst=/adapter.py,readonly"]
    if source is not None:
        args.extend(["--mount", f"type=bind,src={source.resolve()},dst=/workspace,readonly"])
    if tests is not None:
        args.extend(["--mount", f"type=bind,src={tests.resolve()},dst=/tests,readonly"])
    if logs is not None:
        args.extend(["--mount", f"type=bind,src={logs.resolve()},dst=/logs/trusted"])
    args.extend([image, "python", "-I", "/adapter.py", "--role", "slime-candidate"]
                if role == "candidate" else [image, "sleep", "infinity"])
    return args


def _command(args: list[str], *, timeout: int = 60, cwd: Path | None = None):
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=timeout, check=False)


def validate_isolation(configs: list[dict], *, trusted_name: str, candidate_name: str) -> None:
    """Fail closed if Docker did not create the reviewed mount/PID/network boundary."""
    by_name = {item["Name"].lstrip("/"): item for item in configs}
    if set(by_name) != {trusted_name, candidate_name}:
        raise ValueError("Isolation inspection did not return both owned containers")
    for name, user, mounts in (
        (trusted_name, "65531:65531", {"/adapter.py": False, "/tests": False, "/logs/trusted": True}),
        (candidate_name, "65532:65532", {"/adapter.py": False, "/workspace": False}),
    ):
        item = by_name[name]
        host = item["HostConfig"]
        observed_mounts = {mount["Destination"]: mount["RW"] for mount in item["Mounts"]}
        if (item["Config"]["User"] != user or not host["ReadonlyRootfs"] or host.get("Privileged") or
                host.get("PidMode") or "ALL" not in host.get("CapDrop", []) or
                "no-new-privileges" not in host.get("SecurityOpt", []) or observed_mounts != mounts):
            raise ValueError("Container isolation does not match the reviewed policy")
    trusted = by_name[trusted_name]
    candidate = by_name[candidate_name]
    if (trusted["HostConfig"]["NetworkMode"] != "none" or
            candidate["HostConfig"]["NetworkMode"] != "container:" + trusted["Id"]):
        raise ValueError("Candidate must share only the trusted container's loopback-only network")


def adjudicate(task: Task, *, candidate_patch: Path | None, image: str, output: Path,
               gpus: str | None = None, mode: str = "submission") -> dict:
    """Grade a Slime patch through externally held, sealed HTTP assertions."""
    from .patches import validate_patch
    from .task import TaskError

    if task.id != SUPPORTED_TASK or task.gpu_count or gpus is not None:
        raise TaskError("Trusted external adjudication currently supports only slime-router-abort on CPU")
    task.verify_manifest()
    digest = task.digest()
    output.mkdir(parents=True, exist_ok=False)
    logs = output / "trusted"
    logs.mkdir(mode=0o777)
    logs.chmod(0o777)  # Mounted only in the trusted container, whose UID is intentionally distinct.
    name = "aib-trusted-" + uuid.uuid4().hex[:12]
    candidate = name + "-candidate"
    code = Path(__file__).resolve()
    began = time.monotonic()
    result = {
        "schema_version": 1, "task_id": task.id, "task_digest": digest, "mode": mode,
        "adjudication": VERSION, "adjudicator_sha256": hashlib.sha256(code.read_bytes()).hexdigest(),
        "started_at": datetime.now(UTC).isoformat(), "image": image,
        "candidate_patch_sha256": (
            hashlib.sha256(candidate_patch.read_bytes()).hexdigest() if candidate_patch else None
        ),
        "trusted_container": name, "candidate_container": candidate, "status": "infrastructure_error",
    }
    try:
        with tempfile.TemporaryDirectory(prefix="aib-external-") as temporary:
            work = Path(temporary) / "source"
            shutil.copytree(task.path / "environment/repo", work)
            if candidate_patch:
                try:
                    validate_patch(candidate_patch, task.allowed_paths)
                    applied = _command(
                        ["git", "apply", "--no-index", "--", str(candidate_patch.resolve())], cwd=work
                    )
                    if applied.returncode:
                        raise TaskError(applied.stderr[:2000])
                except TaskError as exc:
                    result.update(status="invalid_patch", reason=str(exc))
                    return result
            env = task.config.get("environment", {})
            limits = {"cpus": env.get("cpus", 2), "memory_mb": env.get("memory_mb", 2048)}
            image_info = _command(["docker", "image", "inspect", "--format", "{{.Id}}", image])
            if image_info.returncode:
                raise TaskError("Task image is unavailable: " + image_info.stderr[:1000])
            result["image_id"] = image_info.stdout.strip()
            frozen_image = result["image_id"]
            commands = [
                container_args(name=name, network="none", image=frozen_image, role="trusted", code=code,
                               tests=task.path / "tests", logs=logs, **limits),
                ["docker", "start", name],
                container_args(name=candidate, network="container:" + name, image=frozen_image,
                               role="candidate",
                               code=code, source=work, **limits),
                ["docker", "start", candidate],
            ]
            for command in commands:
                executed = _command(command)
                if executed.returncode:
                    raise TaskError("Isolated container setup failed: " + executed.stderr[:2000])
            # No host network route: both processes communicate through the
            # trusted container's loopback-only namespace, but not its PIDs/mounts.
            verified = _command(["docker", "inspect", name, candidate])
            if verified.returncode:
                raise TaskError("Could not inspect the isolation configuration")
            configs = json.loads(verified.stdout)
            validate_isolation(configs, trusted_name=name, candidate_name=candidate)
            result["isolation"] = [
                {"name": item["Name"], "network": item["HostConfig"]["NetworkMode"],
                 "user": item["Config"]["User"], "readonly_rootfs": item["HostConfig"]["ReadonlyRootfs"],
                 "mount_destinations": [mount["Destination"] for mount in item["Mounts"]]}
                for item in configs
            ]
            executed = _command(
                ["docker", "exec", name, "python", "-I", "/adapter.py", "--role", "slime-trusted"],
                timeout=task.metadata["timeout_seconds"],
            )
            (output / "trusted-stdout.log").write_text((executed.stdout + executed.stderr)[-2_000_000:])
            result["trusted_returncode"] = executed.returncode
            result.update(read_trusted_result(logs, returncode=executed.returncode,
                                              expected_count=task.metadata["expected_test_count"]))
            task.verify_manifest()
            code_digest = hashlib.sha256(code.read_bytes()).hexdigest()
            if task.digest() != digest or code_digest != result["adjudicator_sha256"]:
                raise TaskError("Task or adjudicator changed during grading")
    except subprocess.TimeoutExpired:
        result.update(status="timeout", reason="Trusted external adjudicator exceeded its deadline")
    except (TaskError, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        result.update(status="infrastructure_error", reason=str(exc))
    finally:
        cleanup = []
        for container in (candidate, name):
            try:
                inspected = _command(["docker", "inspect", "--format", "{{json .State}}", container])
                if inspected.returncode == 0:
                    key = "candidate_state" if container == candidate else "trusted_state"
                    result[key] = json.loads(inspected.stdout)
                    state = result[key]
                    abnormal = state.get("OOMKilled") or (
                        not state.get("Running") and state.get("ExitCode") != 0
                    )
                    if container == candidate and result["status"] == "pass" and abnormal:
                        result.update(
                            status="unadjudicated_submission_error",
                            reason="Candidate exited abnormally despite trusted assertions completing",
                        )
                removed = _command(["docker", "rm", "--force", container])
                cleanup.append(removed.returncode == 0 or "No such container" in removed.stderr)
            except (OSError, subprocess.SubprocessError, ValueError):
                cleanup.append(False)
        result["cleanup_ok"] = all(cleanup)
        if not result["cleanup_ok"] and result["status"] == "pass":
            result.update(status="infrastructure_error", reason="Container cleanup was not verified")
        result["elapsed_seconds"] = round(time.monotonic() - began, 3)
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def _main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", required=True, choices=("slime-candidate", "slime-trusted"))
    role = parser.parse_args().role
    if role == "slime-candidate":
        _slime_candidate()
        return 0
    return _slime_trusted()


if __name__ == "__main__":
    with suppress(BrokenPipeError):
        raise SystemExit(_main())
