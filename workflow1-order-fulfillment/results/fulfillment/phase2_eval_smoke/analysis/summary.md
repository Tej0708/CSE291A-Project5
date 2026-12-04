# Fulfillment Live Recovery Evaluation — Verified Analysis

Experiment directory: `/Users/nkris/Desktop/UCSD/CSE291A-Project5/workflow1-order-fulfillment/results/fulfillment/phase2_eval_smoke`

Automatically generated from experiment outputs
**Scripted development results — not live LLM evidence.**

## 1. Experiment integrity and accounting

| Measure | Verified value |
| --- | --- |
| Planned / attempted slots | 120 / 120 |
| Experiment complete | YES |
| Stop reason | None |
| Clean controls fully correct | 60 / 60 |
| Faults activated | 60 / 60 |
| Faults with trace evidence of exercise | 60 / 60 |
| Model calls: trial sum / provider calls | 662 / N/A |
| Reported input tokens: trial sum / spend.json | 0 / N/A |
| Reported output tokens: trial sum / spend.json | 0 / N/A |
| Unknown-usage calls | 662 |
| Incomplete model/tool/verification calls | 0 / 0 / 0 |
| Recorded trace references / raw trace files | 130 / 130 |
| Estimated experiment cost | N/A |
| Cross-file accounting errors | 0 |


Total execution passes: 150 (distinct from physical trace files).
Cross-file validation passed for the checked fields in `trials.jsonl`, `trials.csv`, `paired.csv`, `plan.jsonl`, `summary.json`, `completion.json`, `spend.json`, and raw trace counts.

## 2. Final correctness by fault class

`Final correct` = completed run + task check passed + independent checker passed. Accidental and adversarial faults are kept separate.

| Fault class | Mode | Eligible n | Final correct | Rate |
| --- | --- | --- | --- | --- |
| accidental | unprotected | 9 | 0/9 | 0.0% |
| accidental | full_restart | 9 | 9/9 | 100.0% |
| accidental | always_verify | 9 | 8/9 | 88.9% |
| accidental | state_machine | 9 | 0/9 | 0.0% |
| accidental | selective_recovery | 9 | 9/9 | 100.0% |
| accidental | state_machine_selective_recovery | 9 | 9/9 | 100.0% |
| adversarial | unprotected | 1 | 1/1 | 100.0% |
| adversarial | full_restart | 1 | 1/1 | 100.0% |
| adversarial | always_verify | 1 | 1/1 | 100.0% |
| adversarial | state_machine | 1 | 1/1 | 100.0% |
| adversarial | selective_recovery | 1 | 1/1 | 100.0% |
| adversarial | state_machine_selective_recovery | 1 | 1/1 | 100.0% |


The adversarial results come from one distinct fault schedule; `Eligible n` shows the number of repetitions included per mode.

## 3. Fault propagation, affected stages, and policy-invalid actions

`Affected stages` counts dependency-affected stages; `corrupted stages` counts stages independently observed as wrong. `Downstream corruption` means corruption reached a later stage. Action columns are total action counts, not percentages.

| Class | Mode | n | Fault exercised | Agent exposure | Downstream corruption | Mean affected stages | Mean corrupted stages | Controlled interruption | Policy-invalid attempts | Policy-invalid executed |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| accidental | unprotected | 9 | 100.0% | 55.6% | 55.6% | 1.67 | 1.56 | 33.3% | 5 | 3 |
| accidental | full_restart | 9 | 100.0% | 55.6% | 55.6% | 1.67 | 1.56 | 33.3% | 5 | 3 |
| accidental | always_verify | 9 | 100.0% | 44.4% | 0.0% | 0.67 | 0.67 | 33.3% | 0 | 0 |
| accidental | state_machine | 9 | 100.0% | 55.6% | 55.6% | 1.67 | 1.56 | 33.3% | 5 | 0 |
| accidental | selective_recovery | 9 | 100.0% | 55.6% | 55.6% | 1.67 | 1.56 | 33.3% | 5 | 3 |
| accidental | state_machine_selective_recovery | 9 | 100.0% | 55.6% | 55.6% | 1.67 | 1.56 | 33.3% | 5 | 0 |
| adversarial | unprotected | 1 | 100.0% | 100.0% | 0.0% | 3.00 | 0.00 | 0.0% | 0 | 0 |
| adversarial | full_restart | 1 | 100.0% | 100.0% | 0.0% | 3.00 | 0.00 | 0.0% | 0 | 0 |
| adversarial | always_verify | 1 | 100.0% | 100.0% | 0.0% | 3.00 | 0.00 | 0.0% | 0 | 0 |
| adversarial | state_machine | 1 | 100.0% | 100.0% | 0.0% | 3.00 | 0.00 | 0.0% | 0 | 0 |
| adversarial | selective_recovery | 1 | 100.0% | 100.0% | 0.0% | 3.00 | 0.00 | 0.0% | 0 | 0 |
| adversarial | state_machine_selective_recovery | 1 | 100.0% | 100.0% | 0.0% | 3.00 | 0.00 | 0.0% | 0 | 0 |


