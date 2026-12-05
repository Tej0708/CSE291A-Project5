# Phase 2 verification baseline

Status: code and offline unit tests only. No new comparison experiment or model
API run has been performed for this change. Existing results remain unchanged.

## Minimal behavior

The Phase 2 runner now accepts `always_verify`. It reuses the Phase 1
`check_record`, `check_qa`, and metered `verify` functions:

- Check each helper's record against a fresh simulated source read before
  generating its answer or accepting resolution evidence.
- Check each QA feedback against the issue ledger before routing with it.
- Reject an artifact identified as faulty by the experiment's oracle, even if
  a structural check passes. This is supplied fault information, not a new
  automatic detector. The normal checks and reference reads are still counted.
- Retry the rejected stage once using a new artifact. A second rejection fails
  the run. Retry work consumes the original run's budgets; no budget is reset.
- Preserve a valid helper when only its QA feedback needs retrying.

State-machine enforcement is not enabled for this baseline. The original
Phase 1 `run_recovery_case(..., mode='always_verify')` remains unchanged.
Like Phase 1, the structural helper checker does not detect arbitrary prose or
retrieved-text errors. In an oracle run, a known-bad retrieved-text artifact is
rejected because of its supplied identity, not because the checker gained a
prompt-injection detector.

## Shared notification protocol

New development/comparison manifests use `stage_boundary_v2` for every Phase 2
policy. Fault identity is disclosed after the helper's injected record/document
candidate or the QA feedback candidate is produced, before verification or
downstream consumption. Notification occurs outside the injector callback so
the one-mutation-per-run state is committed before recovery can interrupt it.

Full restart then restarts; selective recovery invalidates/restores affected
artifacts; verification checks and retries the stage. Each policy receives the
same information at the same logical boundary. Different subsequent actions
and their measured costs are the policies' effects.

The old delayed protocol, `after_one_downstream_stage_when_possible`, is retained
as the programmatic default for the old policies. Phase 2 `always_verify`
requires explicit `stage_boundary_v2` to avoid silently mixing protocols:

```python
from csa_workflow.phase2 import STAGE_NOTIFICATION, run_phase2_case

result = run_phase2_case(
    case,
    mode='always_verify',
    notification_protocol=STAGE_NOTIFICATION,
)
```

The early boundary can prevent downstream contamination. It does not replace
the existing delayed-notification demonstrations of restoring corrupted shared
state. The saved example in `PHASE2_PROGRESS.md` remains that evidence.

## Preparing the next comparison

No new experiment is authorized by this implementation step. When experiments
are resumed, create a new manifest and output directory using the updated
comparison runner. It includes `oracle_always_verify`, `oracle_full_restart`,
and `oracle_selective_recovery` with the same notification protocol, configured
fault schedules, model settings, and dispatch budgets. Actual activation and
classification can differ and must still be checked per pair.

Results now record the notification protocol explicitly. Analysis compares the
recorded protocol IDs; the label `oracle` alone is insufficient. Old results
without that field are interpreted as the old delayed protocol. Historical
Phase 1 comparisons remain contextual, not matched recovery comparisons.

Rerun all arms used in the new comparison together under the new protocol;
do not append a new verification row to the old 400-run table. Existing frozen
manifests are not rewritten: source drift requires a fresh manifest. Final
answer correctness and semantic recovery still require independent review.

## Validation

All 20 Phase 2 and comparison unit tests pass, including 9 focused verification
tests. These use deterministic or scripted clients and temporary test outputs,
not new experiment results.

Full `python -m unittest discover -q` ran 76 tests: 75 passed and one existing
Phase 1 continuation test errored. The same error reproduces at the unchanged
parent revision `82f3a28`: `test_saved_counts_retry_archive_accounting_and_resume`
reports historical source drift for `csa_workflow/recovery.py`,
`run_recovery_smoke_pilot.py`, and `workflow2_phase1.py`. None of those files is
changed by this implementation. Frozen evidence and continuation manifests were
left intact rather than updating hashes to conceal the mismatch.
