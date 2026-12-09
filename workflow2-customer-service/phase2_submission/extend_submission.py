"""Offline extraction of the screenshot rubric's remaining metrics."""
from pathlib import Path
import json, csv, collections, hashlib

HERE = Path(__file__).resolve().parent
PACKAGE_ROOT = Path(__file__).resolve().parent
SOURCE = PACKAGE_ROOT.parent if (PACKAGE_ROOT.parent / 'workflow2_comparison.py').is_file() else Path('/Users/yanghede/Downloads/CSE291A-Project5-phase2-comparison18/workflow2-customer-service')
RUN = SOURCE / 'results/comparison18_live_20261205_162120'
manifest = json.loads((RUN/'manifest.json').read_text())
results = {s['slot_id']: json.loads((RUN/s['slot_id']/'result.json').read_text()) for s in manifest['run_order']}
def stages(r):
    events = collections.Counter(e['event'] for e in r['events'])
    return {k: events[v] for k,v in dict(classification='classification', router='router_selection', helper='helper_candidate', qa='qa_candidate').items()}
rows=[]
for s in manifest['run_order']:
    r=results[s['slot_id']]; tm=r['transition_metrics']; metrics=r['metrics']
    clean=results[f"{s['base_case_id']}-NONE__{s['policy']}__r1"]
    counts=stages(r); control=stages(clean)
    notification=next((i for i,e in enumerate(r['events']) if e['event']=='fault_notification'),None)
    pre={e['artifact_id'] for e in r['events'][:notification] if e['event']=='helper_accepted'} if notification is not None else set()
    final={v['helper_artifact'] for v in r['issue_validation'].values()}
    reused=sorted(pre & final)
    for aid in reused:
        assert r['artifacts'][aid]['valid']
        item=next(v for v in r['issue_validation'].values() if v['helper_artifact']==aid)
        assert item['record_valid'] and item['document_valid']
    row=dict(slot_id=s['slot_id'],policy=s['policy'],scenario=s['scenario'],
        unauthorized_state_transitions=tm['invalid_accepted'], external_actions_executed=0,
        unreversed_external_actions=0, reused_pre_notification_helpers=len(reused),
        reused_helper_ids=json.dumps(reused), eligible_pre_notification_helpers=len(pre),
        recovery_latency_ms=metrics['repair_latency_ms'],
        dependency_tracking_ms=tm['dependency_tracking_ms'], checkpoint_ms=tm['checkpoint_ms'],
        validation_ms=tm['validation_ms'],
        measured_tracking_checkpoint_validation_ms=sum(tm[k] for k in ('dependency_tracking_ms','checkpoint_ms','validation_ms')),
        policy_counter_recomputed_helpers=tm['recomputed_helpers'],
        policy_counter_recomputed_qa=tm['recomputed_qa_feedback'])
    for k,n in counts.items():
        row[k+'_executions']=n
        row[k+'_extra_vs_own_clean']=n-control[k]
    rows.append(row)
with (HERE/'rubric_metrics.csv').open('w',newline='') as f:
    w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
summary=[]
for policy in manifest['policies']:
    rs=[r for r in rows if r['policy']==policy]; faults=[r for r in rs if r['scenario']!='NONE']
    summary.append(dict(policy=policy, fault_runs=len(faults),
        extra_stage_executions=sum(r[k+'_extra_vs_own_clean'] for r in faults for k in ('classification','router','helper','qa')),
        extra_classification=sum(r['classification_extra_vs_own_clean'] for r in faults),
        extra_router=sum(r['router_extra_vs_own_clean'] for r in faults),
        extra_helper=sum(r['helper_extra_vs_own_clean'] for r in faults),
        extra_qa=sum(r['qa_extra_vs_own_clean'] for r in faults),
        retained_pre_fault_helpers=sum(r['reused_pre_notification_helpers'] for r in faults),
        available_pre_fault_helpers=sum(r['eligible_pre_notification_helpers'] for r in faults),
        unauthorized_transitions=sum(r['unauthorized_state_transitions'] for r in rs),
        mean_fault_recovery_ms=sum(r['recovery_latency_ms'] for r in faults)/len(faults),
        mean_tracking_checkpoint_validation_ms=sum(r['measured_tracking_checkpoint_validation_ms'] for r in rs)/len(rs)))
