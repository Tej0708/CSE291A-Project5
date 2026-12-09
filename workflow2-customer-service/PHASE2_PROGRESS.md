> **December 5, 2026 update:** The matched 18-run model comparison is complete and validated. The submission now includes automated answer assessment, all required metric summaries, and the official Phase 2 requirement checklist. Start with [Phase 2 submission](phase2_submission/SUBMISSION.md). Older pending-execution statements below are historical. Raw results are in `results/comparison18_live_20261205_162120`.

# Phase 2 progress: existing-result audit

Source revision: `43e4d4f4fabe94c20ee23526aa6300bc43d033f9` on
`yanghede88/CSE291A-Project5-phase2-workflow2`, branch `phase-2-workflow-2`.
This report uses `results/phase2_dev_20261203_final` without changing or rerunning
its experiments. Other development revisions are not pooled with it.

## Current decision: existing results only

For now, use the saved results only. No new deterministic comparison runs or
live API experiments are included in the current implementation step.

The next 18-run comparison is now prepared offline in
[comparison18_v1/PLAN.md](comparison18_v1/PLAN.md), with a frozen manifest and
local preflight. It has not been executed; there are no new comparison results.

- **Available now:** the 400-run development comparison below, the explanation
  of BASE-0036 failures, and the saved shared-state restoration trace.
- **Code ready; experiment deferred:** Phase 2 now includes `always_verify`
  with the shared `stage_boundary_v2` protocol. The selected 18-slot schedule
  and request-cap check are ready, but provider execution is not authorized. See
  [PHASE2_VERIFICATION.md](PHASE2_VERIFICATION.md) for implementation details.
  There are no results for that baseline in this saved comparison, so its performance
  remains unknown. Historical `phase1_always_verify` results do not close the
  gap because their notification conditions differ.
- **Still pending:** independent answer-quality review of the saved outputs.
  Existing UNREVIEWED labels remain unchanged; no semantic recovery success
  rate is claimed.
- **Reporting rule:** retain failures and nonactivated faults, preserve the
  original evidence, and describe the missing comparison as a remaining
  Phase 2 requirement. Existing-results-only is a scope decision, not evidence
  that every professor requirement has been fulfilled.

## Existing results

The saved schedule contains 8 development base cases × 5 conditions × 5 policies
× 2 deterministic repetitions = 400 runs. Each policy has 80 runs, including
clean controls and failed runs; 56 runs per policy activated a fault.

| Policy | Completed / 80 | All records valid / 80 | Helper executions (total) | Business tool calls (total) | Discarded calls (total) | Mean end-to-end ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Unprotected | 70 | 56 | 160 | 320 | 0 | 23.117 |
| Full restart | 70 | 70 | 204 | 408 | 128 | 23.537 |
| State machine | 22 | 22 | 88 | 246 | 50 | 22.802 |
| Selective recovery | 70 | 70 | 180 | 360 | 96 | 22.882 |
| State machine + recovery | 70 | 70 | 168 | 478 | 106 | 23.013 |

These are structural measurements, not semantic task-correctness rates. All
saved answer-quality assessments remain UNREVIEWED. All these runs used zero
model calls: zero observed model tokens cannot demonstrate LLM cost savings.
Business tool calls include verification reference reads; discarded calls and
helper executions are separate measures. Two deterministic repetitions do not
establish model variability or a stable latency speedup. Fewer calls in the
state-machine-only policy must be interpreted alongside its early failures.

Across this fixed schedule selective recovery uses 24 fewer helper executions
and 48 fewer business tool calls than full restart (11.8% fewer in each case),
with equal structural completion and record-validity counts. This is a
descriptive comparison across all 80 slots, including clean and failed slots.

Reproduce totals and per-file provenance, without running a workflow:

```sh
python summarize_phase2_saved.py results/phase2_dev_20261203_final
```

## Why ten runs fail in each recovery policy

All ten failures in selective recovery, full restart, and combined recovery are
BASE-0036: five conditions × two repetitions. The clean case fails too.
The expected issues are `charge_after_cancellation` and `password_reset`.
The deterministic classifier additionally creates `subscription_status`.
That issue has no scenario-specific record: the service returns `unavailable`.
The loop spends the remaining iterations on it and never completes the password
reset issue. The final failure is `iteration_budget_exhausted`.

Evidence: `results/phase2_dev_20261203_final/BASE-0036-NONE__selective_recovery__r1/result.json`,
classification event and subsequent `helper_candidate`/`router_selection` events.
This is a pre-existing classification/scenario mismatch, not evidence that an
injected fault defeated recovery. It still counts as end-to-end failure. Keep
it in the denominator; do not repair fixtures or remove cases retrospectively.

## Shared-state restoration example

Trace: `results/phase2_dev_20261203_final/BASE-0011-QA_CORRUPTION__selective_recovery__r1/result.json`.
Run ID: `0fb8a6c5-1ed9-4ff1-bf34-16a7b8f9e6a6`.

1. Event 23 verifies `duplicate_charge` using helper artifact 3 and QA artifact 4.
2. Corrupted feedback artifact 5 causes routing artifact 6 to change that issue
   from verified back to assigned (event 26, explicitly marked invalid).
3. Event 27 supplies the faulty artifact identity. Event 29 invalidates artifacts
   5 and 6; journal restoration removes the affected assignment and restores the
   earlier verified issue snapshot and evidence.
4. The next routing transition selects `installation_failure` (event 32).
   The final issue validation retains helper artifact 3 and QA artifact 4 for
   `duplicate_charge`: its valid answer was not regenerated.

This demonstrates rollback of shared issue state after a downstream mutation,
not merely regeneration of an answer. Artifact numbers above are suffixes of
the run's full artifact IDs. The existing tests also cover helper corruption
rollback, timeout, prompt injection, and oracle-triggered full restart.

## State and irreversible-action scope

The service functions read copied, static simulated records; they do not issue
refunds, change subscriptions, send messages, write customer files, or operate
a browser. A record stating `refund_issued` describes fixture data, not a refund
performed by this workflow. Recovery restores the in-memory issue phases,
evidence, and accepted record/answer snapshots via the transition journal.
Trace history and resource accounting remain intact.

There are no executed external irreversible actions in these experiments.
External state rollback and compensation are therefore not evaluated. If real
side effects are added later, unreversed effects must be reported as incomplete
recovery; replaying model calls cannot be counted as undoing them.

## Remaining minimum requirements

- The existing Phase 2 full-restart and selective policies share delayed fault
  notification and dispatch budgets. Historical `phase1_always_verify` uses a
  different orchestrator and detection protocol. The matched verification
  baseline code is now available, but comparison runs remain deferred. All
  participating Phase 2 arms must be run together under `stage_boundary_v2` in
  a new experiment; do not merge those measurements into the old table.
  `state_machine` is not substituted for the verification baseline.
- Independently review final answers with the existing review template and
  rubric. Automated structural checks and this audit are not human approval.
- Keep classification failures, skipped/nonactivated faults, and unreviewed
  answers explicit when reporting correctness and recovery rates.

Validation during the original saved-result audit: `python -m unittest test_phase2 test_workflow2_comparison -q`
passed 11 tests. These tests use deterministic/scripted clients, not paid API
experiments. No saved experimental results or human labels were modified.