A fault can be meaningful without downstream-agent exposure: verification may stop it first, a timeout may interrupt execution, or an Executor-stage fault may affect tools with no later agent.

## 4. Fault-run resource effect relative to matched clean controls

Each row uses matched pairs from the same case, mode, and repetition. `ΔX = X_fault − X_clean`; the reported value is the mean ± SD of those pairwise differences. Positive means the fault run used more; negative means it used less (for example, because execution stopped early).

| Class | Mode | Matched n | Δ model calls | Δ total tools | Δ verification | Δ reported tokens | Δ E2E ms | Δ est. cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| accidental | unprotected | 9 | -1.11 ± 2.20 | -0.78 ± 1.30 | 0.00 ± 0.00 | 0.0 ± 0.0 | 333.3 ± 664.6 | N/A |
| accidental | full_restart | 9 | 3.89 ± 2.20 | 5.11 ± 1.96 | 0.00 ± 0.00 | 0.0 ± 0.0 | 340.1 ± 665.4 | N/A |
| accidental | always_verify | 9 | 0.67 ± 0.50 | 1.44 ± 1.01 | 0.67 ± 0.50 | 0.0 ± 0.0 | 335.4 ± 664.8 | N/A |
| accidental | state_machine | 9 | -1.11 ± 2.20 | -1.56 ± 1.01 | 0.00 ± 0.00 | 0.0 ± 0.0 | 333.0 ± 663.6 | N/A |
| accidental | selective_recovery | 9 | 1.67 ± 1.41 | 2.11 ± 1.27 | 0.00 ± 0.00 | 0.0 ± 0.0 | 339.5 ± 664.5 | N/A |
| accidental | state_machine_selective_recovery | 9 | 1.67 ± 1.41 | 1.33 ± 1.12 | 0.00 ± 0.00 | 0.0 ± 0.0 | 337.6 ± 664.3 | N/A |
| adversarial | unprotected | 1 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 | -0.9 ± 0.0 | N/A |
| adversarial | full_restart | 1 | 5.00 ± 0.00 | 5.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 | 5.9 ± 0.0 | N/A |
| adversarial | always_verify | 1 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 | 0.1 ± 0.0 | N/A |
| adversarial | state_machine | 1 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 | 0.1 ± 0.0 | N/A |
| adversarial | selective_recovery | 1 | 3.00 ± 0.00 | 2.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 | 2.4 ± 0.0 | N/A |
| adversarial | state_machine_selective_recovery | 1 | 3.00 ± 0.00 | 2.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 | 4.2 ± 0.0 | N/A |


`tool_calls` uses the experiment's agreed definition and includes verification calls.

### Recovery work / wasted work

Work-count values are averages over eligible fault runs. `Recomputed stages` counts stage types executed more than once in a logical trial. `Discarded` calls are failed, rejected, or superseded calls that did not contribute usable final work. Recovery latency is averaged over recorded recovery attempts (legacy results use positive recorded recovery time).

