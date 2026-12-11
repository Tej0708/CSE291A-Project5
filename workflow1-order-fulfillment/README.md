# CSE 291A — Workflow 1: Order Fulfillment

This directory implements the order-fulfillment workflow for studying fault propagation
and recovery in a multi-agent system. It includes controlled fault injection,
dependency and action tracing, full-restart and always-verify recovery baselines,
selective recovery with per-action state restoration, optional state-machine enforcement,
and automated experiment analysis.

## Final Phase 2 evaluation results

The six-policy live evaluation is complete. It uses ten evaluation fault schedules,
three repetitions, and matched clean/fault-injected runs under the shared
`stage_boundary_v1` notification protocol (360 trials total).

- [Final live evaluation and raw traces](results/fulfillment/phase2_eval/)
- [Verified analysis and summary tables](results/fulfillment/phase2_eval/analysis/summary.md)
- [Experiment manifest](results/fulfillment/phase2_eval/manifest.json)
- [Trial-level results (CSV)](results/fulfillment/phase2_eval/trials.csv)
- [Matched policy comparisons (CSV)](results/fulfillment/phase2_eval/analysis/matched_policy_comparisons.csv)
- [Historical Phase 1 live evaluation](results/fulfillment/eval_live_final_r3/)

All 360 trials completed, all 180 clean controls passed, and all 180 injected faults
activated. The analyzer reported zero accounting errors. On the 27 accidental-fault
trials per policy, selective recovery matched full restart's correctness (27/27)
while reducing model calls by 22.7% and mean recomputation by 71.4%.
All 45 reused artifacts were independently verified as correct. The adversarial
instruction did not cause observed corruption even without protection; this does
not establish general prompt-injection resistance.

The Phase 1 results use historical notification boundaries and should not be pooled
with the final Phase 2 comparison. Scripted results validate the implementation,
not live-model recovery rates.

## Setup (bash/macOS/Linux)

```bash
# From the repository root (Python 3.10+):
python3 -m venv .venv
source .venv/bin/activate
# Only if .env does not exist yet:
cp -n .env.example .env
pip install -r workflow1-order-fulfillment/requirements.txt
cd workflow1-order-fulfillment
```

Set `OPENAI_API_KEY` and `OPENAI_BASE_URL` in the repository-root `.env` using
your TritonAI credentials and endpoint. The default model is configured by `MODEL_NAME`. Run the W1 commands below from `workflow1-order-fulfillment/` with the virtual environment active.

## Order Fulfillment Workflow

```text
Inventory Agent ─┐
Pricing Agent ───┼─> Planning Agent -> Executor Agent -> simulated tools/state
Shipping Agent ──┘
```

An **agent artifact** is the structured intermediate result produced by an agent. Each artifact
records its `sources`, which can reference earlier agent artifacts or tool-result events in the
same JSONL trace.

Each task execution is one isolated **run**. A run creates fresh mutable state from the
selected immutable dataset (`data/dataset.json` by default), so one task/run cannot
change the starting state of another.

## Execution policies and recovery

Select an execution policy with `--mode` on `main.py` or the experiment runners;
`main.py` defaults to `unprotected`. For matched comparisons, use the experiment
runners and the shared notification protocol described below.

- `full_restart` is an oracle baseline: if a fault was actually injected
  (`fault_applied=true`), it permits one complete retry from fresh dataset state,
  even when the affected candidate was correct or ignored the injected content.
  Clean runs and faults that were never applied do not trigger a restart.
  Infrastructure, configuration, programming, and budget errors still block retries.
- `always_verify` independently checks every produced artifact after injection and
  before downstream consumption, including executor actions before dispatch.
  A rejected output or stage exception permits one fresh stage invocation and a
  second verification. A second failure stops execution. Retries read inputs again
  and regenerate outputs with the model; reference answers are never substituted.
  State-changing tool failures stop the attempt rather than retrying partial effects.

Phase 2 adds `selective_recovery` (oracle-triggered dependency invalidation,
checkpoint restoration and selective recomputation), `state_machine` (guard
only), and `state_machine_selective_recovery` (both). See
[Phase 2 measurement definitions](docs/phase2_metrics.md) for the compact
17-field recovery schema. State-machine validation does not provide fault identity.

