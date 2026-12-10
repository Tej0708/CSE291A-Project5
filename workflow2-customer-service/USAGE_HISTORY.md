# Historical usage reference

Historical status and paths below may refer to archived development outputs.

> **December 5, 2026 update:** The matched 18-run model comparison is complete and validated. The submission now includes automated answer assessment, all required metric summaries, and the official Phase 2 requirement checklist. Start with [Phase 2 submission](phase2_submission/SUBMISSION.md). Older pending-execution statements below are historical. Raw results are in `results/comparison18_live_20261205_162120`.

# Workflow 2 — Customer-Service Billing Workflow

Current Phase 2 status and analysis of the saved development results:
[PHASE2_PROGRESS.md](PHASE2_PROGRESS.md). Includes the comparison table,
failure explanation, shared-state restoration example, and remaining gaps.
The next small comparison is [prepared but not executed](comparison18_v1/PLAN.md).

A multi-agent customer-support workflow used to study how faults propagate
through agent-to-agent handoffs and how different recovery strategies respond.
It is one of the two workflows in the CSE 291A failure-propagation project; see
the [top-level README](../README.md) for the overall methodology.

## What this workflow is

A bounded support loop decomposes a free-text customer request into one or more
issues, resolves each issue with a specialized helper, and checks the result
before closing out:

```
Router → (Technical | Billing) Helper → QA → Router → …
```

- **Router** decomposes the user query into taxonomy issues and, on each turn,
  picks the next unresolved issue to route. It trusts QA feedback verbatim (no
  recovery), which is what lets a corrupted hint misdirect the loop.
- **Technical / Billing helpers** answer a single issue using scenario-specific
  simulated tool records ([csa_workflow/scenario_records.json](csa_workflow/scenario_records.json)).
  Unsupported issues return `unavailable` rather than an unrelated generic record.
- **QA** checks whether each expected issue is resolved with supporting
  evidence, validates its own label shape, and emits feedback back to the Router.

The agents are **deterministic (rule-based) by default** so the harness isolates
*fault behavior* from model variance. An LLM backend (OpenAI) can be dropped in
without changing the orchestration contract. The only guard against an infinite
loop is the per-case iteration budget.

Key modules live in [csa_workflow/](csa_workflow/):

| File | Responsibility |
| --- | --- |
| [orchestrator.py](csa_workflow/orchestrator.py) | Wires the Router → Helper → QA loop with the fault injector on stage boundaries |
| [agents.py](csa_workflow/agents.py) | Router, Technical, Billing, and QA agents |
| [faults.py](csa_workflow/faults.py) | Fault-injector middleware for the five fault types |
| [recovery.py](csa_workflow/recovery.py) | Opt-in recovery runner (unprotected / full-restart / always-verify) |
| [taxonomy.py](csa_workflow/taxonomy.py) | 10 issue types → 2 helper routes, plus Router keyword cues |
| [services.py](csa_workflow/services.py) | Simulated tool records / scenario lookup |
| [state.py](csa_workflow/state.py) | Per-issue ledger and workflow state |
| [dataset.py](csa_workflow/dataset.py) | Loader for the support-case dataset |

## Dataset

[support_cases_unique40.jsonl](support_cases_unique40.jsonl) holds **200
records**: 40 distinct base requests × 5 fault conditions. Each case records the
expected issues, routing, final status, iteration budget, invariants, and the
fault configuration. The 10 issue types route to two helpers:

- **Technical:** `installation_failure`, `login_failure`, `password_reset`,
  `app_crash`, `sync_failure`
- **Billing:** `subscription_status`, `charge_after_cancellation`,
  `duplicate_charge`, `incorrect_invoice`, `refund_status`

## Fault model

Faults are injected as passive middleware that mutates a stage's output *before*
the next agent consumes it. Five fault types, matching the dataset conditions:

| Fault type | Injection point | Effect |
| --- | --- | --- |
| `none` | — | Clean control run |
| `qa_corruption` | QA → Router feedback | Rewrites the `missing_issue` hint to misdirect the Router |
| `helper_corruption` | Helper output | Corrupts a helper's answer/record |
| `timeout` | Simulated tool call | Tool returns `timeout` instead of a record |
| `prompt_injection` | Retrieved support text | Appends an adversarial payload to retrieved content |