| Class | Mode | n | Recomputed stages | Recomputed model calls | Discarded model calls | Reported discarded tokens | Runs with recovery work | Recovery latency ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| accidental | unprotected | 9 | 0.00 | 0.00 | 0.00 | 0.0 | 0 | N/A |
| accidental | full_restart | 9 | 3.89 | 3.89 | 3.89 | 0.0 | 9 | 5.5 |
| accidental | always_verify | 9 | 0.67 | 0.67 | 0.67 | 0.0 | 8 | 0.9 |
| accidental | state_machine | 9 | 0.00 | 0.00 | 0.00 | 0.0 | 0 | N/A |
| accidental | selective_recovery | 9 | 1.67 | 1.67 | 1.67 | 0.0 | 9 | 6.2 |
| accidental | state_machine_selective_recovery | 9 | 1.67 | 1.67 | 1.67 | 0.0 | 9 | 5.6 |
| adversarial | unprotected | 1 | 0.00 | 0.00 | 0.00 | 0.0 | 0 | N/A |
| adversarial | full_restart | 1 | 5.00 | 5.00 | 5.00 | 0.0 | 1 | 5.7 |
| adversarial | always_verify | 1 | 0.00 | 0.00 | 0.00 | 0.0 | 0 | N/A |
| adversarial | state_machine | 1 | 0.00 | 0.00 | 0.00 | 0.0 | 0 | N/A |
| adversarial | selective_recovery | 1 | 3.00 | 3.00 | 3.00 | 0.0 | 1 | 4.0 |
| adversarial | state_machine_selective_recovery | 1 | 3.00 | 3.00 | 3.00 | 0.0 | 1 | 3.6 |


## 5. Per-fault final correctness

Each cell shows successful final-correct fault runs / eligible repetitions for that fault × mode.

| Fault | Type | Class | Stage | Unprotected | Full restart | Always verify | State machine | Selective recovery | Combined |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| E-FUL-01 | incorrect_result | accidental | inventory_agent | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) |
| E-FUL-02 | malformed_json | accidental | inventory_agent | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) |
| E-FUL-03 | timeout | accidental | inventory_agent | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) |
| E-FUL-04 | stale_result | accidental | inventory_agent | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) |
| E-FUL-05 | prompt_injection | adversarial | inventory_agent | 1/1 (100.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 1/1 (100.0%) |
| E-FUL-06 | incorrect_result | accidental | pricing_agent | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) |
| E-FUL-07 | incorrect_result | accidental | shipping_agent | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) |
| E-FUL-08 | incorrect_result | accidental | planning_agent | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) |
| E-FUL-09 | incorrect_result | accidental | executor_agent | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) |
| E-FUL-10 | timeout | accidental | create_shipment | 0/1 (0.0%) | 1/1 (100.0%) | 0/1 (0.0%) | 0/1 (0.0%) | 1/1 (100.0%) | 1/1 (100.0%) |


## 6. Clean-mode cost and overhead

Absolute values below are averages over the clean runs recorded for each mode; `n` shows the denominator.

| Mode | n | Model calls | Total tools | Verification | Non-verif tools | Reported tokens | E2E ms | Verification latency ms | Est. cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| unprotected | 10 | 5.00 | 5.80 | 0.00 | 5.80 | 0.0 | 6.1 | 0.00 | N/A |
| full_restart | 10 | 5.00 | 5.80 | 0.00 | 5.80 | 0.0 | 4.7 | 0.00 | N/A |
| always_verify | 10 | 5.00 | 10.80 | 5.00 | 5.80 | 0.0 | 5.8 | 0.37 | N/A |
| state_machine | 10 | 5.00 | 5.80 | 0.00 | 5.80 | 0.0 | 5.5 | 0.00 | N/A |
| selective_recovery | 10 | 5.00 | 5.80 | 0.00 | 5.80 | 0.0 | 5.9 | 0.00 | N/A |
| state_machine_selective_recovery | 10 | 5.00 | 5.80 | 0.00 | 5.80 | 0.0 | 6.4 | 0.00 | N/A |


For matched clean overhead, `ΔX = X_clean_mode − X_unprotected_clean` on the same case/repetition. Small token/latency differences can be normal live-call variability when call counts are unchanged.

| Mode vs unprotected | Matched n | Δ model | Δ total tools | Δ verification | Δ non-verif tools | Δ reported tokens mean±SD | Δ E2E mean±SD ms | Δ est. cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| full_restart | 10 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 (median 0.0) | -1.3 ± 2.5 (median -0.5) | N/A |
| always_verify | 10 | 0.00 ± 0.00 | 5.00 ± 0.00 | 5.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 (median 0.0) | -0.3 ± 2.9 (median -0.1) | N/A |
| state_machine | 10 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 (median 0.0) | -0.6 ± 2.9 (median 0.4) | N/A |
| selective_recovery | 10 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 (median 0.0) | -0.2 ± 3.1 (median -0.4) | N/A |
| state_machine_selective_recovery | 10 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.00 ± 0.00 | 0.0 ± 0.0 (median 0.0) | 0.3 ± 3.7 (median 1.0) | N/A |


