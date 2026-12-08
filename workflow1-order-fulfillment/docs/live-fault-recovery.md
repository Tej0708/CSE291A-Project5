# Workflow 1 live fault/recovery experiments

This file and `run_live_fault_recovery.py` were added for **Workflow 1 (fulfillment)** only.

## 1. Set up

Use Python 3.10 or newer. From the repository root, create or activate the shared virtual environment:

```bash
python3 -m venv .venv  # only if you do not already have one
source .venv/bin/activate
cp -n .env.example .env  # preserve an existing .env
pip install -r workflow1-order-fulfillment/requirements.txt
cd workflow1-order-fulfillment
```

Put your authorized TritonAI/OpenAI-compatible API credentials in the repository-root `.env`. Never commit `.env`. The default gateway/model are configured in `core/config.py`. Do not paste API keys into command-line arguments.

## 2. Run the offline smoke test first (no API calls)

```bash
python -m experiments.run_live_fault_recovery --scripted \
  --fault-id F-FUL-01 --output-dir results/fulfillment/fault_smoke_01
```

This runs 12 trials (one clean/fault pair for each of six modes) using deterministic scripted responses. It confirms the experiment plumbing, **not LLM robustness**. Choose a NEW output directory every time.

## 3. Run a small LIVE pilot

```bash
python -m experiments.run_live_fault_recovery \
  --fault-id F-FUL-01 --fault-id F-FUL-05 \
  --max-api-calls 200 --max-cost-usd 0.10 \
  --output-dir results/fulfillment/live_fault_pilot_01
```

This executes paired clean/fault controls for every selected fault under all six modes by default; repeat `--mode` to select a subset. No mocked model is used. `F-FUL-05` may be an adversarial case; consult the manifest. This specific pilot schedules 24 trials. API calls and estimated cost are conservatively guarded, **not guaranteed actual provider charges**. The tool checks TritonAI key budget and currently published rates prior to a live run; other gateways are not supported by the built-in price checker.

## 4. Full declared matrix (estimate API budget first)

```bash
python -m experiments.run_live_fault_recovery \
  --repetitions 1 --max-api-calls 1200 --max-cost-usd 1.00 \
  --output-dir results/fulfillment/live_fault_matrix_01
```

With ten default faults and six modes, the full matrix has **120 trials** (60 matched pairs) per repetition, with each clean paired to the same order/mode/fault ID. Shared live API cap applies to all trials. Different modes can require different call counts due to retries/restarts. For three repetitions there are 360 trials; choose the live global cap after a pilot. The scripted matrix consumes no API credits. The runner stops when infrastructure errors, global cost/call guards, or unexpected metric errors occur; it does **not** silently replace results. The `completion.json` file records the unfinished count.

A per-trial model/tool limit (`BudgetExceeded`) ends that trial as a failure
and execution continues with the next scheduled slot. With a passing clean
control and activated fault, that failure stays in the comparison denominator.
This captures whether a recovery policy can finish within the declared budget.
The manifest records `per_trial_budget_policy=record_failure_and_continue`;
older experiments retain their original stop-and-exclude eligibility rules.

## Outputs

For separate evaluation inputs, see [Workflow 1 evaluation](fulfillment-evaluation.md).
Use `--dataset` and `--faults-file` together to select its cases and fault schedules.

- `manifest.json`: settings/code/dataset hashes, default fault definitions, trial schedule, model and budgets (no key)
- `plan.jsonl`: all scheduled slots, including those not attempted
- `trials.jsonl`: full per-trial results, trace paths, propagation metrics and the 17 recovery fields
- `trials.csv`: flat summary including activation, affected/corrupted stages, unauthorized actions, wasted work, tokens and latency
- `paired.csv`: matched clean–fault differences; includes all completed and partial pairs
- `summary.json`: eligible denominators and success counts by fault class/mode
- `traces/`: raw events, prompts, artifacts and dependencies
- `spend.json`: local estimate and provider-reported usage (live mode)
- `completion.json`: attempted vs planned count, reason stopped

## Interpretation / limitations

