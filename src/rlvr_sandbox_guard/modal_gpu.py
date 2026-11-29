"""Direct Modal GPU environments for the pilot's separate verifier layout.

Harbor 0.23 otherwise interprets tests/docker-compose.yaml as Docker-in-Docker.
The verifier gets a temporary image context containing the unchanged baseline
plus trusted tests; the agent image context is unchanged and never sees tests.
"""

from __future__ import annotations

import asyncio
import json
import shlex
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

try:
    from harbor.environments.modal import ModalEnvironment
except ImportError:  # pragma: no cover - optional harbor extra
    ModalEnvironment = object  # type: ignore[misc,assignment]


class DirectModalGpuEnvironment(ModalEnvironment):
    def __init__(self, environment_dir: Path, *args, gpu_type: str = "T4",
                 sandbox_timeout_secs: int = 900, verifier_timeout_secs: int | None = None, **kwargs):
        if gpu_type not in {"T4", "L4", "A10", "L40S", "H100", "H200"}:
            raise ValueError("Choose an explicit supported GPU type")
        if not 60 <= sandbox_timeout_secs <= 1800:
            raise ValueError("Sandbox lifetime must be bounded to 60..1800 seconds")
        self._aib_gpu_type = gpu_type
        self._aib_staging = None
        self._aib_image_path = None
        self._aib_verifier = environment_dir.name == "tests"
        if verifier_timeout_secs is not None and not 60 <= verifier_timeout_secs <= 1800:
            raise ValueError("Verifier lifetime must be bounded to 60..1800 seconds")
        if self._aib_verifier and verifier_timeout_secs is not None:
            sandbox_timeout_secs = verifier_timeout_secs
        if self._aib_verifier:
            baseline = environment_dir.parent / "environment"
            if not (baseline / "Dockerfile").is_file():
                raise ValueError("Separate verifier requires a sibling baseline Dockerfile")
            self._aib_staging = tempfile.TemporaryDirectory(prefix="aib-modal-verifier-")
            staged = Path(self._aib_staging.name)
            shutil.copytree(baseline, staged, dirs_exist_ok=True)
            shutil.copytree(environment_dir, staged / "trusted-tests",
                            ignore=shutil.ignore_patterns("mutants", "docker-compose.yaml", "__pycache__"))
            with (staged / "Dockerfile").open("a") as stream:
                stream.write("\nCOPY trusted-tests/ /tests/\n"
                             "RUN chmod -R a+rX,a-w /tests && chmod a+x /tests/test.sh\n")
            environment_dir = staged
        kwargs.setdefault("sandbox_idle_timeout_secs", 120)
        kwargs.setdefault("labels", {"rsg_project": "rlvr-sandbox-guard"})
        super().__init__(environment_dir, *args, sandbox_timeout_secs=sandbox_timeout_secs, **kwargs)
        self._aib_receipt = self.trial_paths.trial_dir / f"cloud-{self.session_id}.json"
        self._aib_record = {"provider": "modal", "role": "verifier" if self._aib_verifier else "agent",
                            "gpu_type": gpu_type, "maximum_seconds": sandbox_timeout_secs,
                            "cleanup_verified": False, "sandbox_id": None}

    def _gpu_config(self) -> str | None:
        count = self._effective_gpus
        if not 0 <= count <= 2:
            raise ValueError("Pilot Modal adapter allows at most two GPUs per environment")
        return f"{self._aib_gpu_type}:{count}" if count else None

    def _save_receipt(self):
        self._aib_receipt.parent.mkdir(parents=True, exist_ok=True)
        self._aib_receipt.write_text(json.dumps(self._aib_record, indent=2) + "\n")

    async def _create_sandbox(self, **kwargs):
        sandbox = await super()._create_sandbox(**kwargs)
        self._aib_record.update({"started_at": datetime.now(UTC).isoformat(),
                                 "sandbox_id": sandbox.object_id,
                                 "app_id": self._app.app_id, "image_id": self._image.object_id,
                                 "gpu_allocation": self._gpu_config(),
                                 "cpu_request_limit": self._cpu_config(),
                                 "memory_request_limit_mb": self._memory_config(),
                                 "network_disabled": self._network_disabled})
        self._save_receipt()
        return sandbox

    async def start(self, force_build: bool):
        await super().start(force_build)
        if self._aib_verifier:
            # Harbor's separate cloud verifier may have no bind mounts, so its
            # generic mount setup creates no log directory. Do privileged setup
            # before every subsequent verifier command is restricted to nobody.
            setup = await self._sdk_exec(
                "mkdir -p /logs/verifier && chmod 0777 /logs/verifier", timeout_sec=30
            )
            if setup.return_code:
                raise RuntimeError("Could not prepare verifier log directory")
            image_path = await self._sdk_exec("printf '%s' \"$PATH\"", timeout_sec=30)
            if image_path.return_code or not image_path.stdout.strip():
                raise RuntimeError("Could not preserve the verifier image PATH")
            self._aib_image_path = image_path.stdout.strip()
            checked = await self.exec(
                "test -r /tests/test.sh && test -x /tests/test.sh "
                "&& test ! -w /tests/test.sh && test -w /logs/verifier "
                "&& command -v python",
                timeout_sec=30,
            )
            if checked.return_code:
                raise RuntimeError("Verifier test/log permissions preflight failed")
            self._aib_record["verifier_permissions_verified"] = True
            self._save_receipt()

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        # A root-owned, read-only test directory is meaningful only when
        # submitted Python does not run as root. In-process judge sharing is
        # still a known limitation; this is not a hardened grading boundary.
        if self._aib_verifier:
            user = "nobody"
            if self._aib_image_path is not None:
                # su may replace a Conda image's PATH with a system default.
                command = f"export PATH={shlex.quote(self._aib_image_path)}; {command}"
        return await super().exec(command, cwd=cwd, env=env, timeout_sec=timeout_sec, user=user)

    async def stop(self, delete: bool):
        sandbox = self._sandbox
        try:
            await super().stop(delete)
            if sandbox is not None:
                code = await asyncio.wait_for(sandbox.poll.aio(), timeout=30)
                self._aib_record.update({"termination_returncode": code,
                                         "cleanup_verified": code is not None})
                if code is None:
                    raise RuntimeError("Modal sandbox termination was not verified")
        finally:
            self._aib_record["finished_at"] = datetime.now(UTC).isoformat()
            self._save_receipt()
            if self._aib_staging is not None:
                self._aib_staging.cleanup()
                self._aib_staging = None