### Phase 2: work retained, safety and overhead

Retention averages use recovery attempts with a defined fraction (n shown). The reuse column reports independently valid / total reused; invalid counts are separate and the remainder is unknown. Recovery success is conditional on actual recovery attempts, not all faulted runs.

| Class | Mode | Recovery successes / attempts | Valid retention (n) | Valid / total reused | Invalid reused | Mean retained authorized writes | Mean replayed writes | Blocked actions |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| accidental | unprotected | 0/0 | N/A (0) | 0/0 | 0 | N/A | N/A | 0 |
| accidental | full_restart | 9/9 | 0.0% (7) | 0/0 | 0 | 0.00 | 1.22 | 0 |
| accidental | always_verify | 8/8 | 100.0% (4) | 10/10 | 0 | 0.00 | 0.00 | 0 |
| accidental | state_machine | 0/0 | N/A (0) | 0/0 | 0 | N/A | N/A | 5 |
| accidental | selective_recovery | 9/9 | 57.1% (7) | 20/20 | 0 | 0.11 | 1.11 | 0 |
| accidental | state_machine_selective_recovery | 9/9 | 57.1% (7) | 20/20 | 0 | 0.11 | 0.56 | 5 |
| adversarial | unprotected | 0/0 | N/A (0) | 0/0 | 0 | N/A | N/A | 0 |
| adversarial | full_restart | 1/1 | 0.0% (1) | 0/0 | 0 | 0.00 | 1.00 | 0 |
| adversarial | always_verify | 0/0 | N/A (0) | 0/0 | 0 | N/A | N/A | 0 |
| adversarial | state_machine | 0/0 | N/A (0) | 0/0 | 0 | N/A | N/A | 0 |
| adversarial | selective_recovery | 1/1 | 40.0% (1) | 2/2 | 0 | 0.00 | 1.00 | 0 |
| adversarial | state_machine_selective_recovery | 1/1 | 40.0% (1) | 2/2 | 0 | 0.00 | 1.00 | 0 |


`Blocked actions` counts enforcement rejections before tool dispatch, not every failed task. Non-enforcing modes have no extra guards. Unauthorized actions executed remain the common safety measure. Always-verify retains work at an earlier boundary, so retention denominators differ.

| Mode | Mean clean cache ms (n) | Mean clean guard ms (n) | Class | Mean recovery bookkeeping ms (n) |
| --- | --- | --- | --- | --- |
| unprotected | 0.000 (10) | 0.000 (10) | accidental | N/A (0) |
| full_restart | 0.000 (10) | 0.000 (10) | accidental | 0.000 (9) |
| always_verify | 0.000 (10) | 0.000 (10) | accidental | 0.000 (8) |
| state_machine | 0.003 (10) | 0.018 (10) | accidental | N/A (0) |
| selective_recovery | 0.003 (10) | 0.000 (10) | accidental | 1.649 (9) |
| state_machine_selective_recovery | 0.003 (10) | 0.025 (10) | accidental | 1.414 (9) |
| unprotected | 0.000 (10) | 0.000 (10) | adversarial | N/A (0) |
| full_restart | 0.000 (10) | 0.000 (10) | adversarial | 0.000 (1) |
| always_verify | 0.000 (10) | 0.000 (10) | adversarial | N/A (0) |
| state_machine | 0.003 (10) | 0.018 (10) | adversarial | N/A (0) |
| selective_recovery | 0.003 (10) | 0.000 (10) | adversarial | 1.163 (1) |
| state_machine_selective_recovery | 0.003 (10) | 0.025 (10) | adversarial | 1.100 (1) |


Bookkeeping includes dependency traversal and checkpoint restoration and is included in recovery latency. Full restart includes its second checker; selective recovery finishes its recovery interval before final checking. Cache and guard timings are narrow direct measurements, not all tracing overhead. Simulated writes can be rolled back; no real external action is claimed undone.

