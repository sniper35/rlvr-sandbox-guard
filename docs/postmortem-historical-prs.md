# Post-Mortem: Why Historical GitHub PRs Fail as Frontier AI-Infra Capability Benchmarks

This repository preserves the container-isolation, patch-validation, and deterministic shortcut-screening infrastructure extracted from an internal AI-infrastructure benchmark effort. We halted capability-ranking claims rather than shipping a contaminated or saturated leaderboard. Below are the two empirical failure modes that forced that decision.

---

## 1. Historical Upstream PRs Saturate Under Read-Only Source Inspection (`12/12` SHORTCUT)

Before spending GPU hours building containerized reproducers for candidate upstream PRs across `vLLM`, `SGLang`, `Megatron-LM`, `radixark/miles`, and `THUDM/slime`, we built a deterministic two-vendor read-only shortcut gate (`src/rlvr_sandbox_guard/diagnosis.py`).

- **Protocol:** Give two independent frontier coding models *only* the neutral ticket (`instruction.md`) and the clean baseline source tree—no GPUs, no runtime reproducer, no network, no upstream issue thread—and require a structured `DIAGNOSIS.json` (`DIAGNOSIS_SCHEMA_V2`) naming the exact root-cause mechanism (`rc_hit`) and required fix sites (`site_recall >= 4/5`).
- **Observed Result:**
  - **Backtest round (8 historical candidates):** `8/8` classified `SHORTCUT` (`13/16` individual frontier cells localized the exact root cause and fix sites without executing a single line of code).
  - **Prospective round-3 shortlist (4 candidates):** `4/4` classified `SHORTCUT` under *both* frontier vendors.
  - **Combined (`12/12`):** Zero historical PR candidates survived as `OPAQUE`. Calibrated multi-GPU anchors (`Megatron-LM #2769`, `SGLang #33289`, `vLLM #29781`) were solved by frontier models on first contact in 9–22 minutes.

**Takeaway:** A recent merge date or paraphrased prompt does not establish difficulty or absence of pattern-level solvability. Any PR-derived benchmark should run a cheap CPU-only read-only shortcut filter *before* investing in GPU container construction.

---

## 2. Apparent Frontier Model "Failures" Frequently Turn Out to Be Verifier Fixture Defects

When running initial calibrations, frontier models appeared to fail several tasks—including `miles-worker-lifecycle`, `sglang-lora-request-lifetime`, and `vllm-nccl-transfer-isolation`. Auditing every failing trace instead of reporting raw scores uncovered grading defects in all three:

1. **Over-narrow mock fixture (`miles-worker-lifecycle`):** Two valid model patches called `spec.env_var(ctx)` inside `post_setup`—matching the real production `BaseWorkerSpec` and `RayWorkerManager` contract—but failed only because the standalone test harness passed a `SimpleNamespace` stub missing `env_var`. Repairing the fixture in `lifecycle_adjudication_v2.py` / `lifecycle_full_adjudication_v2.py` and regrading retained patches equally moved completed calibration passes to **`9/9`** (with `18/18` repeated ordinary, alternative-correct, and adversarial controls passing).
2. **Entry-point fixture drift (`sglang-lora-request-lifetime` & `vllm-nccl-transfer-isolation`):** Auditing and rebuilding the entry-point verifiers against production constructors (`LoRA` v4: `27/27` qualified controls; 2-GPU `NCCL` v2: `24/24` qualified controls) showed that earlier frontier failures were verifier artifacts rather than engineering errors.

**Takeaway:** In RLVR and agent evaluations, **unverified graders measure grader bugs more reliably than model capability**. Every task requires:
- Matched no-op, reference, partial-fix mutant, and alternative-correct controls,
- Namespace- and UID-isolated external adjudication (`adjudication.py`, `lifecycle_full_adjudication_v2.py`) so candidate Python can never forge `junit.xml`, hijack `pytest`, or bypass async teardown checks, and
- Strict separation between *construction qualification* (does the sandbox work?) and *capability claims* (is the task actually unsaturated and uncontaminated?).