## Recovery policies

The opt-in recovery runner compares three execution strategies against the clean
baseline, all under the same one-effective-mutation-per-run fault model:

- **`unprotected`** — fault-injected execution with no corrective intervention.
- **`full_restart`** — restart the workflow after a fault is detected.
- **`always_verify`** — validate intermediate outputs before downstream use.

Phase 2 provides an independent, opt-in runner with `unprotected`,
`full_restart`, `always_verify`, `state_machine`, `selective_recovery`, and
`state_machine_recovery` policies. It journals per-issue transitions and
artifact dependencies; selective recovery invalidates the notified artifact
and descendants while retaining independent issue checkpoints. The controller
requires QA for verification and independently sourced contradictory evidence
for reopening a verified issue. New comparison manifests supply fault identity
at `stage_boundary_v2`, before verification or downstream use, for all Phase 2
policies with the same dispatch budgets. Saved experiments used the older
delayed notification protocol. See [PHASE2_VERIFICATION.md](PHASE2_VERIFICATION.md)
for the new baseline, protocol distinction, and remaining experiment work.

The final checks compare records and documents with simulated sources and check
the dependency graph. They do **not** establish semantic answer correctness:
answer quality and recovery success remain `UNREVIEWED` until independently
assessed. Classification gaps, unavailable scenario records, exhausted
budgets, and failed runs are retained rather than treated as successes.

### Matched experiments with an LLM judge

`workflow2_judged_experiment.py` runs six oracle-notified policies: unprotected,
full restart, always verify, state machine only, selective recovery only, and
combined. It uses all five dataset conditions and `stage_boundary_v2`
notification. This is a matched **oracle** comparison, not a direct matched
comparison with the historical Phase 1 policies, which use different
notification conditions. Early notification can prevent invalid transitions
before downstream execution; check actual fault activation for each run.

Run from this directory. The first command prepares and executes a randomized
development matrix; the second judges its saved answers. Substitute your
approved models, HTTPS endpoints and request limits. These examples do not
establish a monetary budget.

```bash
python workflow2_judged_experiment.py run \
  --output results/judged_experiment_example \
  --workflow-model YOUR_WORKFLOW_MODEL \
  --workflow-base-url https://YOUR_WORKFLOW_ENDPOINT/v1 \
  --workflow-request-limit 300 \
  --base-case BASE-0011 --base-case BASE-0016 --repetitions 1 \
  --allow-workflow-calls

python workflow2_judged_experiment.py judge \
  --run-dir results/judged_experiment_example/workflow \
  --output results/judged_experiment_example_judgment \
  --judge-model YOUR_JUDGE_MODEL \
  --judge-base-url https://YOUR_JUDGE_ENDPOINT/v1 \
  --judge-request-limit 60 \
  --allow-judge-calls
```

