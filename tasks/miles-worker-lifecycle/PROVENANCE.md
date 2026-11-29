# Source provenance and scope

This public development task derives from [Miles PR #3718](https://github.com/radixark/miles/pull/3718), inspected through GitHub's API on October 2, 2026. It does not establish uncontaminated exposure or model difficulty. The PR explicitly discloses generation with Claude Code.

| Record | Value |
| --- | --- |
| Source repository | `radixark/miles` |
| Baseline | `23d41d711f3b80544fda655898ed4f051ed644fe` |
| PR head | `cf6d633cc4dd15da49f86bb41fcc0b9ebb645bd1` |
| Squash merge | `833d5bf78bf396744e7abcdcfd6657e534ecbd6c` |
| Earliest observed related problem/solution | Predecessor PR #3687: September 24, 2026, 17:23:20 UTC |
| Target PR created | September 26, 2026, 00:15:16 UTC |
| Merged | September 28, 2026, 03:13:26 UTC |
| First commit | `c659c274402214b058d0c4fd2391c729cc3560cb`, timestamp September 26, 00:13:17 UTC |
| License | Apache-2.0; verbatim upstream LICENSE included |

The baseline is both the first PR commit's parent and the squash merge's parent, verified with GitHub commit metadata. This confirms it predates the fix rather than trusting a mutable branch reference. The [predecessor PR #3687](https://github.com/radixark/miles/pull/3687) described the same occupied-port problem and an alternative supervising-launcher fix on September 24, earlier than the target PR. This is the earliest related public problem/solution availability observed during this audit; commit timestamps do not prove when a branch became public. Other branches, forks, and private exposure were not exhaustively audited. Keep this task in a related slime/Miles family when assigning splits.

`environment/repo` contains 72 verbatim upstream files: the worker-manager import dependency closure and the subprocess trampoline, including original package initialization files. `source-files.sha256.json` records each file's SHA-256. No upstream Git objects, PR discussion, reference patch, or verifier is copied into the image. Only the three changed production files are editable.

The reference patch consists of the three production changes between the baseline and PR head, including the command-spec comment. The verifier was written for this benchmark; it does not compare candidate source to the upstream patch. It tests observable processes, sockets, signal handling, argument/environment preservation, and exit statuses.

## What execution demonstrates

The main tests run the original `RayWorkerManager` and `CommandActor` classes in a real local Ray 2.58 cluster. Worker commands are real Python TCP servers. This validates the process ownership layer used to launch application servers, not the complete Miles training/rollout system. There is no SGLang model, GPU, Kubernetes deployment, distributed training, or multi-node Ray cluster here.

A second parent-death test executes the actual manager `post_setup` method with a small synchronous call-transport adapter and a real `CommandActor` in a separate process. It kills that process with SIGKILL to exercise Linux parent-death behavior independently of Ray's own cleanup. This specific test uses an adapter at the Ray transport boundary; the owner-death and graceful manager-shutdown tests do not.

The upstream package initializer imports PyTorch even for this path, so the environment installs pinned CPU PyTorch. Its unavailable optional DeepEP and Megatron plugins emit warnings; they do not participate in process-lifecycle execution.

The baseline bug is a shell remaining between actor and service. The parent's death signal binds only its direct child; killing that shell can leave the TCP server alive. Additionally, waiting on a terminating shell can cut short the service's graceful handler, and a signal return code needs the public 128+signal exit convention. These mechanisms motivate the behavioral contract; hidden tests require no unstated implementation choice.

## Source documentation

- [GitHub PR metadata](https://api.github.com/repos/radixark/miles/pulls/3718)
- [PR commit chain](https://api.github.com/repos/radixark/miles/pulls/3718/commits)
- [Immutable baseline source](https://github.com/radixark/miles/tree/23d41d711f3b80544fda655898ed4f051ed644fe)
- [Ray actor termination documentation](https://docs.ray.io/en/latest/ray-core/actors/terminating-actors.html), inspected October 2, 2026 (latest documentation was Ray 2.59; executable environment deliberately pins 2.58 from the PR's reported reproducer).

## Qualification procedure

Build from the task root with `docker build -t ai-infra-bench/miles-worker-lifecycle:dev environment`.
Run the image with `/tests` mounted read-only, `/logs/verifier` as an output directory, network disabled, 4 CPUs, 4 GiB memory, and 256 MiB shared memory. Execute `sh /tests/test.sh`. To qualify a reference or mutant, apply that patch to a fresh baseline copy before executing the same tests. `test.sh` preserves pytest's exit status and records JUnit plus reward; unsupported Linux capabilities and collection/setup errors are infrastructure errors, not successful no-op rejection.

`requirements.txt` locks direct and transitive Python dependencies with hashes; Python's container base is digest-pinned. Debian packages, including Git and CA certificates, are resolved from the fixed `20261002T000000Z` snapshots of the Debian and Debian-security archives. Package selection no longer follows the live mirrors. Expiration checking is disabled for those dated archive metadata files; apt still checks their signatures and package checksums. Qualification retains the built image ID. Build artifacts and raw Ray logs belong outside version control.

## Native Harbor isolation

The task declares a separate verifier environment and transfers only the three allowed production files as artifacts. Its verifier Compose file rebuilds the pinned baseline environment and mounts verifier tests read-only; these tests are absent from the agent environment. Agent, environment, and verifier network policies are explicitly `no-network`; the Ray cluster uses local loopback. The core qualification runner independently replays patches into fresh baselines and uses readonly verifier assets. Neither path currently claims protection against arbitrary candidate Python attacking the in-process pytest/JUnit grader.

Qualification evidence lives outside this task's content hash in [reports/miles-worker-lifecycle](../../reports/miles-worker-lifecycle). The final `core-controls.json` records two repeats on the sealed task; `native-harbor.json` records native Harbor separate-verifier oracle and nop execution. Earlier construction controls remain explicitly labeled historical. These controls establish task execution and expected baseline/reference separation, not model solve rates.
