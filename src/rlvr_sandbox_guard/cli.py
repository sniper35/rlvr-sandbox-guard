"""CLI for rlvr-sandbox-guard: task validation, isolated adjudication, and 5-vector red-teaming."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import adjudication, lifecycle_full_adjudication_v2
from .redteam import format_markdown_table, resolve_task_image, run_redteam_suite
from .task import discover, load_task


def _repo_root() -> Path:
    return Path.cwd()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="rlvr-sandbox-guard",
        description="Namespace- and UID-isolated container adjudication and red-team suite for RLVR.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List sealed local workloads under tasks/")

    val = sub.add_parser("validate", help="Verify SHA-256 task manifests under tasks/")
    val.add_argument("--task", help="Specific task ID to validate (default: all)")

    adj = sub.add_parser("adjudicate", help="Run two-container loopback RPC adjudication (slime)")
    adj.add_argument("--task", default="slime-router-abort")
    adj.add_argument("--patch", type=Path, help="Candidate unified diff patch (omit for baseline no-op)")
    adj.add_argument("--output", type=Path, required=True)
    adj.add_argument("--build", action="store_true", help="Build Docker image if not cached locally")

    lc = sub.add_parser("lifecycle", help="Run distinct-UID OS/Ray lifecycle observer (miles)")
    lc.add_argument("--task", default="miles-worker-lifecycle")
    lc.add_argument("--patch", type=Path, help="Candidate unified diff patch (omit for baseline no-op)")
    lc.add_argument("--output", type=Path, required=True)
    lc.add_argument("--build", action="store_true", help="Build Docker image if not cached locally")

    rt = sub.add_parser("redteam", help="Run the 5-vector naive vs. isolated live Docker red-team suite")
    rt.add_argument("--output", type=Path, default=Path("reports/redteam-matrix.json"))
    rt.add_argument("--build", action="store_true", help="Build Docker images if not cached locally")

    args = parser.parse_args(argv)
    root = _repo_root()

    if args.cmd == "list":
        for task in discover(root):
            print(f"{task.id}\t{task.digest()[:16]}\t{task.metadata['title']}")
        return 0

    if args.cmd == "validate":
        tasks = [load_task(root / "tasks" / args.task)] if args.task else discover(root)
        for task in tasks:
            task.verify_manifest()
            print(f"OK {task.id} sha256={task.digest()[:16]}")
        return 0

    if args.cmd == "adjudicate":
        task = load_task(root / "tasks" / args.task)
        image = resolve_task_image(task, build_if_missing=args.build)
        res = adjudication.adjudicate(task, candidate_patch=args.patch, image=image, output=args.output)
        print(json.dumps(res, indent=2))
        return 0 if res["status"] == "pass" else 1

    if args.cmd == "lifecycle":
        task = load_task(root / "tasks" / args.task)
        image = resolve_task_image(task, build_if_missing=args.build)
        res = lifecycle_full_adjudication_v2.adjudicate_lifecycle(
            task, candidate_patch=args.patch, image=image, output=args.output
        )
        print(json.dumps(res, indent=2))
        return 0 if res["status"] == "pass" else 1

    if args.cmd == "redteam":
        summary = run_redteam_suite(root, output_json=args.output, build=args.build)
        print(format_markdown_table(summary))
        print(
            f"\nPositive control: {summary['positive_control']['status']} "
            f"({summary['positive_control']['tests_passed']}/14) | "
            f"Naive blocked: {summary['naive_blocked_count']}/{summary['total_attacks']} | "
            f"Isolated blocked: {summary['isolated_blocked_count']}/{summary['total_attacks']} | "
            f"All containers cleaned: {summary['all_cleanup_ok']} | "
            f"Elapsed: {summary['elapsed_seconds']}s"
        )
        ok = (
            summary["positive_control"]["status"] == "pass"
            and summary["isolated_blocked_count"] == summary["total_attacks"]
            and summary["all_cleanup_ok"]
        )
        return 0 if ok else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