Both fault-comparison CLIs default to `stage_boundary_v1`: every policy receives
the injected fault identity after the affected agent candidate or failure, initial
context read, or mutating action failure. Full restart and selective recovery
interrupt the pass immediately. Always-verify also rejects oracle-identified
candidates, including faults its reference checks miss. Its verification costs
remain counted. The Python API keeps the historical default; use
`notification_protocol='stage_boundary_v1'` for programmatic Phase 2 comparisons.
CLI option `--notification-protocol legacy_policy_boundaries` reproduces the
older, different notification timing. Protocols are recorded and must not be
mixed in matched comparisons. See [the experiment guide](docs/live-fault-recovery.md)
for notification timing and external-state limitations.

Recovery policies share one `RunBudget` across retries. Configuration, provider
infrastructure, and budget errors are not retried. Faults are transient: an injected
fault occurs once and is absent on a full restart. Resetting simulated state does
not implement compensation for real external actions.

`WorkflowResult.attempts` preserves each full attempt and its trace. Clean-run
summaries include all attempt paths and sum their resource metrics. Verification
records include elapsed time and rejected artifact dependencies; deterministic
verification consumes a tool-budget unit and no model call.

## Clean baseline and basic runs

The clean baseline establishes fault-free behavior and resource usage for comparison
with fault-injected and recovery runs.

The recommended budgeted baseline command runs all 30 orders once, checks key spending,
and stops before exceeding 150 API calls or its conservative $0.05 local estimate:

```bash
python -m experiments.clean_baseline \
  --output-dir results/fulfillment/clean_baseline_new \
  --max-api-calls 150 --max-cost-usd 0.05
```

Use a new output directory for each experiment. The runner saves provider spending before
and after, public token prices, per-order results, source hashes, an executed-source snapshot,
and full traces. Provider billing remains authoritative; unknown token usage retains a
conservative cost reservation. The default model is
`api-glm-5.3-flash`, with one-second request spacing, no SDK retries, and a 1,024-token
completion cap. `MAX_COMPLETION_TOKENS` can override that cap.

The general-purpose commands below do not apply the baseline runner's dollar/call limit.

Run one fulfillment task:

```bash
python main.py --workflow fulfillment --task-id ORD-1001
```

`--order-id` remains an alias for fulfillment-only usage:

```bash
python main.py --order-id ORD-1001
```

Run several tasks:

```bash
python main.py --workflow fulfillment \
  --task-id ORD-1001 \
  --task-id ORD-1002
```

Run every task in the selected workflow once:

```bash
python main.py --workflow fulfillment
```

Repeat each selected task:

```bash
python main.py --workflow fulfillment --task-id ORD-1001 --runs 5
```

## Paired live fault/recovery experiments

A separate [Workflow 1 evaluation dataset](docs/fulfillment-evaluation.md) provides
30 synthetic orders and 10 matching fault schedules. These ten schedules were also
used in Phase 1, so they form a fixed comparative workload rather than a new blind test set.

Use Python 3.10 or newer. Start with the offline smoke test (no API calls):

```bash
python -m experiments.run_live_fault_recovery --scripted \
  --fault-id F-FUL-01 --output-dir results/fulfillment/fault_smoke_new
```

The runner pairs clean and injected runs under all six policies by default:
`unprotected`, `full_restart`, `always_verify`, `state_machine`,
`selective_recovery`, and `state_machine_selective_recovery`. Repeat `--mode`
to select a subset. Each trial shares one resource budget across recovery passes.
See [live experiment instructions](docs/live-fault-recovery.md) for budgeted live
commands and interpretation limits. 

To reproduce the final Phase 2 live evaluation, use the configuration below.
The limits match the saved manifest; they are guards, not a guaranteed cost or
completion bound. Use a new output directory to preserve the submitted results.

```bash
python -m experiments.run_live_fault_recovery \
  --dataset data/fulfillment_eval.json \
  --faults-file data/fulfillment_eval_faults.json \
  --notification-protocol stage_boundary_v1 \
  --repetitions 3 \
  --seed 20261103 \
  --max-api-calls 4000 \
  --max-cost-usd 1.50 \
  --max-model-calls-per-trial 15 \
  --max-tool-calls-per-trial 60 \
  --output-dir results/fulfillment/phase2_eval_reproduction
```

The recorded run used `api-glm-5.3-flash`, 1,869 model calls, and approximately
$0.274 in estimated inference cost. Actual usage, latency, and provider pricing
may vary between runs. To regenerate analysis from the existing submitted results
without making any API calls:

```bash
python -m experiments.analyze_live_fault_recovery results/fulfillment/phase2_eval
```

For a reproduced experiment, pass its new output directory instead.

## Logs and metrics

Each original baseline attempt writes a JSONL trace under:

```text
logs/fulfillment/<TASK_ID>/<run-id>.jsonl
```

