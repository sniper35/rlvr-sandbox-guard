# Source and contract provenance

This public development task derives from [vLLM PR #59500](https://github.com/vllm-project/vllm/pull/59500).
It is not an uncontaminated holdout; model difficulty is unknown.

- Repository: `vllm-project/vllm`, Apache-2.0. The original license and unchanged production package source are supplied.
- Baseline: `fcfacc3499b3f45978fc92a1b300f817cd17bb77`.
- Reference and merge: `a810316c0894b8a43e53458ae5b14c9ad0b18b5d`.
- GitHub commit/compare APIs establish that the baseline is the reference merge's first parent, exactly one commit ahead and zero behind. The baseline archive is 43,656,040 bytes, SHA-256 `ed6287c91ac5a9cfd994f93ed6a8f83b095d5f591974c2976436c3874fcfc7d2`.
- Earliest verified exposure in the bounded survey: PR creation, 2026-09-30 21:52:37 UTC. Merge: 2026-10-02 03:19:29 UTC. Retrieval: 2026-10-02. Earlier exposure may exist; merge time is not a training cutoff.
- Upstream explicitly discloses Claude Code assistance. Exact disclosure/source evidence is retained in `research/candidates-inference.json`.

The reference is the exact upstream diff in three production files, without its
upstream tests. The agent snapshot contains the complete original `vllm/`
package, not extracted function bodies, invented APIs or a TODO scaffold.
`source-files.json` hashes the original snapshot. The bounded `reproduce.py` is
an authored caller fixture, not implementation scaffolding. It is visible to the
agent and performs genuine two-process GPU communication. No source PR IDs,
reference patch, verifier or author admission notes are copied into the image.
The public reproduction must be qualified before using it as observed evidence.

## Mechanism and execution boundary

The verifier uses separate trainer/worker processes, real CUDA tensors and the
actual ctypes-loaded NCCL library. It retains complete production
`NCCLWeightTransferEngine`, `SparseNCCLWeightTransferEngine`,
`PyNcclCommunicator`, `StatelessProcessGroup`, packed producer/consumer functions,
weight-patch application, `VllmConfig`, `ParallelConfig`, and batch-invariance
configuration. A small real `torch.nn.Module` supplies the supported copy-based
`load_weights` consumer boundary. There is no mocked communicator, environment
helper, collective, process group or tensor.

The worker executes an internal NCCL collective before transfer initialization
and another afterwards. Both TCPStore and pre-shared unique-ID rendezvous are
covered. Each scenario includes ordinary dense, packed dense and sparse updates
across three rounds, exact payload/untouched-element checks, an independent
cross-rank completion collective and persistent-setting checks. Fixtures include
both unset and common exported launch settings, and repeated invariance setup.
Malformed initialization is tested in fresh interpreters to verify exception
recovery. Those error-path tests use upstream's explicit CPU platform and the
real loaded library; they are not GPU evidence.

This is weight-transfer consumer integration, not full model serving, a trainer
HTTP/Ray stack, RL convergence or throughput. Communication uses actual NCCL over
loopback sockets with P2P/SHM/IB transports disabled in the isolated container.
No multi-host/RDMA claim is made. Candidate patches are restricted to the three
production files and replayed on fresh baseline source. The ordinary in-process
verifier is not adversarially hardened against malicious Python.

## Native runtime and source reference

The image pins the Python base digest, Debian snapshot and Python wheel hashes.
It installs the official CUDA 13 vLLM wheel built from the **same exact baseline**
with its SHA-256 and copies that wheel's native objects into the unchanged source
snapshot. After the grader reconstructs fresh source, a trusted task bootstrap
restores only native `.so` and generated `_version.py` assets from that installed
wheel and verifies copied bytes. It never replaces the three candidate Python
files. `source-artifacts.json` records both x86-64 and ARM64 wheel URLs,
revisions, sizes and hashes. The component import/runtime dependency lock omits
serving-only extras; installing the entire vLLM dependency declaration is not
claimed. The actual target platform is CUDA, not a CPU platform shim.

NCCL 2.29.7 is pinned. Before test collection, the verifier requires two CUDA
GPUs, the real production CUDA platform and a successful `ncclGetVersion` result
of at least 22907; it records loaded library paths/hashes, driver and GPU details.
A missing driver/library/device fails infrastructure preflight and produces no
passing test result. Actual collectives remain mandatory after that check.
The source-side CPU image build only checks imports and library resolution.

NCCL's original `src/misc/param.cc`, `src/include/param.h` and `LICENSE.txt` are
provided under `vendor/nccl-2.29.7/` as a neutral, offline dependency reference.
They come from NVIDIA tag `v2.29.7-1`, immutable commit
`b91894bd5b190c874d98a017f93f5daa515b65d0`, with per-file SHA-256 values in the
source artifact record. This supplies an otherwise undiscoverable native
parameter-loading API without writing a task-specific repair recipe.
[NVIDIA release](https://github.com/NVIDIA/nccl/releases/tag/v2.29.7-1),
[vLLM exact-wheel installation documentation](https://docs.vllm.ai/en/latest/getting_started/installation/gpu/),
[CUDA 13 driver compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/minor-version-compatibility.html).

## Instruction and scope audit

The instruction supplies the observable startup/weight-update stall, a bounded
reproducer, required correctness/preservation invariants, runtime facts and
explicit 150-second scenario / 25-second progress deadlines. It does not name
native parameter caching as the cause, prescribe saved-environment state,
introduce the reference's helper names, explain where to wrap constructors, or
supply a fix sequence. The production and dependency source must be read to
connect configuration initialization to both worker consumers and native library
behavior. The A1 source-reading litmus is negative: the reference cannot be
written from the instruction alone. Root review approved this framing on
October 2, 2026, before GPU controls or model exposure.

A2 evidence: the exact reference changes three substantively connected
production files, 119 added/removed raw lines. A Python token/AST audit excluding
blank lines, comments and standalone docstrings counts **82 code lines**:
17 in shared communicator initialization, 23 in batch-invariance configuration,
and 42 in the native-library/environment utility. This meets the multi-file
preference through production interactions, not file-name padding; it is below
the alternative approximate 100-code-line heuristic. No implementation scaffold
was authored. Neither size nor successful construction establishes difficulty.

Four plausible incomplete fixes preserve the rest of the reference while
omitting native parameter re-reading, covering only TCP rendezvous, omitting
process-setting restoration, or overwriting the original values during repeated
setup. GPU and error-path controls must reject them through observed behavior.

Qualification and failures belong outside the sealed task, under
`reports/vllm-nccl-transfer-isolation/`; raw runs/downloads stay ignored. No
construction result or evaluated-model outcome is asserted by the source seal.

The unexposed v0.1.0 seal was archived before any GPU/model run when fresh-source
replay was found to discard image-workspace native objects. v0.1.1 adds the
trusted native bootstrap; the production baseline, reference, behavioral tests
and mutants are unchanged. The archived manifest and changed assets are under
`reports/vllm-nccl-transfer-isolation/versions/0.1.0-pre-gpu-packaging/`.
