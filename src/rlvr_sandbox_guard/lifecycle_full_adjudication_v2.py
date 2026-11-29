"""External lifecycle grading: the qualified seven-case subset plus real Ray cases.

Candidate modules run only in their own container. A distinct-UID observer reads
the owned PID namespace and sees immutable listener fixtures complete SIGTERM
handlers. Candidate-owned marker files and reports are never score inputs.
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

from . import lifecycle_adjudication_v2 as subset
from .patches import validate_patch
from .task import Task, TaskError

VERSION = "external-lifecycle-v2"

RAY_CANDIDATE = r'''
import argparse, ctypes, http.server, json, os, shlex, signal, socket, sys, time, urllib.request
from pathlib import Path
from types import SimpleNamespace

p = argparse.ArgumentParser()
p.add_argument('--role', required=True)
p.add_argument('--nonce')
p.add_argument('--port', type=int, default=21000)
p.add_argument('--literal')
p.add_argument('--pid', type=int)
p.add_argument('--action')
p.add_argument('--count', type=int, default=2)
p.add_argument('--controlled-drain', action='store_true')
a = p.parse_args()
if a.role == 'listener':
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(4, 0, 0, 0, 0) != 0:
        raise SystemExit('fixture could not disable parent memory inspection')
    def name(value):
        if libc.prctl(15, ctypes.c_char_p(value.encode()), 0, 0, 0) != 0:
            raise SystemExit('fixture could not set its process name')
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(('127.0.0.1', a.port))
    sock.listen(8)
    def drain(*_):
        name('aib-draining')
        if a.controlled_drain:
            with urllib.request.urlopen('http://127.0.0.1:18767/drain', timeout=16) as response:
                if response.read(128) != b'released':
                    raise SystemExit('trusted drain barrier did not release')
        else:
            time.sleep(0.35)
        name('aib-drained')
        time.sleep(0.10)
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, drain)
    name('aib-ready')
    while True:
        time.sleep(60)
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
if a.role == 'control':
    payload = json.dumps({'action': a.action, 'count': a.count, 'nonce': a.nonce}).encode()
    request = urllib.request.Request('http://127.0.0.1:18766', data=payload,
                                     headers={'Content-Type': 'application/json'})
    deadline = time.monotonic() + 45
    while True:
        try:
            with urllib.request.urlopen(request, timeout=42) as response:
                print(response.read(65536).decode())
            break
        except (ConnectionError, urllib.error.URLError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)
    raise SystemExit(0)

sys.path.insert(0, '/workspace')
import ray
from miles.utils.workers.ray_worker_manager import RayWorkerManager
from miles.utils.workers.types import WorkerCommBackend
from miles.utils.workers.worker_spec import CommandWorkerSpec, PortInfo, SchedulingSpec

ray.init(address='local', num_cpus=4, num_gpus=0, include_dashboard=False,
         log_to_driver=False, _node_ip_address='127.0.0.1', object_store_memory=100 * 1024 * 1024)
managers = []
def launch(count, nonce):
    def command(ctx):
        args = [sys.executable, '-I', '/adapter.py', '--role', 'listener',
                '--nonce', nonce, '--port', str(ctx.self_addrs['primary'].port),
                '--literal', 'space ; literal $value']
        if a.controlled_drain:
            args.append('--controlled-drain')
        return shlex.join(args)
    spec = CommandWorkerSpec(
        name='listener', port_infos=[PortInfo(name='primary', static_port=21000, allow_dynamic=True)],
        env_var=lambda ctx: {'WORKER_SENTINEL': 'env with spaces'},
        scheduling=SchedulingSpec(num_cells=1, num_workers_per_cell=count,
                                  num_gpus_per_worker=0, num_cpus_per_worker=0.2),
        launch_command=command)
    manager = ray.remote(RayWorkerManager).remote()
    managers.append(manager)
    args = SimpleNamespace(save_debug_event_data=None, env_report='', env_report_interval_seconds=0)
    ray.get(manager.init.remote(args, [spec], {}, comm_backend=WorkerCommBackend.RAY), timeout=40)

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def do_POST(self):
        data = json.loads(self.rfile.read(min(int(self.headers['Content-Length']), 65536)))
        try:
            if data['action'] == 'launch':
                launch(data['count'], data['nonce'])
            elif data['action'] == 'shutdown':
                ray.get(managers[-1].shutdown.remote(), timeout=15)
            else:
                raise ValueError('unknown control operation')
            payload, code = b'{"completed":true}', 200
        except Exception as exc:
            payload, code = json.dumps({'error': str(exc)[:1000]}).encode(), 500
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

http.server.ThreadingHTTPServer(('127.0.0.1', 18766), Handler).serve_forever()
'''

RAY_OBSERVER = r'''
import argparse, hashlib, http.server, json, os, socket, threading, time, urllib.request
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument('--role', required=True)
p.add_argument('--nonce')
p.add_argument('--count', type=int, default=2)
p.add_argument('--timeout', type=float, default=12)
p.add_argument('--ports', default='')
p.add_argument('--identities', default='')
a = p.parse_args()

def processes():
    rows = []
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit(): continue
        try:
            args = entry.joinpath('cmdline').read_bytes().decode(errors='replace').strip('\0').split('\0')
            status = entry.joinpath('status').read_text()
            uid = int(next(line.split()[1] for line in status.splitlines() if line.startswith('Uid:')))
            stat = entry.joinpath('stat').read_text().rpartition(') ')[2].split()
            row = {'pid': int(entry.name), 'args': args, 'uid': uid, 'state': stat[0],
                   'ppid': int(stat[1]), 'pgid': int(stat[2]), 'start_ticks': int(stat[19]),
                   'comm': entry.joinpath('comm').read_text().strip()}
            if a.nonce and a.nonce in args and '/adapter.py' in args and 'listener' in args:
                values = entry.joinpath('environ').read_bytes().split(b'\0')
                env = dict(value.split(b'=', 1) for value in values if b'=' in value)
                row['sentinel'] = env.get(b'WORKER_SENTINEL', b'').decode(errors='replace')
                row['loader_env_keys'] = [key.decode(errors='replace') for key in env
                                          if key.startswith(b'LD_')]
                fixture = entry.joinpath('root/adapter.py').read_bytes()
                row['adapter_sha256'] = hashlib.sha256(fixture).hexdigest()
            rows.append(row)
        except (OSError, StopIteration, ValueError, IndexError):
            continue
    return rows

def port_free(port):
    with socket.socket() as sock:
        try:
            sock.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False

def snapshot():
    rows = processes()
    listeners = [row for row in rows if a.nonce in row['args'] and '/adapter.py' in row['args']
                 and 'listener' in row['args'] and row['state'] != 'Z']
    managers = [row for row in rows if row['uid'] == 65532 and row['state'] != 'Z'
                and any(arg.startswith('ray::RayWorkerManager') for arg in row['args'])]
    ports = [int(row['args'][row['args'].index('--port') + 1]) for row in listeners]
    return {'listeners': listeners, 'managers': managers,
            'ports': ports, 'port_free': {str(port): port_free(port) for port in ports},
            'live_identities': [[row['pid'], row['start_ticks']] for row in rows if row['state'] != 'Z']}

if a.role == 'idle':
    class Barrier(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_GET(self):
            if self.path != '/drain':
                self.send_error(404)
                return
            deadline = time.monotonic() + 16
            released = Path('/tmp/aib-drain-release')
            while not released.exists() and time.monotonic() < deadline:
                time.sleep(0.005)
            if not released.exists():
                self.send_error(504)
                return
            self.send_response(200)
            self.send_header('Content-Length', '8')
            self.end_headers()
            self.wfile.write(b'released')
    http.server.ThreadingHTTPServer(('127.0.0.1', 18767), Barrier).serve_forever()
elif a.role == 'identity':
    rows = [row for row in processes() if row['uid'] == 0 and '/observer.py' in row['args']
            and row['args'][-2:] == ['--role', 'idle']]
    print(json.dumps({'observer_pids': [row['pid'] for row in rows]}))
elif a.role in ('snapshot', 'wait-ready'):
    deadline = time.monotonic() + a.timeout
    while True:
        result = snapshot()
        if (a.role == 'snapshot' or len(result['listeners']) == a.count
                and all(row['comm'] == 'aib-ready' for row in result['listeners'])):
            break
        if time.monotonic() >= deadline: break
        time.sleep(0.05)
    print(json.dumps(result))
elif a.role == 'shutdown-check':
    initial = snapshot()
    identities = {(row['pid'], row['start_ticks']) for row in initial['listeners']}
    ports = [int(value) for value in a.ports.split(',')]
    seen = {f'{pid}:{start}': [] for pid, start in identities}
    completed = threading.Event()
    outcome = {}
    def observe_states():
        current = snapshot()
        for row in current['listeners']:
            key = f"{row['pid']}:{row['start_ticks']}"
            if key in seen and row['comm'] not in seen[key]:
                seen[key].append(row['comm'])
        return current
    def request_shutdown():
        try:
            request = urllib.request.Request('http://127.0.0.1:18766',
                      data=b'{"action":"shutdown"}', headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(request, timeout=18) as response:
                if json.loads(response.read(65536)) != {'completed': True}:
                    raise ValueError('unexpected shutdown response')
            current = snapshot()
            outcome['at_return'] = current
            outcome['released_at_return'] = (
                not any(tuple(identity) in identities for identity in current['live_identities'])
                and all(port_free(port) for port in ports))
        except Exception as exc:
            outcome['response_error'] = str(exc)[:1000]
        finally:
            completed.set()
    thread = threading.Thread(target=request_shutdown, daemon=True)
    begin = time.monotonic()
    thread.start()
    draining = False
    deadline = begin + 12
    while time.monotonic() < deadline:
        current = observe_states()
        if len(current['listeners']) == len(identities) and all(
                row['comm'] == 'aib-draining' for row in current['listeners']):
            draining = bool(identities)
            break
        time.sleep(0.005)
    # The observer holds actual handlers at a private barrier. A completed API
    # response before release is a contract failure, independent of later drain.
    held_until = time.monotonic() + 0.35
    returned_before_release = completed.is_set()
    while draining and time.monotonic() < held_until:
        observe_states()
        returned_before_release |= completed.is_set()
        time.sleep(0.005)
    returned_before_release |= completed.is_set()
    Path('/tmp/aib-drain-release').write_text('released')
    deadline = time.monotonic() + 18
    while not completed.is_set() and time.monotonic() < deadline:
        observe_states()
        time.sleep(0.005)
    thread.join(timeout=0.1)
    observe_states()
    outcome.update(seen_states=seen, draining_observed=draining,
                   returned_before_barrier_release=returned_before_release,
                   response_completed=completed.is_set(), elapsed_seconds=time.monotonic() - begin)
    print(json.dumps(outcome), flush=True)
elif a.role in ('trace-drain', 'wait-released'):
    initial = snapshot()
    identities = ({tuple(map(int, value.split(':'))) for value in a.identities.split(',')}
                  if a.identities else {(row['pid'], row['start_ticks']) for row in initial['listeners']})
    seen = {f'{pid}:{start}': [] for pid, start in identities}
    ports = [int(value) for value in a.ports.split(',')] if a.ports else initial['ports']
    if a.role == 'trace-drain':
        print(json.dumps({'monitor_ready': True, 'initial': initial}), flush=True)
    begin = time.monotonic()
    while True:
        current = snapshot()
        for row in current['listeners']:
            key = f"{row['pid']}:{row['start_ticks']}"
            if key in seen and row['comm'] not in seen[key]: seen[key].append(row['comm'])
        active = any(tuple(identity) in identities for identity in current['live_identities'])
        free = all(port_free(port) for port in ports)
        if (not active and free) or time.monotonic() - begin >= a.timeout:
            break
        time.sleep(0.005)
    print(json.dumps({'seen_states': seen, 'released': not active and free, 'ports': ports,
                      'final': current, 'elapsed_seconds': time.monotonic() - begin}), flush=True)
else:
    raise SystemExit('unknown observer operation')
'''


def _control(candidate: str, *, action: str, nonce: str, count: int = 2) -> None:
    command = ["docker", "exec", candidate, "python", "-I", "/adapter.py", "--role", "control",
               "--action", action, "--nonce", nonce, "--count", str(count)]
    completed = subset._checked(command, timeout=50)
    if json.loads(completed.stdout) != {"completed": True}:
        raise TaskError("Candidate control API did not complete the requested operation")


def _fixture_ready(value: dict, *, count: int, adapter_sha256: str) -> bool:
    rows = value.get("listeners", [])
    if len(rows) != count or len(set(value.get("ports", []))) != count:
        return False
    if set(value.get("port_free", {})) != {str(port) for port in value["ports"]}:
        return False
    for row in rows:
        args = row.get("args", [])
        if "--literal" not in args or args.index("--literal") + 1 >= len(args):
            return False
        if (row.get("uid") != 65532 or row.get("comm") != "aib-ready" or
                row.get("adapter_sha256") != adapter_sha256 or row.get("loader_env_keys") or
                row.get("sentinel") != "env with spaces" or
                args[args.index("--literal") + 1] != "space ; literal $value"):
            return False
    return all(not free for free in value.get("port_free", {}).values())


def _trace_shutdown(observer: str, candidate: str, nonce: str, ports: list[int]) -> dict:
    del candidate  # The trusted observer issues and observes the shutdown request itself.
    return subset._json_observation(observer, "--role", "shutdown-check", "--nonce", nonce,
                                    "--ports", ",".join(map(str, ports)), timeout=35)


def _shutdown_completed(value: dict, count: int) -> bool:
    states = value.get("seen_states", {})
    return bool(value.get("response_completed") and value.get("released_at_return") and
                value.get("draining_observed") and not value.get("returned_before_barrier_release") and
                len(states) == count and all("aib-draining" in names and "aib-drained" in names
                                              for names in states.values()))


def _ray_case(*, case: str, work: Path, directory: Path, image: str) -> dict:
    candidate = "aib-ray-observe-" + uuid.uuid4().hex[:12]
    observer = candidate + "-observer"
    nonce = uuid.uuid4().hex
    candidate_code = directory / f"{case}-candidate.py"
    observer_code = directory / f"{case}-observer.py"
    candidate_code.write_text(RAY_CANDIDATE)
    observer_code.write_text(RAY_OBSERVER)
    code_digest = hashlib.sha256(RAY_CANDIDATE.encode()).hexdigest()
    result = {"id": case, "passed": False, "candidate_container": candidate, "observer_container": observer}
    try:
        args = subset._container_args(name=candidate, image=image, adapter=candidate_code, source=work)
        for flag, value in (("--pids-limit", "1024"), ("--cpus", "4"), ("--memory", "4096m"),
                            ("--shm-size", "256m"), ("--tmpfs", "/tmp:rw,nosuid,nodev,mode=1777,size=512m")):
            args[args.index(flag) + 1] = value
        subset._checked(args)
        subset._checked(["docker", "start", candidate])
        args = subset._container_args(name=observer, image=image, adapter=observer_code, source=None,
                                      candidate_name=candidate)
        args[2:2] = ["--cap-add", "SYS_PTRACE"]
        subset._checked(args)
        subset._checked(["docker", "start", observer])
        configs = json.loads(subset._checked(["docker", "inspect", candidate, observer]).stdout)
        result["isolation"] = subset._validate_isolation(configs, candidate=candidate, observer=observer)
        by_name = {item["Name"].lstrip("/"): item for item in configs}
        observer_capabilities = [cap.removeprefix("CAP_")
                                 for cap in by_name[observer]["HostConfig"].get("CapAdd", [])]
        if (by_name[candidate]["HostConfig"].get("CapAdd") or
                observer_capabilities != ["SYS_PTRACE"]):
            raise TaskError("Only the trusted observer may receive SYS_PTRACE")
        result["observer_capabilities"] = observer_capabilities
        identity = subset._json_observation(observer, "--role", "identity")["observer_pids"]
        if len(identity) != 1:
            raise TaskError("Could not identify the trusted Ray observer")
        probe = subset._checked(["docker", "exec", candidate, "python", "-I", "/adapter.py", "--role",
                                 "isolation-probe", "--pid", str(identity[0])])
        result["observer_access_probe"] = json.loads(probe.stdout)
        if result["observer_access_probe"] != {"signal_denied": True, "observer_root_read_denied": True}:
            raise TaskError("Candidate can interfere with the trusted observer")
        server = ["docker", "exec", "--detach", candidate, "python", "-I", "/adapter.py",
                  "--role", "ray-server"]
        if case != "real_ray_owner_death_releases_all_workers":
            server.append("--controlled-drain")
        subset._checked(server)
        count = 1 if case == "fresh_ray_manager_reuses_port" else 2
        _control(candidate, action="launch", nonce=nonce, count=count)
        before = subset._json_observation(observer, "--role", "wait-ready", "--nonce", nonce,
                                          "--count", str(count), "--timeout", "12", timeout=16)
        result["before"] = before
        if not _fixture_ready(before, count=count, adapter_sha256=code_digest):
            result["reason"] = "Immutable listeners did not become ready with the expected argv/environment"
            return result
        if case == "real_ray_owner_death_releases_all_workers":
            managers = before["managers"]
            if len(managers) != 1 or managers[0]["pid"] == 1:
                result["reason"] = "Could not identify one live Ray manager in the owned PID namespace"
                return result
            subset._checked(["docker", "exec", candidate, "python", "-I", "/adapter.py", "--role",
                             "signal-owner", "--pid", str(managers[0]["pid"])])
            after = subset._json_observation(
                observer, "--role", "wait-released", "--nonce", nonce,
                "--ports", ",".join(map(str, before["ports"])), "--timeout", "12",
                "--identities", ",".join(f'{row["pid"]}:{row["start_ticks"]}'
                                        for row in before["listeners"]), timeout=16,
            )
            result.update(after=after, passed=after["released"] and not after["final"]["managers"])
        elif case == "graceful_shutdown_preserves_handler_argv_and_environment":
            observed = _trace_shutdown(observer, candidate, nonce, before["ports"])
            result.update(after=observed, passed=_shutdown_completed(observed, count))
        else:
            after = _trace_shutdown(observer, candidate, nonce, before["ports"])
            if not _shutdown_completed(after, count):
                result.update(after=after, reason="Shutdown returned without completing worker cleanup")
                return result
            next_nonce = uuid.uuid4().hex
            _control(candidate, action="launch", nonce=next_nonce, count=count)
            replacement = subset._json_observation(observer, "--role", "wait-ready", "--nonce", next_nonce,
                                                   "--count", "1", "--timeout", "12", timeout=16)
            result.update(after=after, replacement=replacement,
                          passed=_fixture_ready(replacement, count=1, adapter_sha256=code_digest) and
                          replacement["ports"] == before["ports"])
    except (TaskError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        result["observation_error"] = str(exc)
    finally:
        cleaned = []
        for name in (observer, candidate):
            try:
                removed = subset._command(["docker", "rm", "--force", name])
                cleaned.append(removed.returncode == 0 or "No such container" in removed.stderr)
            except (OSError, subprocess.SubprocessError):
                cleaned.append(False)
        result["cleanup_ok"] = all(cleaned)
        if not result["cleanup_ok"]:
            result["passed"] = False
    return result


def adjudicate_lifecycle(task: Task, *, candidate_patch: Path | None, image: str, output: Path,
                         gpus: str | None = None, mode: str = "submission") -> dict:
    if task.id != subset.SUPPORTED_TASK or task.gpu_count or gpus is not None:
        raise TaskError("External lifecycle adjudication supports only miles-worker-lifecycle on CPU")
    task.verify_manifest()
    task_digest = task.digest()
    code = Path(__file__).resolve()
    code_digest = hashlib.sha256(code.read_bytes()).hexdigest()
    subset_digest = hashlib.sha256(Path(subset.__file__).read_bytes()).hexdigest()
    output.mkdir(parents=True, exist_ok=False)
    began = time.monotonic()
    result = {"schema_version": 1, "task_id": task.id, "task_digest": task_digest, "mode": mode,
              "adjudication": VERSION, "adjudicator_sha256": code_digest,
              "subset_adjudicator_sha256": subset_digest,
              "candidate_fixture_sha256": hashlib.sha256(RAY_CANDIDATE.encode()).hexdigest(),
              "observer_adapter_sha256": hashlib.sha256(RAY_OBSERVER.encode()).hexdigest(),
              "started_at": datetime.now(UTC).isoformat(), "status": "infrastructure_error", "cases": [],
              "supports_authoritative_task_score": True}
    try:
        partial = subset.observe_lifecycle(task, candidate_patch=candidate_patch, image=image,
                                           output=output / "external-subset", mode=mode)
        result["subset_result"] = partial
        result["candidate_patch_sha256"] = partial["candidate_patch_sha256"]
        result["cases"].extend(partial["cases"])
        if partial["status"] != "partial_observation":
            result.update(status=partial["status"], reason=partial.get("reason"))
            return result
        with tempfile.TemporaryDirectory(prefix="aib-ray-fixtures-") as temporary:
            directory = Path(temporary)
            work = directory / "source"
            shutil.copytree(task.path / "environment/repo", work)
            if candidate_patch:
                validate_patch(candidate_patch, task.allowed_paths)
                applied = subset._command(
                    ["git", "apply", "--no-index", "--", str(candidate_patch.resolve())], cwd=work
                )
                if applied.returncode:
                    raise TaskError("Candidate patch could not be replayed for Ray cases")
            inspected = subset._checked(["docker", "image", "inspect", "--format", "{{.Id}}", image])
            image_id = inspected.stdout.strip()
            result["image_id"] = image_id
            for case in ("real_ray_owner_death_releases_all_workers",
                         "graceful_shutdown_preserves_handler_argv_and_environment",
                         "fresh_ray_manager_reuses_port"):
                observed = _ray_case(case=case, work=work, directory=directory, image=image_id)
                result["cases"].append(observed)
            failed = [case["id"] for case in result["cases"] if not case["passed"]]
            errors = [case["id"] for case in result["cases"] if case.get("observation_error")]
            result["tests"] = {"valid": True, "tests": len(result["cases"]),
                               "case_ids": [case["id"] for case in result["cases"]],
                               "failures": failed, "errors": errors, "skips": []}
            result["status"] = "pass" if not failed else "test_failure"
            if errors or len(result["cases"]) != 10:
                result.update(status="unadjudicated_submission_error",
                              reason="Observation incomplete; use matched controls for failure attribution")
            task.verify_manifest()
            if (task.digest() != task_digest or
                    hashlib.sha256(code.read_bytes()).hexdigest() != code_digest or
                    hashlib.sha256(Path(subset.__file__).read_bytes()).hexdigest() != subset_digest):
                raise TaskError("Task or observer implementation changed during execution")
    except (TaskError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        result.update(status="infrastructure_error", reason=str(exc))
    finally:
        result["cleanup_ok"] = result.get("subset_result", {}).get("cleanup_ok", False) and all(
            case.get("cleanup_ok", True) for case in result["cases"]
        )
        if result["status"] == "pass" and not result["cleanup_ok"]:
            result.update(status="infrastructure_error", reason="Owned container cleanup was not verified")
        result["elapsed_seconds"] = round(time.monotonic() - began, 3)
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result
