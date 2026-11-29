A command worker's owner can disappear while its server remains alive and holds
its TCP port, blocking the next run. Repair the command-worker lifecycle in the
provided Miles source component.

The contract is:

- A worker launched by the Ray command-worker manager must terminate and release
  its listening ports when its owning Ray manager dies. Abrupt SIGKILL of the
  immediate actor process must also terminate the command on Linux.
- Graceful manager shutdown must let a cooperative command finish its SIGTERM
  handler within the existing grace period, then release its ports. A fresh
  manager must be able to reuse those ports.
- Preserve the command's arguments and environment, including shell-quoted
  spaces and literal metacharacters. `CommandWorkerSpec.launch_command` produces
  one simple command, conventionally rendered by `shlex.join(argv)`; it does not
  require compound shell control flow.
- `CommandActor` used directly outside that manager remains a general shell
  command API, including compound commands. Preserve normal exit codes. If the
  command dies from signal N, report actor exit status 128+N.

Work in `/workspace`. The editable files are
`miles/utils/workers/ray_worker_manager.py`,
`miles/utils/workers/command_actor.py`, and
`miles/utils/workers/worker_spec.py`. Preserve the surrounding APIs and do not
replace the real process launch or Ray behavior with mocks. Do not alter the
process trampoline or cleanup utilities.

This is a reduced production-source component: the worker manager and its
import dependencies are supplied, with Linux, Ray, and CPU dependencies installed.
The full training/inference application and GPUs are not part of this task.