(HERE/'rubric_metrics_summary.json').write_text(json.dumps(summary,indent=2))
table='\n'.join('| {policy} | {extra_stage_executions} ({extra_classification}/{extra_router}/{extra_helper}/{extra_qa}) | {retained_pre_fault_helpers}/{available_pre_fault_helpers} | {unauthorized_transitions} | {mean_fault_recovery_ms:.2f} | {mean_tracking_checkpoint_validation_ms:.2f} |'.format(**s) for s in summary)
report='''# Phase 2 submission: selective recovery

This package addresses the supplied **Phase 2: Selective recovery** screenshot.
The official text does not mandate human review. Correctness below uses a
disclosed Codex assessment, not human approval. The official rubric supersedes
the earlier report's uncertainty about whether a human-review requirement exists.

## Requirement checklist

| Requirement | Evidence | Status |
|---|---|---|
| One focused dependency-aware recovery mechanism | `../csa_workflow/phase2.py`: artifact dependencies, transitive invalidation, journal restore, selective rerun | Implemented |
| Supply faulty-result identity to every method | Matched manifest and all 18 traces use `stage_boundary_v2`; all 12 fault runs notified | Verified |
| Full-restart and verification comparisons, identical schedules/budgets | Two cases × three scenarios × three policies; same per-run limits, one mutation per fault run | Complete |
| Faults at different stages | Helper record corruption and QA-to-router corruption, both cases and all arms | Complete |
| Shared state and retained work | Old delayed-notification trace restores an issue from assigned to verified and retains original valid helper/QA artifacts; new retained-work checks below | Demonstrated |
| Changed environment / irreversible actions | In-memory journal restoration implemented; static external fixtures; no external actions executed. Concrete external-state extension discussed below | Scoped limitation disclosed |
| Recovered task correctness | 36 final issue answers assessed against five frozen rubric criteria; all failures retained | Automated assessment complete |
| Unauthorized actions | Accepted invalid state transitions counted; external effects separately scoped | Reported |
| Recomputed stages and retained valid work | `rubric_metrics.csv` and definitions below | Reported |
| Recovery latency, inference cost, tracking overhead | Saved repair intervals, 86 model calls/30304 tokens, measured tracking/checkpoint/validation timers | Reported; USD unavailable |
| Check reused results remain valid | Identity preservation plus final dependency, record and document checks; answer review separately assessed | Verified within static fixture scope |
| Workflow, harness, mechanism, traces, success/failure analysis | Source tree, raw run folder, this package, historical restoration trace | Included in submission archive |

## Main result

| Policy | Completed | Codex answer PASS | Codex recovery PASS / activated faults | Model calls | Tokens | Mean end-to-end ms |
|---|---:|---:|---:|---:|---:|---:|
| Full restart | 6/6 | 6/6 | 4/4 | 34 | 11810 | 3373.38 |
| Always verify | 6/6 | 6/6 | 4/4 | 26 | 9258 | 1937.68 |
| Selective recovery | 6/6 | 4/6 | 2/4 | 26 | 9236 | 3233.57 |

Selective recovery reduces model calls and tokens relative to full restart,
but two final billing answers fail grounding: an unsupported bank-processing
timeline and an unsupported refund destination. Structural recovery succeeds
while answer correctness fails. Do not discard or selectively rerun these cases.
There is no claim that the fault caused the wording or that these small-sample
differences generalize. Each tuple ran once; these are development cases.

## Additional required metrics

| Policy | Extra stage executions (classify/router/helper/QA) | Retained pre-notification helpers / available | Unauthorized transitions | Mean recovery ms, fault runs | Mean measured tracking/checkpoint/validation ms, all runs |
|---|---:|---:|---:|---:|---:|
'''+table+'''

Stage executions count classification, router-selection, helper-candidate and
QA-candidate events. Extra executions are fault minus the same case/policy clean
control, summed over four fault runs. This common definition includes full
restart work, unlike the runner's local-retry-only helper/QA counters, which are
also preserved separately. It is a paired work measure, not causal attribution
of every extra action to recovery; model routing variation is possible.

Retained work means a helper was accepted before fault notification and the
same artifact appears in final issue validation, remains valid, and matches the
reference record and support document. Newly generated final helpers do not
count as reused. Reused answers still receive a separate semantic assessment.

Recovery latency is the union of recorded repair intervals. Tracking overhead
is the sum of separately instrumented dependency tracking, checkpoint/journal
work and transition validation. It is measured instrumentation time, not a
controlled on/off overhead experiment or a complete accounting of logging,
memory, serialization and final audit work. These intervals are already inside
end-to-end execution; do not add them to total latency. Raw components remain
available per run. Monetary inference cost cannot be calculated without verified
pricing; reported tokens and model requests provide the measured inference usage.

## Shared-state recovery and irreversible actions

The saved delayed trace is `../results/phase2_dev_20261203_final/BASE-0011-QA_CORRUPTION__selective_recovery__r1/result.json`.
Event 23 verifies duplicate_charge; event 26 incorrectly reassigns it after
corrupted feedback; event 29 invalidates faulty artifacts 5 and 6. The journal
restores prior issue state; event 32 selects installation_failure. Final state
retains helper artifact 3 and QA artifact 4. This demonstrates rollback after
shared-state contamination, separately from the early-notification live study.

No refunds, account changes, browser actions or file overwrites are performed by
the workflow. Zero external actions and zero unreversed external actions describe
this restricted harness, not successful compensation of real side effects.
For a mutable external environment, record resource versions at checkpoints,
validate them before reuse, and invalidate dependent artifacts if versions drift.
Use snapshots for reversible local files/browser state; use idempotency keys and
explicit compensating transactions for external writes. A sent message or settled
payment that cannot be compensated must remain an unreversed effect and make
full-recovery claims fail. These extensions are a design discussion, not implemented
or experimentally validated features. The screenshot asks to consider this harder
case; if the instructor expects an actual external-side-effect demonstration,
that is the remaining scope extension. A VM is suggested, not mandated.

## Files and reproduction

- `FINAL_REPORT.txt`: detailed evidence and two failure explanations (historical wording).
- `evaluation_v1/issue_reviews.csv`: 36 criterion-level Codex assessments.
- `evaluation_v1/codex_reviewed/`: reviewed aggregate and paired measurements.
- `evaluation_v1/integrity.json`: raw hashes and preservation evidence.
- `rubric_metrics.csv`: all 18 runs and metric components.
- `../results/comparison18_live_20261205_162120/`: original raw evidence.
- `../csa_workflow/`, `../workflow2_comparison.py`, `../workflow2_phase2.py`: implementation/harness.
- `VALIDATION.txt`: 26 targeted tests passed; no provider calls.

From this directory, with Python 3.11 and the source checkout present:
`python build_delivery.py /tmp/phase2-reproduction-NEW`
then `python extend_submission.py` to regenerate the supplemental metrics.
Neither script calls a provider. The build script blocks network connections and
binds fixed Codex judgments to original result/answer hashes; it is not a judge
for new outputs. Do not change original evidence or frozen manifest hashes.

## Completion assessment

The minimal Workflow 2 deliverables in the supplied rubric are present, with
automated correctness assessment and explicit static-environment limitations.
Human review and automatic fault detection are not required by the screenshot.
No additional model experiment is needed for this minimal submission.
This does not certify requirements for Workflow 1, other assignment phases,
submission format or an unstated demand for real external-side-effect recovery.
Actual course upload and grading remain outside this local package.
'''
(HERE/'SUBMISSION.md').write_text(report)
print(json.dumps(summary,indent=2))