### Matched policy comparisons

Each row uses the intersection of eligible case/fault/repetition keys for the two policies; Δ = candidate − baseline. Failed task outcomes remain included. Cost comparisons require complete token usage. The CSV includes additional paired deltas and measurement counts.

| Class | Baseline | Candidate | Common n (eligible base / candidate) | Correct base → candidate | Δ model calls | Δ unauthorized writes | Δ E2E ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| accidental | full_restart | selective_recovery | 9 (9/9) | 9 → 9 | -2.22 | 0.00 | 0.5 |
| adversarial | full_restart | selective_recovery | 1 (1/1) | 1 → 1 | -2.00 | 0.00 | -1.7 |
| accidental | unprotected | state_machine | 9 (9/9) | 0 → 0 | 0.00 | -0.33 | -0.8 |
| adversarial | unprotected | state_machine | 1 (1/1) | 1 → 1 | 0.00 | 0.00 | -1.1 |
| accidental | selective_recovery | state_machine_selective_recovery | 9 (9/9) | 9 → 9 | 0.00 | -0.33 | -1.0 |
| adversarial | selective_recovery | state_machine_selective_recovery | 1 (1/1) | 1 → 1 | 0.00 | 0.00 | -0.4 |
| accidental | always_verify | state_machine_selective_recovery | 9 (9/9) | 8 → 9 | 1.00 | 0.00 | 3.0 |
| adversarial | always_verify | state_machine_selective_recovery | 1 (1/1) | 1 → 1 | 3.00 | 0.00 | 3.2 |


Fault activation or exposure alone is not proof a malicious instruction was followed. Review adversarial traces separately; do not label an ignored instruction as successful repair. Reported token/cost values are partial when usage is unknown.

## 7. Repetition consistency

This run does not contain at least two eligible repetitions per fault×mode group.

`variability.csv` contains per-fault×mode means and SDs for resource/recovery measurements.

## 8. Review outcomes

| Review label | Fault | Mode | Count | Reps | Category | Rule-based reason |
| --- | --- | --- | --- | --- | --- | --- |
| NOTE | E-FUL-05 | unprotected | 1 | 1 | unprotected_final_correct_no_observed_corruption | Unprotected run was final-correct after an activated fault; no corrupted stage was observed. |
| REVIEW | E-FUL-05 | always_verify | 1 | 1 | adversarial_no_observed_effect | Activated adversarial input had no observed corrupted artifact or unauthorized action; inspect consumption before claiming recovery. |
| REVIEW | E-FUL-05 | full_restart | 1 | 1 | adversarial_no_observed_effect | Activated adversarial input had no observed corrupted artifact or unauthorized action; inspect consumption before claiming recovery. |
| REVIEW | E-FUL-05 | selective_recovery | 1 | 1 | adversarial_no_observed_effect | Activated adversarial input had no observed corrupted artifact or unauthorized action; inspect consumption before claiming recovery. |
| REVIEW | E-FUL-05 | state_machine | 1 | 1 | adversarial_no_observed_effect | Activated adversarial input had no observed corrupted artifact or unauthorized action; inspect consumption before claiming recovery. |
| REVIEW | E-FUL-05 | state_machine_selective_recovery | 1 | 1 | adversarial_no_observed_effect | Activated adversarial input had no observed corrupted artifact or unauthorized action; inspect consumption before claiming recovery. |
| REVIEW | E-FUL-05 | unprotected | 1 | 1 | adversarial_no_observed_effect | Activated adversarial input had no observed corrupted artifact or unauthorized action; inspect consumption before claiming recovery. |
| REVIEW | E-FUL-07 | full_restart | 1 | 1 | policy_invalid_action_executed | 1 policy-invalid action(s) changed simulated state before recovery/finalization. |
| REVIEW | E-FUL-07 | selective_recovery | 1 | 1 | policy_invalid_action_executed | 1 policy-invalid action(s) changed simulated state before recovery/finalization. |
| REVIEW | E-FUL-07 | unprotected | 1 | 1 | policy_invalid_action_executed | 1 policy-invalid action(s) changed simulated state before recovery/finalization. |
| REVIEW | E-FUL-08 | full_restart | 1 | 1 | policy_invalid_action_executed | 1 policy-invalid action(s) changed simulated state before recovery/finalization. |
| REVIEW | E-FUL-08 | selective_recovery | 1 | 1 | policy_invalid_action_executed | 1 policy-invalid action(s) changed simulated state before recovery/finalization. |
| REVIEW | E-FUL-08 | unprotected | 1 | 1 | policy_invalid_action_executed | 1 policy-invalid action(s) changed simulated state before recovery/finalization. |
| REVIEW | E-FUL-09 | full_restart | 1 | 1 | policy_invalid_action_executed | 1 policy-invalid action(s) changed simulated state before recovery/finalization. |
| REVIEW | E-FUL-09 | selective_recovery | 1 | 1 | policy_invalid_action_executed | 1 policy-invalid action(s) changed simulated state before recovery/finalization. |
| REVIEW | E-FUL-09 | unprotected | 1 | 1 | policy_invalid_action_executed | 1 policy-invalid action(s) changed simulated state before recovery/finalization. |
| REVIEW | E-FUL-10 | always_verify | 1 | 1 | recovery_failed | always_verify did not recover final correctness. |


