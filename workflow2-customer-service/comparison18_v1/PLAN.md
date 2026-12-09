# Minimal matched comparison: 18 planned runs

Status: PREPARED, NOT EXECUTED. No Triton/provider calls or new experimental
results were produced during preparation. Live execution requires separate
authorization; the current task authorizes offline preparation and tests only.

## Fixed design

| Setting | Value |
| --- | --- |
| Cases | BASE-0011 and BASE-0016, development split |
| Conditions | NONE, HELPER_CORRUPTION, QA_CORRUPTION |
| Policies | oracle_full_restart, oracle_always_verify, oracle_selective_recovery |
| Repetitions | One per tuple; 2 x 3 x 3 = 18 slots |
| Order | Frozen seeded shuffle, seed 42; see schedule.csv |
| Notification | stage_boundary_v2 for all three policies |
| Model | api-glm-5.3-flash, temperature 0.0 |
| Endpoint | https://tritonai-api.ucsd.edu/v1 |
| Transport | 120-second timeout, zero SDK retries |
| Per-run limits | 40 model calls, 40 business tool calls, 40 verifications; original 4-iteration budget |
| Project limit | At most 150 provider requests across the entire schedule |
| Price / USD estimate | Unknown; no verified pricing or USD ceiling configured |

The cases are the first two development cases in base-ID order whose expected
issues include both billing and technical routes. Selection uses the existing
taxonomy, not observed success. BASE-0011 covers duplicate charges and installation;
BASE-0016 covers refund status and password reset. Both have been used in earlier
development experiments: this is a small development comparison, not held-out
evaluation or a representative population estimate. Expected issues are used for
selection/evaluation, not passed to agents as answers.

The model and endpoint are copied from the earlier saved pilot configuration.
Their current availability and account access have not been checked. Preparation
does not read credentials, load .env, instantiate a provider client, or probe
the endpoint. No API key is stored in this directory.

`manifest.json` freezes the 18 slots, fault configurations, source/data hashes,
model configuration and budgets. `preflight.json` records local validation only.
`schedule.csv` is a readable view of the same order, not an execution receipt.

## Limits and interpretation

18 workflow runs are not 18 API calls. Under the expected two-issue route, the
current control flow suggests roughly 84 model calls total; actual classification,
QA choices and failures can change this. The per-run limits allow a theoretical
720 model dispatches, but the stricter global cap stops at 150 provider requests.
The cap does not guarantee that all 18 slots will complete and is not a dollar
limit. Keep failures, partial runs and unstarted slots; do not automatically
increase the cap, resume, replace cases, or replay failed requests.

This comparison uses the same stage-boundary protocol for all three policies.
It measures oracle-assisted recovery, not automatic fault detection. Early
notification can prevent downstream contamination; the existing delayed-protocol
trace in PHASE2_PROGRESS.md separately demonstrates restoring shared state.
Do not merge new measurements with the old 400-run table or claim model-cost
savings from those deterministic results. One repetition supports descriptive
case comparisons, not stable speedup or generalization claims.

## Safe local check

From `workflow2-customer-service`, this command only reads local files:

```sh
python workflow2_comparison.py preflight --manifest comparison18_v1/manifest.json
```

If source or data hashes changed, prepare a new manifest in a new directory.
Do not modify the saved manifest merely to make validation pass. To reproduce
this plan offline, use a new output path:

```sh
python workflow2_comparison.py prepare --backend openai \
  --model api-glm-5.3-flash --base-url https://tritonai-api.ucsd.edu/v1 \
  --request-limit 150 --base-case BASE-0011 --base-case BASE-0016 \
  --scenario NONE --scenario HELPER_CORRUPTION --scenario QA_CORRUPTION \
  --policy oracle_full_restart --policy oracle_always_verify \
  --policy oracle_selective_recovery --repetitions 1 --seed 42 \
  --output /tmp/comparison18-reproduced.json
```

## Later execution and review

After separate authorization, an operator can execute the frozen plan in a new
output directory. Model-backed execution requires the explicit
`--allow-provider-calls` flag; omitting it refuses execution before credential
loading or output creation. That flag is a software guard, not authorization
to spend on behalf of the user. No live execution command was run for this task.

After execution, use the existing `analyze` command on the new run directory.
Review the exported final answers against each customer request and authoritative
records, then import a separately completed review file. Keep UNREVIEWED and
UNCERTAIN explicit; successful execution is not proof of a correct answer.
The final table should report correctness, activation, failed/incomplete slots,
model/tool/verification counts, tokens, latency and recorded recovery work.
Report monetary cost only if pricing can be verified.

The unrelated legacy Phase 1 continuation hash mismatch remains documented in
PHASE2_VERIFICATION.md. No historical evidence or labels were changed to bypass it.

## Preparation validation

26 targeted unit tests passed across `test_comparison_preparation`,
`test_workflow2_comparison`, `test_phase2_verification`, and `test_phase2`.
Preparation and preflight were performed with socket connections, credential
loading and provider-client creation patched to fail. The saved local preflight
passed with 18 planned slots and zero provider calls. Unit-test workflow
executions used scripted clients and temporary directories, not live providers
or new experiment results. Existing result directories were unchanged.