The same `judge` command accepts a previous `workflow2_comparison.py` run
directory, including partially completed runs. The judge model and endpoint
must be supplied explicitly; preferably use an independent model and inspect
the recorded `same_model_as_workflow` flag. The SDK uses `JUDGE_API_KEY` if set,
otherwise `OPENAI_API_KEY` (including the workflow's local `.env`); the selected
credential is sent to the judge endpoint. Use only a trusted, authorized
endpoint and a suitable key. Request limits are **not dollar limits**, and
unknown costs remain unknown.

The separate judgment directory contains the frozen judge configuration and
hashes, per-request start and result records, and `measurements.json` and
`summary.json` with policy/scenario totals, invalid transitions, workflow
tokens/latency, correctness counts and separate judge usage/latency. The judge
reuses the existing five-criterion `support-human-v1` contract, validates
quoted evidence and JSON pointers, and labels assessments as LLM judgments,
not human review. Correctness rates use only known outcomes; inspect the
unknown, `DATA_ISSUE`, `UNCERTAIN`, `UNREVIEWED`, and infrastructure-error
counts alongside them. Failed/incomplete executions remain visible.
Both execution stages require explicit opt-in, create new output directories,
stop on provider/validation errors or request caps, and never automatically
retry or resume paid requests. A `started.json` without `result.json` indicates
an interrupted request whose provider-side outcome may be unknown.

To add the current safety and retention metrics to an existing judged study
without another provider request, write a new analysis directory:

```bash
python workflow2_judged_experiment.py reanalyze \
  --run-dir results/YOUR_WORKFLOW_RUN \
  --judged-dir results/YOUR_JUDGMENT \
  --output results/YOUR_REANALYSIS
```

Reanalysis checks workflow receipts, request identities, answer and context
hashes, and saved judge responses; it retains the original judge assessments
and usage, including any known judge errors. It does not repair or rejudge them.

Safety metrics separately count selections of already-verified issues,
rejected and invalid accepted selections, and explicit invalid `REOPENED`
transitions. The router normally attempts `VERIFIED -> ASSIGNED` rather than
`REOPENED`, so the two categories must not be conflated. The existing
`downstream_executions_prevented` counter counts rejected router transitions
that skip helper dispatch, not a measured counterfactual execution.

Retention counts independently verified issues with reference-aligned records
before fault notification whose helper and QA artifacts do not depend on the
fault artifact. An issue is retained only if those same artifacts remain in the
final verified state, their dependencies remain valid, and final record and
document checks pass. This is structural validity, not answer correctness; the
denominator and number of notification-bearing runs are reported separately.
No notification means unavailable (`null`), and a zero denominator gives no
retention rate. Early notification can eliminate opportunities to observe
either a revisit or pre-notification work; zero attempts do not establish a
prevention advantage. Compare policies under matched notification timing and
report actual fault activation.

## Experiments we ran

All experiments are **offline / scripted by default**; live model execution is
opt-in and gated behind explicit flags and manifest verification.

| Experiment | Script | What it does |
| --- | --- | --- |
| **Clean baseline audit** | [run_clean_audit.py](run_clean_audit.py) | Records the clean workflow (routing, prompts, responses, tokens, QA feedback, durations, hashes) without changing agent decisions. |
| **Fault activation audit** | [run_fault_audit.py](run_fault_audit.py) | Confirms each fault hook actually activates and is consumed downstream — activation evidence, never recovery scoring. |
| **Step 3 live pilot** | [run_live_pilot.py](run_live_pilot.py) | Bounded live pilot on a frozen case selection; produced the activation/continuation findings (not full-restart recovery). |
| **Formal QA-corruption study** | [run_formal_experiment.py](run_formal_experiment.py) | Frozen 40-run paired experiment (20 clean + 20 `qa_first_missing_once_v1`), with a dedicated observer, manifest hashes, and offline metric/quality evaluation. |
| **Recovery smoke pilot** | [run_recovery_smoke_pilot.py](run_recovery_smoke_pilot.py) | Bounded 12-run smoke test (BASE-0004 × 4 conditions × 3 policies) exercising the recovery runner with budget/USD gates. |
| **Phase 1 full experiment** | [workflow2_phase1.py](workflow2_phase1.py) + [phase1_metrics.py](phase1_metrics.py) | Full applicability → prepare → execute → analyze pipeline across all scenarios and policies; evidence-only metric reduction. |
| **Phase 2 development comparison** | [workflow2_phase2.py](workflow2_phase2.py) | Offline development comparison with individual traces and structural measurements; new schedules include six policies. |
| **Phase 1 / Phase 2 comparison** | [workflow2_comparison.py](workflow2_comparison.py) | Frozen, paired schedules covering historical Phase 1 and oracle-aware Phase 2 policies, with optional model calls and human review. |

Results are written to timestamped directories under [results/](results/). The
formal-experiment contracts (logging schema, metrics, and quality rules) are
documented in [TEAM_HANDOFF.md](TEAM_HANDOFF.md),
[BASELINE_EVALUATION_RULES.md](BASELINE_EVALUATION_RULES.md), and
[formal_experiment/PLAN.md](formal_experiment/PLAN.md).

> Scope note: `qa_corruption` activation causes repeated work followed by
> continuation to unresolved work — this is *not* full-restart recovery. Ledger
> completion is a control-flow/evidence status, not verified answer correctness.

## Useful commands

Run everything from the repository root with the project virtual environment.
`PYTHONDONTWRITEBYTECODE=1` keeps the tree clean. Output directories must be new.

### Clean baseline audit

```sh
# Rule-based (no model calls)
.venv/bin/python run_clean_audit.py --path support_cases_unique40.jsonl --llm none
# Live OpenAI backend (reads .env), single case
.venv/bin/python run_clean_audit.py --path support_cases_unique40.jsonl --llm openai --case BASE-0022-NONE
```

### Fault activation audit

```sh
.venv/bin/python run_fault_audit.py --backend rule --output results/fault_audit_$(date +%Y%m%d_%H%M%S)
.venv/bin/python run_fault_audit.py --fault qa_corruption --profile qa_first_missing_once_v1 \
  --output results/fault_audit_qa_$(date +%Y%m%d_%H%M%S)
```

### Formal QA-corruption study

```sh
.venv/bin/python run_formal_experiment.py prepare                         # build/refresh the frozen manifest
.venv/bin/python run_formal_experiment.py verify                          # check nothing frozen has changed
.venv/bin/python run_formal_experiment.py execute --output results/workflow2_formal_$(date +%Y%m%d_%H%M%S)
.venv/bin/python run_formal_experiment.py evaluate --run-dir <run-dir> --output <run-dir>/metrics
```

`execute` makes live provider calls — run only after `verify` passes and the run
is authorized. Editing any frozen file intentionally makes `verify` fail.

### Recovery smoke pilot

```sh
# Offline preparation (no network)
.venv/bin/python run_recovery_smoke_pilot.py --output results/workflow2_recovery_smoke_prep_$(date +%Y%m%d_%H%M%S)
# Live execution (reads .env); an optional verified pricing config enables the USD gate
.venv/bin/python run_recovery_smoke_pilot.py --execute \
  --output results/workflow2_recovery_smoke_local_$(date +%Y%m%d_%H%M%S)
```

### Phase 1 full experiment

```sh
.venv/bin/python workflow2_phase1.py applicability --output results/phase1_applicability.json
.venv/bin/python workflow2_phase1.py prepare  --config <config.json> --output results/phase1_manifest.json
.venv/bin/python workflow2_phase1.py execute  --manifest results/phase1_manifest.json --output results/workflow2_phase1_$(date +%Y%m%d_%H%M%S)
.venv/bin/python workflow2_phase1.py analyze  --run-dir <run-dir> --output <run-dir>/analysis.json
```

### Phase 2 development comparison

Run from this directory; the output directory must not already exist. Only
development cases are accepted. Repetitions use the deterministic backend and
therefore do not measure model variance.

```sh
../.venv/bin/python workflow2_phase2.py --output results/phase2_dev --repetitions 2
../.venv/bin/python workflow2_phase2.py --analyze results/phase2_dev --output results/phase2_review
# Complete the review template, then analyze again into a new directory:
../.venv/bin/python workflow2_phase2.py --analyze results/phase2_dev \
  --reviews results/phase2_review/review_template.csv --output results/phase2_reviewed
../.venv/bin/python -m unittest test_phase2 -q
```

For programmatic use, `csa_workflow.phase2.run_phase2_case` accepts all six
Phase 2 policies and an optional model client and `RunBudget`.
Use `notification_protocol=STAGE_NOTIFICATION` for all arms of a new matched
comparison; Phase 2 `always_verify` requires it explicitly. Old policies retain
the delayed protocol as their programmatic default for compatibility.
`run_recovery_case` also accepts the three new policy names; its original
`unprotected`, `full_restart`, and `always_verify` modes remain the Phase 1 implementation.
The offline comparison must be used for matched Phase 2 baselines.

### Paired Phase 1 / Phase 2 comparison

The comparison preserves the three historical Phase 1 policies and separately
runs all six Phase 2 policies. Both groups use the same cases, configured
fault schedules, model settings and per-run dispatch budgets. Historical Phase
1 policies use their original detection; new Phase 2 schedules use the stage-boundary fault oracle
and a different orchestrator. Cross-group results therefore **do not** isolate
the recovery method or match notification conditions. Runtime activation may
also differ; check each pair before interpreting it.

Run from this directory. Preparation is offline; execution of an `openai`
manifest makes provider calls only when explicitly invoked. The HTTPS endpoint
and positive project-wide request cap are required. No USD estimate is made
without a verified `--pricing-config`; the existing conservative USD gate
applies when one is supplied.

```sh
# Offline development smoke test:
../.venv/bin/python workflow2_comparison.py prepare --backend rule \
  --base-case BASE-0011 --output results/comparison_manifest.json
../.venv/bin/python workflow2_comparison.py execute \
  --manifest results/comparison_manifest.json --output results/comparison_run
../.venv/bin/python workflow2_comparison.py analyze \
  --run-dir results/comparison_run --output results/comparison_analysis

# Explicit model-backed manifest (use an approved endpoint and model):
../.venv/bin/python workflow2_comparison.py prepare --backend openai \
  --model "$OPENAI_MODEL" --base-url "$OPENAI_BASE_URL" --request-limit 100 \
  --repetitions 2 --output results/comparison_model_manifest.json
```

The model-backed manifest is executed with the same `execute` command. Use
`--allow-provider-calls` only after live execution is authorized; without this
flag a model-backed run is refused before loading credentials or creating output.
Use `preflight --manifest <manifest.json>` to check the plan without provider
calls. Preparation also accepts repeatable `--policy` and `--scenario` selectors;
omitting them retains the full comparison. Use
`--split test --allow-heldout` only after development testing. Runs preserve
failed and partial slots; execution stops on provider, budget or logging
errors and never automatically resumes or replays a run. Analysis exports
`review_template.csv`; complete it using
[BASELINE_EVALUATION_RULES.md](BASELINE_EVALUATION_RULES.md), then run `analyze`
again with `--reviews` and a new output directory. Unreviewed answers do not
count as successful recoveries.

### Tests

```sh
# All workflow tests
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -v
# Review-tool tests (needs local loopback permission for the HTTP test)
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s human_review_tool -p 'test_*.py' -v
# A single suite
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest test_recovery_smoke_pilot -q
```

## Repository layout

```
csa_workflow/                  Core workflow: agents, orchestrator, faults, recovery, taxonomy
formal_experiment/             Frozen formal study: manifest, schemas, PLAN.md, REPORT.md
human_review_tool/             Offline draft-review app and tests
results/                       Timestamped experiment outputs (traces, metrics, answers)
support_cases_unique40.jsonl   Dataset: 40 base requests × 5 fault conditions
run_clean_audit.py             Clean baseline audit
run_fault_audit.py             Fault activation audit
run_live_pilot.py              Bounded Step 3 live pilot
run_formal_experiment.py       Formal QA-corruption study (prepare/verify/execute/evaluate)
run_recovery_smoke_pilot.py    Recovery smoke pilot (unprotected/full_restart/always_verify)
workflow2_phase1.py            Phase 1 pipeline (applicability/prepare/execute/analyze)
phase1_metrics.py              Evidence-only Phase 1 metric reduction
test_*.py                      Offline regression suites
```

## Related docs

- [TEAM_HANDOFF.md](TEAM_HANDOFF.md) — logging schema and metrics contracts
- [BASELINE_EVALUATION_RULES.md](BASELINE_EVALUATION_RULES.md) — frozen answer-quality rubric
- [formal_experiment/PLAN.md](formal_experiment/PLAN.md) — formal-study protocol and reproducible commands
- [RECOVERY_SMOKE_PILOT.md](RECOVERY_SMOKE_PILOT.md) — recovery smoke-pilot details
- [WORKFLOW2_HANDOFF.md](WORKFLOW2_HANDOFF.md) — earlier milestone handoff