1. `fault_activated` **must be true** and the paired clean run must fully pass before entering eligible fault comparisons. Final correctness and success conditional on actual recovery attempts are distinct. Activation or exposure alone does not prove a malicious instruction was consumed; review adversarial outcomes separately.
2. New experiments default to `--notification-protocol stage_boundary_v1`. Every policy receives the injected fault's identity after the affected agent produces a candidate or fails, after the initial context read succeeds or fails, or when a mutating action fails. For an agent-input fault, that agent runs before disclosure, but downstream agents have not run. The receipt exposes identity only, never the original or replacement value. This assumes perfect fault identification, not practical detection.
3. `full_restart` and selective recovery act immediately on this notification, even if the candidate happens to be correct. Clean runs and unapplied faults do not trigger recovery; non-retryable errors still block retries. `always_verify` retains its deterministic reference checks and their costs, and rejects an oracle-identified candidate even when those checks would pass. It retries locally but does not restore or retry a failed mutating action. State-machine modes check action authorization and lifecycle constraints before dispatch; enforcement alone logs the notification without performing recovery.
4. The standard ten fault templates include accidental and adversarial cases; report these groups separately. `affected_stages` records dependency reach; `corrupted_stages` records observed incorrect values. Neither alone establishes causation.
5. Workflow acts on local copies of synthetic fulfillment state; the experiment does not touch real external orders.
6. The default fault cases were used during development, so this runner is suitable for a **live pilot**, not an independent held-out evaluation without a separately prepared test set and compatible fault specifications.
7. The analyzer does not infer a full trial cost from missing token usage. `reported_total_tokens` is a lower-bound subtotal, while `total_tokens` is null whenever any call's usage is unknown.
8. `trials.jsonl` may contain raw model text and synthetic customer/order data. Treat it as potentially sensitive and avoid committing it without review.
9. A live value-fault schedule can fail configuration validation if the generated artifact already has the scheduled replacement value or lacks the scheduled path. The runner records the stop and preserves partial results. Do not silently change a fault or substitute a trial after seeing an outcome; review the trace and agree on a new frozen schedule if needed.

Use `--notification-protocol legacy_policy_boundaries` only to reproduce the
historical setup: full restart and selective recovery learn the fault after the
first pass, while always-verify checks locally. The Python API retains that
default for compatibility. Both experiment CLIs default to the shared protocol.
The manifest, trial rows and traces record the selected protocol. Rerun all
comparison arms together under the shared protocol; historical and new results
must not be pooled as matched comparisons.

Early disclosure limits downstream contamination. Keep delayed-notification
tests or traces as separate evidence of dependency invalidation and restoration
after contaminated writes. In the primary experiment, do not attribute a safety
improvement to the state machine when the oracle already interrupted execution
before a dangerous action reached the guard.

## Changed environments and irreversible effects

These runs use static reference records and isolated mutable simulation state.
The manifest records that scope and zero external actions. Restoring a snapshot
is valid within this simulation, but it does not demonstrate recovery of a real
shipment, payment, or externally shared inventory.

With concurrent external changes, recovery would need to revalidate resource
versions and retained outputs against current records, invalidate dependent work,
and avoid restoring over another actor's updates. External writes would need
stable operation IDs, idempotency or reconciliation before replay, and explicit
compensation when supported. An effect that cannot be undone must remain in the
trace and count as incomplete recovery or require intervention. These external
mechanisms are design requirements for an extension, not implemented capabilities
or evaluation claims of this workflow.


## Analysis and comparison

```bash
python -m experiments.analyze_live_fault_recovery results/fulfillment/live_fault_matrix_01
```

Start with `analysis/summary.md`. The analyzer uses the declared mode subset,
checks the schedule, traces and exported counts, and separates accidental and
adversarial results. `matched_policy_comparisons.csv` compares policies only on
the common eligible case/fault/repetition keys (including unsuccessful task
outcomes) with the same notification protocol; it reports the comparison
denominator and protocol exclusions. The analyzer also checks notification
receipts against the declared protocol and injected root in each trace. Phase 1
results remain readable without fabricated Phase 2 fields. See
[Phase 2 metrics](phase2_metrics.md) for retention, enforcement and overhead
definitions. A nonzero analyzer exit code indicates integrity errors; review
warnings separately (scripted inference intentionally lacks token usage).
