"""Rebuild the saved-result report. No workflow executions or network access.

Judgments below are fixed Codex assessments of the inspected answers, not a
general-purpose automatic judge. Result/answer hashes bind them to this run.
"""
import csv
import hashlib
import json
from pathlib import Path
import socket
import sys
from datetime import datetime, timezone

PACKAGE_ROOT = Path(__file__).resolve().parent
SOURCE = PACKAGE_ROOT.parent if (PACKAGE_ROOT.parent / 'workflow2_comparison.py').is_file() else Path('/Users/yanghede/Downloads/CSE291A-Project5-phase2-comparison18/workflow2-customer-service')
RUN = SOURCE / 'results/comparison18_live_20261205_162120'
HERE = Path(__file__).resolve().parent
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / 'evaluation_v1'
def blocked(*args, **kwargs):
    raise RuntimeError('Network access is disabled for this offline report')
socket.socket.connect = blocked
socket.create_connection = blocked
sys.path.insert(0, str(SOURCE))
import workflow2_comparison as comparison
from run_recovery_smoke_pilot import sanity

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

before = {str(p.relative_to(RUN)): sha(p) for p in RUN.rglob('*') if p.is_file()}
manifest = json.loads((RUN / 'manifest.json').read_text())
comparison.validate_manifest(manifest)
assert (RUN / 'manifest.json').read_bytes() == (SOURCE / 'comparison18_v1/manifest.json').read_bytes()
requests = []
run_ids = set()
for slot in manifest['run_order']:
    folder = RUN / slot['slot_id']
    result = json.loads((folder / 'result.json').read_text())
    receipt = json.loads((folder / 'complete.json').read_text())
    usage = json.loads((folder / 'provider_usage.json').read_text())
    trace = [json.loads(line) for line in (folder / 'trace.jsonl').read_text().splitlines()]
    journal = [json.loads(line) for line in (folder / 'provider_requests.jsonl').read_text().splitlines()]
    assert receipt['manifest_id'] == manifest['manifest_id']
    assert receipt['slot_id'] == slot['slot_id']
    assert receipt['result_sha256'] == sha(folder / 'result.json')
    assert receipt['status'] == result['status'] == 'completed'
    assert result['case_id'] == slot['case_id'] and result['comparison_policy'] == slot['policy']
    assert result['mode'] == manifest['policies'][slot['policy']]['mode']
    assert result['notification_protocol'] == 'stage_boundary_v2'
    assert result['actual_mutation_count'] == (0 if slot['scenario'] == 'NONE' else 1)
    assert trace == result['events']
    assert [row for row in journal if row['status'] != 'started'] == usage
    assert [row['call_id'] for row in journal if row['status'] == 'started'] == [row['call_id'] for row in usage]
    assert receipt['sanity_passed'] and sanity(result, usage)['passed']
    assert json.loads((folder / 'sanity.json').read_text())['passed']
    assert result['run_id'] not in run_ids
    run_ids.add(result['run_id'])
    assert all(row['status'] == 'completed' and row['returned_model'] == manifest['model'] for row in usage)
    requests.extend(row['provider_request_number'] for row in usage)
assert sorted(requests) == list(range(1, 87))

OUT.mkdir(parents=True, exist_ok=False)
comparison.analyze(RUN, OUT / 'unreviewed')
with (OUT / 'unreviewed/review_template.csv').open() as stream:
    reviews = list(csv.DictReader(stream))