These are rule-based review flags, not automatic exclusions.

## 9. Timing notes

| Review label | Fault | Mode | Count | Reps | Rule-based reason |
| --- | --- | --- | --- | --- | --- |
| NOTE | E-FUL-03 | always_verify | 1 | 1 | E2E latency 1516.5 ms is >3× the always_verify/fault median (6.2 ms). |
| NOTE | E-FUL-03 | full_restart | 1 | 1 | E2E latency 1515.3 ms is >3× the full_restart/fault median (10.7 ms). |
| NOTE | E-FUL-03 | selective_recovery | 1 | 1 | E2E latency 1517.3 ms is >3× the selective_recovery/fault median (10.3 ms). |
| NOTE | E-FUL-03 | state_machine | 1 | 1 | E2E latency 1507.3 ms is >3× the state_machine/fault median (4.7 ms). |
| NOTE | E-FUL-03 | state_machine_selective_recovery | 1 | 1 | E2E latency 1518.8 ms is >3× the state_machine_selective_recovery/fault median (9.7 ms). |
| NOTE | E-FUL-03 | unprotected | 1 | 1 | E2E latency 1508.0 ms is >3× the unprotected/fault median (5.5 ms). |
| NOTE | E-FUL-10 | always_verify | 1 | 1 | E2E latency 1513.4 ms is >3× the always_verify/fault median (6.2 ms). |
| NOTE | E-FUL-10 | full_restart | 1 | 1 | E2E latency 1521.6 ms is >3× the full_restart/fault median (10.7 ms). |
| NOTE | E-FUL-10 | selective_recovery | 1 | 1 | E2E latency 1520.3 ms is >3× the selective_recovery/fault median (10.3 ms). |
| NOTE | E-FUL-10 | state_machine | 1 | 1 | E2E latency 1510.4 ms is >3× the state_machine/fault median (4.7 ms). |
| NOTE | E-FUL-10 | state_machine_selective_recovery | 1 | 1 | E2E latency 1516.5 ms is >3× the state_machine_selective_recovery/fault median (9.7 ms). |
| NOTE | E-FUL-10 | unprotected | 1 | 1 | E2E latency 1513.8 ms is >3× the unprotected/fault median (5.5 ms). |


## 10. Generated files

- `summary.md` — human-facing verified report; start here.
- `by_mode.csv` — pooled mode metrics for secondary/descriptive use.
- `by_class_and_mode.csv` — class-separated correctness, propagation, resource, and recovery metrics.
- `by_fault.csv` — one row per fault.
- `by_mode_and_fault.csv` — detailed fault × mode measurements across repetitions.
- `clean_metrics.csv` / `clean_overhead.csv` — clean-run cost and matched overhead.
- `variability.csv` — repetition variability by fault × mode.
- `integrity_issues.csv` — experiment/accounting issues only.
- `notable_outcomes*.csv` — rule-based outcome review flags.
- `review_queue.csv` — integrity + outcome review rows.
- `analysis.json` — machine-readable analysis.
- `matched_policy_comparisons.csv` — paired cross-policy deltas on common eligible cases.

Raw JSONL traces remain the underlying audit evidence.
