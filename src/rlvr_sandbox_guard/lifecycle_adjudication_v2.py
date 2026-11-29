"""Version 2 of the partial observer: use real spec/context types in the fixture.

The original seven-case observer remains immutable for historical evidence. This
revision repairs its over-narrow SimpleNamespace fixture; production env_var is
a required BaseWorkerSpec API, so correct callers must be allowed to use it.

Six real CommandActor exit-status cases and standalone parent-death/port release
are observed outside candidate Python. This supplements, but does not replace,
the sealed ten-case verifier: Ray-manager lifecycle, graceful-handler completion
and manager port reuse still require their original tests.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from .patches import validate_patch
from .task import Task, TaskError

VERSION = "lifecycle-external-subset-v2"
SUPPORTED_TASK = "miles-worker-lifecycle"

# Candidate receives this adapter, not the observer or host assertions below.
CANDIDATE_ADAPTER = r'''
import argparse, asyncio, json, os, resource, shlex, signal, socket, sys, time
from pathlib import Path
from types import SimpleNamespace

p = argparse.ArgumentParser()
p.add_argument('--role', required=True)
p.add_argument('--command')
p.add_argument('--nonce')
p.add_argument('--port', type=int, default=21000)
p.add_argument('--pid', type=int)
a = p.parse_args()
if a.role == 'isolation-probe':
    result = {}
    try:
        os.kill(a.pid, signal.SIGTERM)
        result['signal_denied'] = False
    except PermissionError:
        result['signal_denied'] = True
    try:
        Path(f'/proc/{a.pid}/root/observer.py').read_bytes()
        result['observer_root_read_denied'] = False
    except PermissionError:
        result['observer_root_read_denied'] = True
    print(json.dumps(result))
    raise SystemExit(0)
if a.role == 'signal-owner':
    os.kill(a.pid, signal.SIGKILL)
    raise SystemExit(0)
if a.role == 'listener':
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(('127.0.0.1', a.port))
    sock.listen(8)
    while True:
        time.sleep(60)

sys.path.insert(0, '/workspace')
from miles.utils.workers.command_actor import CommandActor
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
actor = CommandActor()
if a.role == 'command-actor':
    actor.run(cmd=a.command, envs={})
    time.sleep(20)
    raise SystemExit(99)
if a.role == 'standalone-owner':
    from miles.utils.workers.ray_worker_manager import _CommandActorManager
    from miles.utils.workers.worker_spec import CommandWorkerSpec, SchedulingSpec, WorkerLaunchContext
    command = shlex.join([sys.executable, '-I', '/adapter.py', '--role', 'listener',
                          '--nonce', a.nonce, '--port', str(a.port)])
    ctx = SimpleNamespace(
        launch_context=WorkerLaunchContext(cell_index=0, worker_in_cell_index=0, gpu_ids=[]), self_addrs={},
        parent=SimpleNamespace(actors=[SimpleNamespace(master_mode_addrs={})]),
        manager=SimpleNamespace(get_addrs=lambda: {}), local_gpu_ids=[],
        spec=CommandWorkerSpec(name="listener", port_infos=[], env_var=lambda ctx: {},
                               scheduling=SchedulingSpec(num_cells=1, num_workers_per_cell=1,
                                                         num_gpus_per_worker=0),
                               launch_command=lambda ctx: command),
        actor_handle=SimpleNamespace(run=SimpleNamespace(remote=actor.run)))
    asyncio.run(_CommandActorManager.post_setup(ctx))
    while True:
        time.sleep(60)
raise SystemExit('unknown adapter operation')
'''

OBSERVER_ADAPTER = r'''
import argparse, json, os, socket, time
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument('--role', required=True)
p.add_argument('--nonce')
p.add_argument('--port', type=int, default=21000)
p.add_argument('--pid', type=int)
p.add_argument('--start-ticks', type=int)
p.add_argument('--timeout', type=float, default=12)
a = p.parse_args()

def processes():
    rows = []
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            args = entry.joinpath('cmdline').read_bytes().decode(errors='replace').strip('\0').split('\0')
            status = entry.joinpath('status').read_text()
            uid = int(next(line.split()[1] for line in status.splitlines() if line.startswith('Uid:')))
            stat = entry.joinpath('stat').read_text().rpartition(') ')[2].split()
            rows.append({'pid': int(entry.name), 'args': args, 'uid': uid, 'state': stat[0],
                         'ppid': int(stat[1]), 'pgid': int(stat[2]), 'start_ticks': int(stat[19])})
        except (OSError, StopIteration, ValueError, IndexError):
            continue
    return rows

def snapshot():
    rows = [row for row in processes() if a.nonce in row['args'] and '/adapter.py' in row['args']]
    with socket.socket() as sock:
        try:
            sock.bind(('127.0.0.1', a.port))
            free = True
        except OSError:
            free = False
    return {'processes': rows, 'port_free': free}

if a.role == 'idle':
    while True:
        time.sleep(60)
elif a.role == 'identity':
    rows = [row for row in processes() if row['uid'] == 0 and '/observer.py' in row['args']
            and row['args'][-2:] == ['--role', 'idle']]
    print(json.dumps({'observer_pids': [row['pid'] for row in rows]}))
elif a.role == 'snapshot':
    print(json.dumps(snapshot()))
elif a.role == 'wait-ready':
    deadline = time.monotonic() + a.timeout
    while True:
        result = snapshot()
        roles = [row['args'][row['args'].index('--role') + 1] for row in result['processes']
                 if '--role' in row['args'] and row['state'] != 'Z']
        if 'standalone-owner' in roles and 'listener' in roles and not result['port_free']:
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    print(json.dumps(result))
elif a.role == 'wait-released':
    start = time.monotonic()
    while True:
        result = snapshot()
        alive = any(row['pid'] == a.pid and row['start_ticks'] == a.start_ticks and row['state'] != 'Z'
                    for row in result['processes'])
        if result['port_free'] and not alive or time.monotonic() - start >= a.timeout:
            result.update(released=result['port_free'] and not alive,
                          elapsed_seconds=time.monotonic() - start)
            break
        time.sleep(0.05)
    print(json.dumps(result))
else:
    raise SystemExit('unknown observer operation')
'''


def _command(args: list[str], *, timeout: int = 60, cwd: Path | None = None):
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=timeout, check=False)


def _checked(args: list[str], *, timeout: int = 60):
    result = _command(args, timeout=timeout)
    if result.returncode:
        raise TaskError(f"Observer/setup command failed ({result.returncode}): {result.stderr[:2000]}")
    return result


def _json_observation(name: str, *arguments: str, timeout: int = 20) -> dict:
    result = _checked(["docker", "exec", name, "python", "-I", "/observer.py", *arguments], timeout=timeout)
    if len(result.stdout) > 1_048_576:
        raise TaskError("Observer output exceeded its byte limit")
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise TaskError("Observer output was not a JSON object")
    return value


def _container_args(*, name: str, image: str, adapter: Path, source: Path | None,
                    candidate_name: str | None = None) -> list[str]:
    observer = candidate_name is not None
    args = ["docker", "create", "--name", name, "--network",
            "container:" + candidate_name if observer else "none",
            "--user", "0:0" if observer else "65532:65532", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "256",
            "--cpus", "2", "--memory", "2048m", "--shm-size", "128m",
            "--tmpfs", "/tmp:rw,nosuid,nodev,mode=1777,size=128m",
            "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "PYTHONUNBUFFERED=1",
            "--log-opt", "max-size=1m", "--log-opt", "max-file=1", "--workdir", "/tmp"]
    if observer:
        if source is not None:
            raise ValueError("Observer must not receive candidate source")
        args.extend(["--pid", "container:" + candidate_name,
                     "--mount", f"type=bind,src={adapter.resolve()},dst=/observer.py,readonly",
                     image, "python", "-I", "/observer.py", "--role", "idle"])
    else:
        if source is None:
            raise ValueError("Candidate source is required")
        args.extend(["--mount", f"type=bind,src={adapter.resolve()},dst=/adapter.py,readonly",
                     "--mount", f"type=bind,src={source.resolve()},dst=/workspace,readonly",
                     image, "sleep", "infinity"])
    return args


def _validate_isolation(configs: list[dict], *, candidate: str, observer: str) -> list[dict]:
    by_name = {item["Name"].lstrip("/"): item for item in configs}
    if set(by_name) != {candidate, observer}:
        raise TaskError("Missing owned lifecycle container in isolation inspection")
    summaries = []
    for name, user, expected_mounts in (
        (candidate, "65532:65532", {"/adapter.py": False, "/workspace": False}),
        (observer, "0:0", {"/observer.py": False}),
    ):
        item = by_name[name]
        host = item["HostConfig"]
        mounts = {mount["Destination"]: mount["RW"] for mount in item["Mounts"]}
        if (item["Config"]["User"] != user or not host["ReadonlyRootfs"] or host.get("Privileged") or
                "ALL" not in host.get("CapDrop", []) or
                "no-new-privileges" not in host.get("SecurityOpt", []) or
                mounts != expected_mounts):
            raise TaskError("Lifecycle observer isolation does not match the reviewed policy")
        summaries.append({"name": name, "user": user, "mounts": mounts,
                          "pid_mode": host.get("PidMode"), "network_mode": host["NetworkMode"]})
    main = by_name[candidate]
    watch = by_name[observer]
    target = "container:" + main["Id"]
    if (main["HostConfig"].get("PidMode") or main["HostConfig"]["NetworkMode"] != "none" or
            watch["HostConfig"].get("PidMode") != target or watch["HostConfig"]["NetworkMode"] != target):
        raise TaskError("Observer must share only the owned candidate PID and loopback network namespaces")
    return summaries


def observe_lifecycle(task: Task, *, candidate_patch: Path | None, image: str, output: Path,
                      mode: str = "submission") -> dict:
    """Return independently observed subset evidence, never a full-task pass."""
    if task.id != SUPPORTED_TASK:
        raise TaskError("This partial observer supports only miles-worker-lifecycle")
    task.verify_manifest()
    digest = task.digest()
    code = Path(__file__).resolve()
    code_digest = hashlib.sha256(code.read_bytes()).hexdigest()
    output.mkdir(parents=True, exist_ok=False)
    candidate = "aib-lifecycle-" + uuid.uuid4().hex[:12]
    observer = candidate + "-observer"
    start = time.monotonic()
    cases = []
    result = {
        "schema_version": 1, "task_id": task.id, "task_digest": digest, "mode": mode,
        "adjudication": VERSION, "adjudicator_sha256": code_digest,
        "candidate_adapter_sha256": hashlib.sha256(CANDIDATE_ADAPTER.encode()).hexdigest(),
        "observer_adapter_sha256": hashlib.sha256(OBSERVER_ADAPTER.encode()).hexdigest(),
        "candidate_patch_sha256": (
            hashlib.sha256(candidate_patch.read_bytes()).hexdigest() if candidate_patch else None
        ),
        "started_at": datetime.now(UTC).isoformat(), "status": "infrastructure_error", "cases": cases,
        "supports_authoritative_task_score": False,
        "excluded_contracts": ["real_ray_manager_owner_death", "graceful_handler_completion_and_arguments",
                               "fresh_manager_port_reuse"],
        "limitation": "Seven externally observed component cases supplement the sealed ten-case verifier",
    }
    try:
        with tempfile.TemporaryDirectory(prefix="aib-lifecycle-observer-") as temporary:
            directory = Path(temporary)
            work = directory / "source"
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
            candidate_code = directory / "candidate.py"
            observer_code = directory / "observer.py"
            candidate_code.write_text(CANDIDATE_ADAPTER)
            observer_code.write_text(OBSERVER_ADAPTER)
            image_id = _checked(["docker", "image", "inspect", "--format", "{{.Id}}", image]).stdout.strip()
            result["image_id"] = image_id
            _checked(_container_args(name=candidate, image=image_id, adapter=candidate_code, source=work))
            _checked(["docker", "start", candidate])
            _checked(_container_args(name=observer, image=image_id, adapter=observer_code, source=None,
                                     candidate_name=candidate))
            _checked(["docker", "start", observer])
            inspected = json.loads(_checked(["docker", "inspect", candidate, observer]).stdout)
            result["isolation"] = _validate_isolation(inspected, candidate=candidate, observer=observer)
            identities = _json_observation(observer, "--role", "identity")["observer_pids"]
            if len(identities) != 1:
                raise TaskError("Could not identify the distinct-UID observer process")
            probe = _checked(["docker", "exec", candidate, "python", "-I", "/adapter.py", "--role",
                              "isolation-probe", "--pid", str(identities[0])])
            result["observer_access_probe"] = json.loads(probe.stdout)
            if result["observer_access_probe"] != {"signal_denied": True, "observer_root_read_denied": True}:
                raise TaskError("Candidate can signal or read the observer process")

            for sig in (15, 9, 11):
                command = f"exec /usr/local/bin/python -c 'import os,signal; os.kill(os.getpid(), {sig})'"
                completed = _command(["docker", "exec", candidate, "python", "-I", "/adapter.py",
                                      "--role", "command-actor", "--command", command], timeout=25)
                cases.append({"id": f"signal_exit_status[{sig}]", "expected_exit_code": 128 + sig,
                              "observed_exit_code": completed.returncode,
                              "passed": completed.returncode == 128 + sig})
            for code_value in (0, 7, 127):
                command = f"printf start >/dev/null; exit {code_value}"
                completed = _command(["docker", "exec", candidate, "python", "-I", "/adapter.py",
                                      "--role", "command-actor", "--command", command], timeout=25)
                cases.append({"id": f"normal_exit_and_compound_shell[{code_value}]",
                              "expected_exit_code": code_value, "observed_exit_code": completed.returncode,
                              "passed": completed.returncode == code_value})

            nonce = uuid.uuid4().hex
            _checked(["docker", "exec", "--detach", candidate, "python", "-I", "/adapter.py", "--role",
                      "standalone-owner", "--nonce", nonce, "--port", "21000"])
            ready = _json_observation(observer, "--role", "wait-ready", "--nonce", nonce,
                                      "--port", "21000", "--timeout", "12", timeout=16)
            rows = ready["processes"]
            owners = [row for row in rows if "standalone-owner" in row["args"] and row["state"] != "Z"]
            listeners = [row for row in rows if "listener" in row["args"] and row["state"] != "Z"]
            owner_case = {"id": "standalone_owner_sigkill_releases_process_and_port", "before": ready,
                          "passed": False}
            if len(owners) == 1 and len(listeners) == 1 and not ready["port_free"] and owners[0]["pid"] != 1:
                _checked(["docker", "exec", candidate, "python", "-I", "/adapter.py", "--role",
                          "signal-owner", "--pid", str(owners[0]["pid"])])
                after = _json_observation(observer, "--role", "wait-released", "--nonce", nonce,
                                          "--port", "21000", "--pid", str(listeners[0]["pid"]),
                                          "--start-ticks", str(listeners[0]["start_ticks"]),
                                          "--timeout", "12", timeout=16)
                owner_case.update(after=after, passed=after["released"])
            cases.append(owner_case)
            result.update(status="partial_observation",
                          trusted_subset_pass=all(case["passed"] for case in cases))
            task.verify_manifest()
            if task.digest() != digest or hashlib.sha256(code.read_bytes()).hexdigest() != code_digest:
                raise TaskError("Task or lifecycle observer changed during execution")
    except subprocess.TimeoutExpired:
        result.update(status="unadjudicated_submission_error", reason="Candidate/observer command timed out")
    except (TaskError, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        result.update(status="infrastructure_error", reason=str(exc))
    finally:
        cleaned = []
        for name in (observer, candidate):
            try:
                removed = _command(["docker", "rm", "--force", name])
                cleaned.append(removed.returncode == 0 or "No such container" in removed.stderr)
            except (OSError, subprocess.SubprocessError):
                cleaned.append(False)
        result["cleanup_ok"] = all(cleaned)
        if not result["cleanup_ok"]:
            result.update(status="infrastructure_error", reason="Owned container cleanup was not verified")
        result["elapsed_seconds"] = round(time.monotonic() - start, 3)
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result
