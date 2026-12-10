# Phase 2 recovery measurement definitions

`summarize_recovery(result, mode)` returns 17 fields for a finished logical
trial. It complements existing `summarize_trace`, `propagation` and
`discarded_calls` measurements. `compare_recovery.trial()` exports these fields directly into
trial JSONL/CSV; the analyzer aggregates selected report-level measurements.

## Fault notification protocol

New experiment CLI runs use `stage_boundary_v1`: all policies receive the fault
identity after the affected agent candidate or failure, the initial context read,
or a failed mutating action. The affected agent consumes a faulty input before
notification; downstream agents have not run. Full restart and selective recovery
stop the pass immediately. Always-verify keeps its reference checks and also
rejects oracle-identified candidates. Notification itself is not a model or
verification call and does not count as recovery in the unprotected or guard-only
modes.

`legacy_policy_boundaries` preserves post-pass oracle recovery and earlier local
verification. It remains the Python API default for historical tests. Manifests,
trial rows and trace headers label the protocol; matched comparisons exclude
different protocols. Saved historical results without the label remain legacy.

## Recovery execution (4 fields)

- `execution_pass_count`: full workflow passes entered, not physical traces
  or local verification retries. A failed checkpoint restoration may start
  recovery without entering a second pass.
- `recovery_attempted`: actual full restart, local retry or selective recovery
  interval. `recovery_succeeded`: completed run with passing full checker
  after recovery; null if no recovery was attempted. Existing task correctness
  is measured separately, across all trials.
- `recovery_latency_ms`: local retry intervals plus full-restart second
  attempt time or selective recovery start-to-finish time. Failed/unclosed
  intervals are counted through the trace endpoint. Both oracle policies include
  final artifact/state checking. For selective recovery, the trial measurement
  extends through `workflow_completed`; raw `repair_latency_ms` still measures
  the replay interval ending at `recovery_finished`. New manifests declare
  `oracle_recovery_latency_scope=through_final_validation`. Historical reports
  retain their recorded latency values and identify the earlier scope, which
  excluded final checking for selective recovery.

## Artifact preservation (7 fields)

- `artifacts_before_recovery`: active outputs at the first recovery boundary.
  Always-verify counts accepted verified outputs, not the rejected output.
  Full restart and selective recovery count exposed outputs before retry,
  including a faulty candidate if one was produced. These denominators differ
  even under shared notification. For interrupted candidate creation, no output
  is credited as active; completed inference still counts as work.
- `invalidated_artifacts`: explicitly dependency-invalidated outputs, not
  all outputs discarded by full restart. `retained_artifacts`: original
  outputs kept by the recovery decision. Failed bookkeeping before committing
  invalidation earns no retention credit.
- `reused_artifacts`: distinct retained IDs returned by the resumed stage
  resolver (always-verify: inferred from later computational dependencies).
  This does not imply all were consumed downstream in a failed pass.
  `valid_reused_artifacts` and `invalid_reused_artifacts` count independent
  final stage checks of these exact IDs, not regenerated versions. Unknown
  validity = total reused minus valid and invalid counts. Report invalid or
  unknown reuse rather than crediting it as valid.
- `valid_retained_fraction`: independently valid retained / pre-recovery
  active outputs; null if denominator is zero or retained validity unknown.
  Aggregate only defined fractions and report their count. IDs remain in traces.

## Preserved action work (2 fields)

- `retained_authorized_actions`: completed mutating writes preserved in the
  restored prefix that passed their original authorization audit. This is not
  a replacement for independent final-state correctness checking.
- `replayed_completed_actions`: subsequent dispatches of a tool type whose
  earlier successful write of that type was rolled back. Arguments may differ
  after recomputation. Failed dispatch retries alone are not replay. Full
  restart discards its simulated environment. No real external side effects
  are claimed undone. Before/after state remains available in checkpoint events.

## Enforcement (2 fields)

- `transitions_rejected`: action requests blocked before dispatch. Excludes
  terminal-phase rejection (no requested action); that event and failure
  remain in the trace/result. Non-enforcing policies have zero guard rejections,
  not proof of zero lifecycle violations. Existing unauthorized-action counts
  are the comparable safety metric across all policies.
- `transition_validation_ms`: direct action and terminal guard validation time.
  Allowed actions can still fail or be blocked by budget. Internal integrity
  checks verify guard/audit relationships and no rejected action dispatch.
  Authorization and lifecycle reasons remain in traces, not aggregate fields.

## Overhead (2 fields)

- `retention_tracking_ms`: direct Phase 2 artifact and order-context cache
  bookkeeping time, not total tracing overhead.
- `recovery_bookkeeping_ms`: selective bookkeeping time, including trace
  reading, graph traversal, checkpoint selection/restoration and logging.
  `trace_read_ms`, `dependency_ms` and `checkpoint_ms` remain in the event for
  cross-workflow analysis; they are included in the total, not additive to it.
  Bookkeeping is also included in recovery latency.
- Existing verification calls retain their original accounting. Guards are
  deterministic computation, not tool calls. Provenance logs, action audits
  and state snapshots already exist in Phase 1; paired clean E2E comparisons
  can assess overall incremental overhead with inference variability.
  Missing instrumentation/interrupted bookkeeping is null, not zero.

## Existing measurements preserved by the evaluation runner

Task/full correctness, fault activation and propagation, unauthorized actions
(attempted/dispatched/executed), E2E latency, model/tool/verification calls,
tokens/inference cost, discarded calls/tokens and recomputed stages. Discarded
calls count actual owners, not artifact versions, including inference that
finishes before artifact injection interrupts cache insertion. First-time
execution of an unfinished stage is not recomputation. Unknown usage remains
unknown. Separate accidental/adversarial faults and report unactivated/ignored
faults explicitly. Compare matched schedules and budgets; do not infer
counterfactual prevented work from one trace. No automatic root-cause detection
is evaluated.

New paired experiments retain per-trial `BudgetExceeded` outcomes as failures
and continue the schedule. They remain eligible when the clean control passes
and the fault activates. A global `InferenceBudgetExceeded` still stops the
experiment and excludes the interrupted pair. The manifest's
`per_trial_budget_policy` distinguishes this from historical results; analysis
preserves historical eligibility rules. Matched comparisons also report each
policy's number of budget-exhausted trials.