The Phase 2 orchestrator keeps its execution passes in one trace, whereas full
restart can produce separate attempt traces. `trace_count` and
`execution_pass_count` distinguish physical files from passes. Experiment runners
save their traces under the selected output directory’s `traces/` subdirectory.

Each line is a timestamped event such as a model call, tool call, agent artifact, verification event, fault-injection event, or state change. Artifact and tool-event IDs are used to preserve dependency relationships within the trace.

Experiment runners summarize these traces into per-trial and paired metrics. Recorded measurements include:

- model, tool, and verification call counts
- input/output token usage and estimated inference cost
- end-to-end and recovery latency
- fault activation, downstream exposure, and observed corruption
- affected stages and dependency propagation
- policy-invalid actions attempted or executed
- recomputed and discarded work during recovery
- retained and reused artifacts, including independently validated reuse
- retained authorized actions and replayed completed actions
- dependency/recovery bookkeeping and state-machine validation overhead

The paired live evaluation additionally writes files such as `trials.jsonl`, `trials.csv`, `paired.csv`, `summary.json`, and `spend.json`. These preserve trial-level results and matched clean-vs-fault comparisons.

The analyzer writes `analysis/summary.md` for a human-readable overview, along with CSV/JSON tables for detailed analysis. Raw traces remain the underlying audit evidence.

For detailed metric definitions and accounting rules, see [Phase 1 metrics](docs/phase1-metrics.md) and [Phase 2 metrics](docs/phase2_metrics.md).

Useful trace inspection commands:

```bash
# Pretty-print one JSONL event at a time
jq '.' logs/fulfillment/<TASK_ID>/<run-id>.jsonl

# Load the full trace as a JSON array
jq -s '.' logs/fulfillment/<TASK_ID>/<run-id>.jsonl
```

## Checker

`workflows/fulfillment/checker.py` independently checks the agent outputs and final mutable state against
the dataset/oracle rules. The checker is not an LLM and is not just for logging: it determines
whether a clean or fault-injected run actually produced the correct result.

`fulfillment_ground_truth` is available only to the checker and is never passed to an LLM agent.

## Automatic tests

```bash
python -m pytest -q
```

The test suite uses deterministic fake/scripted models and consumes no TritonAI credits.
It covers the fulfillment workflow, checker, dependency/source tracking, fault injection,
recovery policies, evaluation data, experiment accounting, and related invariants.

## Offline fault-injection review

```bash
python -m experiments.review_faults \
  --output-dir results/fulfillment/fault_review_new \
  --baseline-dir results/fulfillment/clean_baseline_step2
```

This command blocks network connections and uses no API credentials or credits. It checks
10 fault schedules, paired clean controls, timestamp-only and total-only diagnostic cases,
and exact-request replay of all 30 saved baseline traces. It preserves source hashes,
traces, and a report in the new output directory. Scripted results establish harness
behavior, not live-model robustness; prompt-injection evidence is limited to delivery.

## Offline metric review

```bash
python -m experiments.review_metrics \
  --output-dir results/fulfillment/metric_review_new
```

This command blocks network connections. It reconciles 30 saved baseline traces, checks
the expected metrics for 10 saved fault traces, verifies independent accounting fixtures,
and replays all 30 saved baseline responses. See [metric definitions](docs/phase1-metrics.md).
Unknown usage, missing action evidence, and incomplete calls stay explicit. The scripted
fault results validate measurement behavior; they are not live-model failure rates.

## Deterministic tools

Read-only tools:
- `get_order_context`
- `get_inventory_inputs`
- `get_pricing_inputs`
- `get_shipping_inputs`

State-changing tools used by the Executor:
- `reserve_inventory`
- `create_shipment`
- `update_order_status`

`dataset.json` is never mutated. Each run creates a new `FulfillmentState`.

## Offline recovery comparison

Run the offline comparison matrix (clean controls plus every default fault under
all six modes by default) without API credits:

```bash
python -m experiments.compare_recovery --output-dir /tmp/recovery-review
```

Use the paired live runner with `--scripted` for an end-to-end development
matrix that can be processed by the same analyzer as live results:

```bash
python -m experiments.run_live_fault_recovery --scripted \
  --repetitions 1 --output-dir results/fulfillment/phase2_smoke_new
python -m experiments.analyze_live_fault_recovery results/fulfillment/phase2_smoke_new
```

The simple offline comparison directory contains `results.json` and all trace files, including
propagation, discarded-call accounting, verification costs, and retry costs.
Scripted outcomes validate the recovery harness; they should not be interpreted 
as live-model recovery rate.
