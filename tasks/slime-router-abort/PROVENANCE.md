# Provenance and scope

This is historical development/calibration material, not a private holdout. No
coding-model evaluation or difficulty claim has been made.

The source is [THUDM/slime PR 2340](https://github.com/THUDM/slime/pull/2340),
retrieved on October 2, 2026. GitHub reports creation at
`2026-08-31T07:18:27Z` and merge at `2026-09-03T11:54:49Z`. Creation is the
first confirmed public exposure in this audit, not proof that the patch was
private before then. The first commit's author date, `2026-08-31T07:07:29Z`,
is not an independently verified publication timestamp.

The actual [squash commit](https://github.com/THUDM/slime/commit/4c193f1f37509cca70f0e88807a9305b70f63f4e)
has parent `4c1ab40203952b3dcc8582b653f3a83f2c6e8128`; that immutable parent
is the baseline. This intentionally differs from the pull-request API's recorded
`base.sha` (`3778dbf6d1a533ab478ecf5ddaa11449a47752b2`). The PR head is
`1c7c4dc02c70a380ae974101ee0bdc8a30fbbfeb`. The reference is the exact changed
production file from the squash commit, applied as a diff against its parent.
There is no synthetic adaptation to the source.

Thirteen upstream files form the supplied import closure, including LICENSE.
Every source file is copied byte-for-byte from the parent; hashes and immutable
raw URLs appear in `source-files.json`. The full common adapter, parser,
trajectory, sample types, and their supporting imports remain intact. CPU Torch
is installed because upstream sample annotations import it. No import stubs or
AST extraction replace production behavior.

No AI-assistance disclosure was found in the inspected PR body or five commit
messages. That is an observation about disclosures only. A later related change
is [vime PR 410](https://github.com/vllm-project/vime/pull/410), linked from the
original PR; it must not be treated as an independent evaluation split.

# Verification boundary

The client uses real aiohttp sessions, socket reads, JSON payloads, UUIDs, and
exceptions against actual loopback HTTP servers. The authored servers model the
router/worker protocol and ownership lifecycle; they are not SGLang binaries.
An abandoned generation stays pending in the worker fixture until a scoped abort
or explicit test teardown releases it. Concurrent cleanup is checked with an
ordering barrier: one worker withholds its abort response while another must
receive cleanup. Other client generations remain active during cancellation.

The suite covers successful parsing and context-budget preservation, two owner
positions, direct-worker compatibility, timeout, disconnection, invalid directory
entries, discovery failures, peer errors, and peer stalls. The 900-second read
timeout is shortened to 0.15 seconds in one test; aiohttp still raises the actual
socket-read timeout. The suite does not validate model decoding, KV-cache release,
GPU memory, real scheduler behavior, or end-to-end training.

The wrong patches deliberately (1) abort only the first directory worker or
(2) use global cancellation. They are generated from the known reference and
then diffed against the same baseline, so each is a complete alternative
submission. Rejecting them demonstrates specific test sensitivity, not exhaustive
resistance to verifier exploitation.

# Reproduction

Use the root project's qualification CLI, which applies patches to fresh copies,
mounts tests read-only, disables external networking during execution, and grades
no-op/reference/mutant controls separately. The task follows
[Harbor task configuration](https://docs.harborframework.com/core-concepts/tasks/configuration)
and uses a digest-pinned Python 3.12 image, a dated Debian snapshot, and hash-locked
Python dependencies. Linux ARM64 is the initially qualified platform; Linux AMD64
CPU Torch is pinned but not yet executed.

The agent image contains only baseline source, its license, and installed tools.
Provenance, reference patches, mutants, and verifier code live outside the agent
build context. Agent-visible source comments may identify their upstream library,
but no benchmark-specific PR identifiers or future Git objects are added.

Native Harbor uses a separate verifier container and transfers only the declared
production file `/workspace/slime/agent/adapters/common.py`. The verifier starts
from the same baseline dependency image. Harbor 0.23.0 selects `tests/` as its
separate Docker build context and skips test upload; the verifier Compose override
therefore selects `../environment` for its build and mounts the trusted `tests/`
directory read-only at `/tests`. This local Docker integration is distinct from a
portable cloud verifier image. The agent environment cannot see this mount.

Sanitized construction and native Harbor evidence is retained outside this task
under `reports/slime-router-abort/`, so reports do not change the sealed task digest.
Separate containers isolate agent filesystem changes; submitted Python still
executes in the verifier interpreter, so this pilot is not an adversarially hardened
grading service. Native reward files must be checked against JUnit and test stdout.