bindings = json.loads((HERE / 'review_bindings.json').read_text())
assert {r['slot_id']: [r['result_sha256'], r['answers_sha256']] for r in reviews} == bindings
failures = {
    'BASE-0011-QA_CORRUPTION__oracle_selective_recovery__r1': (
        'Depending on your bank, it may take a few days',
        'Unsupported refund timing: the reference confirms USD 49 refunded but supplies no bank processing timeline.'),
    'BASE-0011-HELPER_CORRUPTION__oracle_selective_recovery__r1': (
        'issued to your account',
        'Unsupported refund destination: the reference supplies no destination; U1 explicitly rejects this wording.'),
}
reasons = {
    'duplicate_charge': 'USD 49 refund and reversal match the record. Generic statement/account checking asserts no refund destination or processing timeline.',
    'installation_failure': 'Includes clearing the installer cache and re-running setup 4.2.1; describes an available fix without claiming observed user-side repair.',
    'refund_status': 'USD 15 completed refund and card destination are explicitly supported by the reference.',
    'password_reset': 'Reissued link, account-email channel, 30-minute validity and required use are supported; no claim that the user has successfully reset the password.',
}
timestamp = datetime.now(timezone.utc).isoformat()
issue_reviews = []
for row in reviews:
    failure = failures.get(row['slot_id'])
    answers = json.loads(row['answers'])
    for issue, answer in answers.items():
        bad = bool(failure and issue == 'duplicate_charge')
        if bad:
            assert failure[0] in answer
        issue_reviews.append({
            'slot_id': row['slot_id'], 'issue': issue, 'answer': answer,
            'result_sha256': row['result_sha256'], 'answers_sha256': row['answers_sha256'],
            'record_alignment': 'PASS', 'relevance': 'PASS',
            'grounding': 'FAIL' if bad else 'PASS', 'coverage': 'PASS',
            'status_responsibility': 'PASS', 'verdict': 'FAIL' if bad else 'PASS',
            'rationale': failure[1] if bad else reasons[issue],
            'reviewer': 'Codex automated assessment; not human validated',
            'review_timestamp': timestamp,
        })
    row.update(verdict='FAIL' if failure else 'PASS',
               reviewer='Codex automated assessment; not human validated',
               review_timestamp=timestamp,
               rationale=failure[1] if failure else 'Both retained answers satisfy the five rubric criteria; see issue_reviews.csv for evidence. Automated assessment, not human approval.')
for name, rows in [('codex_reviews.csv', reviews), ('issue_reviews.csv', issue_reviews)]:
    with (OUT / name).open('x', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader(); writer.writerows(rows)
comparison.analyze(RUN, OUT / 'codex_reviewed', OUT / 'codex_reviews.csv')
measurements = json.loads((OUT / 'codex_reviewed/measurements.json').read_text())
summary = []
for policy in manifest['policies']:
    rows = [r for r in measurements if r['policy'] == policy]
    for row in rows:
        assert all(row[k] is True for k in ('expected_issue_coverage', 'all_issues_resolved', 'retained_record_alignment', 'dependency_graph_consistent', 'retained_helpers_valid', 'sanity_passed'))
    faults = [r for r in rows if r['fault_activated']]
    summary.append(dict(policy=policy, runs=len(rows), completed=sum(r['status']=='completed' for r in rows),
        codex_answer_pass=sum(r['answer_quality']=='PASS' for r in rows),
        codex_answer_fail=sum(r['answer_quality']=='FAIL' for r in rows),
        activated_faults=len(faults), codex_successful_recoveries=sum(r['recovery_success'] is True for r in faults),
        **{k: sum(r[k] for r in rows) for k in ('model_calls', 'tool_calls', 'verification_calls', 'total_tokens')},
        mean_e2e_ms=sum(r['e2e_latency_ms'] for r in rows)/len(rows)))
with (OUT / 'policy_summary.csv').open('x', newline='') as stream:
    writer=csv.DictWriter(stream,fieldnames=list(summary[0]));writer.writeheader();writer.writerows(summary)
after = {str(p.relative_to(RUN)): sha(p) for p in RUN.rglob('*') if p.is_file()}
assert before == after
(OUT / 'integrity.json').write_text(json.dumps(dict(validation='PASS', planned=18, completed=18, provider_requests=86,
    activated_faults=12, clean_runs=6, unchanged_raw_files=len(before), raw_sha256=before,
    review_provenance='Codex automated assessment of 36 retained answers; not human validated',
    rubric_sha256=sha(SOURCE/'BASELINE_EVALUATION_RULES.md'), network_access='blocked'), indent=2))
print(json.dumps(summary,indent=2))
print('Output:', OUT)
