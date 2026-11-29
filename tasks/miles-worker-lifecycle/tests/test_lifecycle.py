"""Black-box lifecycle contracts against unmodified upstream modules and a real Ray cluster."""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
import ray

from miles.utils.workers.ray_worker_manager import RayWorkerManager
from miles.utils.workers.types import WorkerCommBackend
from miles.utils.workers.worker_spec import CommandWorkerSpec, PortInfo, SchedulingSpec

# A real TCP listener. Readiness is published atomically only after bind/listen and
# signal registration. No sleep-based guess about whether the server has started.
SERVER = r'''
import json, os, signal, socket, sys, time
from pathlib import Path
record, drained, port = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(('127.0.0.1', port))
s.listen(8)
def drain(*_):
    time.sleep(0.35)
    drained.write_text('drained')
    sys.exit(0)
signal.signal(signal.SIGTERM, drain)
data = {'pid': os.getpid(), 'pgid': os.getpgid(0), 'port': s.getsockname()[1], 'arg': sys.argv[4], 'env': os.getenv('WORKER_SENTINEL')}
tmp = record.with_suffix('.tmp')
tmp.write_text(json.dumps(data))
tmp.replace(record)
while True: time.sleep(60)
'''


def wait_for(predicate, *, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return None


def can_bind(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', port))
        except OSError:
            return False
        return True


def is_running(pid):
    try:
        # Zombies cannot hold ports and should not count as running.
        return Path(f'/proc/{pid}/stat').read_text().split(') ')[1][0] != 'Z'
    except FileNotFoundError:
        return False


def kill_group(pgid):
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


@pytest.fixture(scope='session', autouse=True)
def linux_preflight():
    if sys.platform != 'linux':
        raise RuntimeError('Infrastructure unsupported: task requires Linux PR_SET_PDEATHSIG; use Docker.')
    libc = ctypes.CDLL(None, use_errno=True)
    pdeath = ctypes.c_int()
    if libc.prctl(2, ctypes.byref(pdeath), 0, 0, 0) != 0:
        raise RuntimeError('Infrastructure unsupported: Linux PR_GET_PDEATHSIG is unavailable.')
    if not Path('/bin/dash').exists():
        raise RuntimeError('Infrastructure mismatch: task pins Debian dash as /bin/sh.')


@pytest.fixture(scope='session')
def cluster():
    ray.init(address='local', num_cpus=4, num_gpus=0, include_dashboard=False,
             log_to_driver=False, _node_ip_address='127.0.0.1',
             object_store_memory=100 * 1024 * 1024)
    yield
    ray.shutdown()


@pytest.fixture
def launch_manager(cluster, tmp_path):
    managers = []
    dirs = []

    def launch(count=2):
        directory = tmp_path / f'workers {len(managers)}'
        directory.mkdir()
        dirs.append(directory)
        directory_string = str(directory)
        server = SERVER
        executable = sys.executable
        def command(ctx):
            root = Path(directory_string)
            return shlex.join([executable, '-c', server,
                               str(root / f'{ctx.worker_in_cell_index}.json'),
                               str(root / f'{ctx.worker_in_cell_index}.drained'),
                               str(ctx.self_addrs['primary'].port), 'space ; literal $value'])
        spec = CommandWorkerSpec(name='listener', port_infos=[PortInfo(name='primary', static_port=21000, allow_dynamic=True)],
                                 env_var=lambda ctx: {'WORKER_SENTINEL': 'env with spaces'},
                                 scheduling=SchedulingSpec(num_cells=1, num_workers_per_cell=count,
                                                           num_gpus_per_worker=0, num_cpus_per_worker=0.2),
                                 launch_command=command)
        # Production manager class and init path; unique unnamed actor avoids cross-test owner collisions.
        manager = ray.remote(RayWorkerManager).remote()
        managers.append(manager)
        ray.get(manager.init.remote(SimpleNamespace(save_debug_event_data=None, env_report='', env_report_interval_seconds=0),
                                    [spec], {}, comm_backend=WorkerCommBackend.RAY), timeout=40)
        assert wait_for(lambda: len(list(directory.glob('*.json'))) == count, timeout=20), 'workers did not publish readiness'
        records = [json.loads((directory / f'{i}.json').read_text()) for i in range(count)]
        return manager, directory, records

    yield launch
    for manager in managers:
        try:
            ray.kill(manager, no_restart=True)
        except ray.exceptions.RayError:
            pass
    for directory in dirs:
        for record in directory.glob('*.json'):
            kill_group(json.loads(record.read_text())['pgid'])


def test_owner_death_releases_all_worker_ports(launch_manager):
    manager, _, records = launch_manager()
    assert all(not can_bind(r['port']) for r in records)
    ray.kill(manager, no_restart=True)
    assert wait_for(lambda: all(can_bind(r['port']) and not is_running(r['pid']) for r in records)), 'owner died but worker commands still hold ports'


def test_graceful_shutdown_finishes_handlers_and_preserves_arguments(launch_manager):
    manager, directory, records = launch_manager()
    assert all(r['arg'] == 'space ; literal $value' and r['env'] == 'env with spaces' for r in records)
    ray.get(manager.shutdown.remote(), timeout=15)
    assert all((directory / f'{i}.drained').exists() for i in range(len(records))), 'shutdown cut short the command SIGTERM handler'
    assert all(can_bind(r['port']) for r in records)


def test_shutdown_allows_a_fresh_manager_to_reuse_ports(launch_manager):
    manager, _, records = launch_manager(count=1)
    ray.get(manager.shutdown.remote(), timeout=15)
    _, _, replacement = launch_manager(count=1)
    assert replacement[0]['port'] == records[0]['port']
    assert not can_bind(replacement[0]['port'])


def test_external_actor_sigkill_releases_command_port(tmp_path):
    """Exercise parent-death binding without relying on Ray's cleanup implementation."""
    record = tmp_path / 'listener.json'
    command = shlex.join([sys.executable, '-c', SERVER, str(record), str(tmp_path / 'drained'), '0', 'literal'])
    # Execute the actual manager post_setup method and CommandActor in a standalone
    # process; the adapter implements only the Ray call transport at this boundary.
    source = f'''
import asyncio, time
from types import SimpleNamespace
from miles.utils.workers.command_actor import CommandActor
from miles.utils.workers.ray_worker_manager import _CommandActorManager
actor = CommandActor()
ctx = SimpleNamespace(launch_context=dict(cell_index=0, worker_in_cell_index=0, gpu_ids=[]), self_addrs={{}},
 parent=SimpleNamespace(actors=[SimpleNamespace(master_mode_addrs={{}})]),
 manager=SimpleNamespace(get_addrs=lambda: {{}}), local_gpu_ids=[],
 spec=SimpleNamespace(launch_command=lambda ctx: {command!r}),
 actor_handle=SimpleNamespace(run=SimpleNamespace(remote=actor.run)))
asyncio.run(_CommandActorManager.post_setup(ctx))
while True: time.sleep(60)
'''
    parent = subprocess.Popen([sys.executable, '-c', source])
    data = None
    try:
        assert wait_for(record.exists), 'command never became ready'
        data = json.loads(record.read_text())
        assert not can_bind(data['port'])
        parent.kill()
        parent.wait(timeout=10)
        assert wait_for(lambda: can_bind(data['port']) and not is_running(data['pid'])), 'command survived actor SIGKILL'
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=10)
        if data:
            kill_group(data['pgid'])


@pytest.mark.parametrize('signal_number', [signal.SIGTERM, signal.SIGKILL, signal.SIGSEGV])
def test_signal_exit_status_is_preserved(signal_number):
    cmd = shlex.join([sys.executable, '-c', f'import os, signal; os.kill(os.getpid(), {int(signal_number)})'])
    source = f'''
import time, resource
from miles.utils.workers.command_actor import CommandActor
resource.setrlimit(resource.RLIMIT_CORE, (0,0))
actor = CommandActor()
actor.run(cmd={'exec ' + cmd!r}, envs={{}})
time.sleep(20)
'''
    result = subprocess.run([sys.executable, '-c', source], timeout=25)
    assert result.returncode == 128 + signal_number


@pytest.mark.parametrize('exit_code', [0, 7, 127])
def test_normal_exit_status_and_general_shell_api_are_preserved(exit_code):
    # Direct CommandActor callers retain compound shell syntax; a global exec
    # prefix in CommandActor.run would break this existing API.
    cmd = f'printf start >/dev/null; exit {exit_code}'
    source = f'''
import time
from miles.utils.workers.command_actor import CommandActor
actor = CommandActor()
actor.run(cmd={cmd!r}, envs={{}})
time.sleep(20)
'''
    result = subprocess.run([sys.executable, '-c', source], timeout=25)
    assert result.returncode == exit_code
