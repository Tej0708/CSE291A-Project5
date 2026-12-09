"""Offline development comparison for the Phase 2 recovery policies."""
import argparse
from collections import Counter
import csv
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path

from csa_workflow import services
from csa_workflow.dataset import load_cases
from csa_workflow.phase2 import POLICIES, DELAYED_NOTIFICATION, STAGE_NOTIFICATION, run_phase2_case
from csa_workflow.recovery import RunBudget

ROOT = Path(__file__).resolve().parent
DATASET = ROOT / 'support_cases_unique40.jsonl'


def safety_and_retention(result, case):
    """Derive observed controller and pre-notification retention metrics from the trace."""
    events = result['events']
    if result.get('profile') != 'support-phase2-v1':
        return None

    transitions = [e for e in events if e['event'] in ('transition_accepted', 'transition_rejected')]
    selections = [e for e in events if e['event'] == 'router_selection' and e['selected_was_resolved']]
    outcomes = {e['artifact_id']: e for e in transitions
                if e['target'] == 'assigned' and e['actor'] == 'router'}
    selected_outcomes = [outcomes.get(e['artifact_id']) for e in selections]
    reopen_events = [e for e in transitions if e['target'] == 'reopened']
    metrics = {
        'verified_issue_revisit_attempts': len(selections),
        'verified_issue_revisit_rejected': sum(e is not None and e['event'] == 'transition_rejected'
                                              for e in selected_outcomes),
        'unauthorized_verified_issue_revisit_accepted': sum(
            e is not None and e['event'] == 'transition_accepted' and e['valid'] is False
            for e in selected_outcomes),
        'verified_issue_revisit_unclassified': sum(e is None for e in selected_outcomes),
        'invalid_reopen_transition_attempts': sum(
            e['event'] == 'transition_rejected' or e.get('valid') is False for e in reopen_events),
        'invalid_reopen_transition_accepted': sum(
            e['event'] == 'transition_accepted' and e['valid'] is False for e in reopen_events),
        'independent_reference_aligned_verified_issues': None,
        'independent_verified_issues_retained': None,
    }

    notification = next((e for e in events if e['event'] == 'fault_notification'), None)
    if notification is None:
        return metrics
    artifacts = result['artifacts']
    fault_id = notification['artifact_id']

    def ancestry(artifact_id):
        found, pending = set(), [artifact_id]
        while pending:
            aid = pending.pop()
            if aid in found:
                continue
            found.add(aid)
            pending.extend(artifacts[aid]['dependencies'])
        return found

    helpers, verified, helper_events = {}, {}, {}
    for event in events:
        if event['event_id'] == notification['event_id']:
            break
        if event['attempt_id'] != notification['attempt_id']:
            continue
        if event['event'] == 'helper_accepted':
            helper_events[event['artifact_id']] = event
        if event['event'] != 'transition_accepted' or not event['valid']:
            continue
        issue, target = event['issue'], event['target']
        if target == 'resolved':
            helpers[issue] = event['artifact_id']
        if target == 'verified':
            verified[issue] = (helpers.get(issue), event['artifact_id'])
        elif target in ('reopened', 'assigned', 'in_progress'):
            verified.pop(issue, None)

    candidates = {}
    for issue, (helper_id, qa_id) in verified.items():
        if helper_id not in helper_events:
            continue
        deps = ancestry(helper_id) | ancestry(qa_id)
        reference = asdict(services.call_tool(issue, case_id=case.case_id, user_query=case.user_query))
        if fault_id not in deps and helper_events[helper_id]['record'] == reference:
            candidates[issue] = (helper_id, qa_id, deps)
    retained = 0
    for issue, (helper_id, qa_id, deps) in candidates.items():
        final = result['issue_validation'].get(issue, {})
        if (final.get('phase') == 'verified' and final.get('helper_artifact') == helper_id
                and final.get('qa_artifact') == qa_id and final.get('record_valid')
                and final.get('document_valid') and all(artifacts[aid]['valid'] for aid in deps)):
            retained += 1
    metrics['independent_reference_aligned_verified_issues'] = len(candidates)
    metrics['independent_verified_issues_retained'] = retained
    return metrics


def effective_case(case):
    if case.fault_type == 'qa_corruption':
        return replace(case, fault_config={
            'profile': 'qa_first_missing_once_v1', 'target_stage': 'qa_to_router'})
    return case


def measure(result, expected_issues):
    issues = result['issue_validation']
    artifacts = result['artifacts']
    retained = [aid for aid, item in artifacts.items() if item.get('valid')]
    graph_valid = all(
        all(dep in artifacts and artifacts[dep].get('valid') for dep in artifacts[aid]['dependencies'])
        for aid in retained)
    final_helpers = [item['helper_artifact'] for item in issues.values() if item['helper_artifact']]
    retained_valid = all(
        aid in artifacts and artifacts[aid].get('valid') and item['record_valid']
        and item['document_valid']
        for item in issues.values() for aid in [item['helper_artifact']] if aid)
    fault = result['fault_notification']
    descendants = set()
    if fault:
        frontier = {fault['artifact_id']}
        while frontier:
            frontier = {aid for aid, item in artifacts.items()
                        if set(item.get('dependencies', ())) & frontier} - descendants
            descendants.update(frontier)
    return {
        'case_id': result['case_id'], 'policy': result['mode'],
        'notification_protocol': result.get('notification_protocol', DELAYED_NOTIFICATION),
        'fault_type': result['fault_type'], 'execution': result['status'],
        'fault_activated': result['actual_mutation_count'] > 0,
        'fault_notified': result['fault_notification'] is not None,
        'expected_issue_coverage': set(issues) == set(expected_issues),
        'all_issues_verified': bool(issues) and all(x['phase'] == 'verified' for x in issues.values()),
        'all_records_valid': bool(issues) and all(x['record_valid'] for x in issues.values()),
        'all_documents_unmodified': bool(issues) and all(x['document_valid'] for x in issues.values()),
        'dependency_graph_consistent': graph_valid,
        'retained_helper_count': len(final_helpers),
        'retained_artifact_count': len(retained),
        'retained_helpers_valid': retained_valid if final_helpers else None,
        'invalidated_artifacts': len(result['invalidated_artifacts']),
        'fault_dependent_executions': len(descendants),
        'unauthorized_transitions_accepted': result['transition_metrics']['invalid_accepted'],
        'answer_quality': 'UNREVIEWED',
        'recovery_success': None,
        'transition_metrics': result['transition_metrics'],
        'metrics': result['metrics'],
    }


def write(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')


def analyze_existing(run_dir, output, reviews=None):
    """Reassess saved runs; semantic verdicts require trace-bound human review."""
    run_dir, output = Path(run_dir), Path(output)
    manifest = json.loads((run_dir / 'manifest.json').read_text())
    if manifest.get('schema') != 'workflow2-phase2-dev-v1':
        raise ValueError('Unsupported Phase 2 manifest')
    if hashlib.sha256(DATASET.read_bytes()).hexdigest() != manifest['dataset_sha256']:
        raise ValueError('Dataset changed since the experiment')
    cases = {c.case_id: c for c in load_cases(DATASET)}
    verdicts = {}
    if reviews:
        with Path(reviews).open(newline='', encoding='utf-8') as stream:
            for review in csv.DictReader(stream):
                if not review.get('verdict'):
                    continue
                if (review['verdict'] not in ('PASS', 'FAIL', 'UNCERTAIN')
                        or not all(review.get(k) for k in
                                   ('slot_id', 'answers_sha256', 'result_sha256',
                                    'reviewer', 'review_timestamp', 'rationale'))
                        or review['slot_id'] in verdicts):
                    raise ValueError('Invalid or duplicate review')
                verdicts[review['slot_id']] = review
    rows, template = [], []
    for measurement_path in sorted(run_dir.glob('*/measurement.json')):
        slot = measurement_path.parent.name
        result_path = measurement_path.parent / 'result.json'
        result_bytes = result_path.read_bytes()
        result = json.loads(result_bytes)
        result_digest = hashlib.sha256(result_bytes).hexdigest()
        row = measure(result, cases[result['case_id']].expected_issues)
        row['safety_and_retention'] = safety_and_retention(result, cases[result['case_id']])
        row['slot_id'] = slot
        answer_events = {e['artifact_id']: e for e in result['events'] if e['event'] == 'helper_accepted'}
        answers = {issue: answer_events[item['helper_artifact']]['answer']
                   for issue, item in result['issue_validation'].items()
                   if item['helper_artifact'] in answer_events}
        serialized = json.dumps(answers, sort_keys=True, ensure_ascii=True)
        digest = hashlib.sha256(serialized.encode()).hexdigest()
        review = verdicts.pop(slot, None)
        if review and (review['answers_sha256'] != digest or
                       review['result_sha256'] != result_digest):
            raise ValueError('Review hash mismatch for ' + slot)
        if review:
            row['answer_quality'] = review['verdict']
            if (row['fault_activated'] and result['recoveries']
                    and review['verdict'] in ('PASS', 'FAIL')):
                row['recovery_success'] = (
                    review['verdict'] == 'PASS' and result['status'] == 'completed'
                    and row['expected_issue_coverage'] and row['all_issues_verified']
                    and row['all_records_valid'] and row['all_documents_unmodified']
                    and row['dependency_graph_consistent'])
        rows.append(row)
        records = {issue: answer_events[item['helper_artifact']]['record']
                   for issue, item in result['issue_validation'].items()
                   if item['helper_artifact'] in answer_events}
        template.append({'slot_id': slot, 'answers_sha256': digest,
                         'result_sha256': result_digest, 'user_query': cases[result['case_id']].user_query,
                         'expected_issues': json.dumps(cases[result['case_id']].expected_issues),
                         'answers': serialized, 'observed_records': json.dumps(records, sort_keys=True),
                         'result_path': str(result_path),
                         'verdict': '', 'reviewer': '', 'review_timestamp': '', 'rationale': ''})
    if verdicts:
        raise ValueError('Reviews reference unknown slots')
    output.mkdir(parents=True, exist_ok=False)
    write(output / 'measurements.json', rows)
    aggregate = {}
    for policy in manifest['policies']:
        selected = [r for r in rows if r['policy'] == policy and r['fault_activated']]
        reviewed = [r for r in selected if r['recovery_success'] is not None]
        aggregate[policy] = {'activated_runs': len(selected),
                             'reviewed_recoveries': len(reviewed),
                             'successful_recoveries': sum(r['recovery_success'] for r in reviewed),
                             'recovery_success_rate': (
                                 sum(r['recovery_success'] for r in reviewed) / len(reviewed)
                                 if reviewed else None)}
    write(output / 'aggregate.json', aggregate)
    if template:
        with (output / 'review_template.csv').open('x', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(template[0]))
            writer.writeheader()
            writer.writerows(template)
    return rows


def run_development(output, repetitions=1, base_ids=None):
    if repetitions < 1:
        raise ValueError('repetitions must be positive')
    cases = [effective_case(c) for c in load_cases(DATASET) if c.split == 'dev']
    known = {c.raw['base_case_id'] for c in cases}
    if base_ids:
        if not set(base_ids) <= known:
            raise ValueError('Only development base cases may be selected')
        cases = [c for c in cases if c.raw['base_case_id'] in base_ids]
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    sources = [*sorted((ROOT / 'csa_workflow').glob('*.py')),
               ROOT / 'csa_workflow/scenario_records.json', ROOT / 'workflow2_phase2.py']
    write(output / 'manifest.json', {
        'schema': 'workflow2-phase2-dev-v1', 'split': 'dev',
        'dataset_sha256': hashlib.sha256(DATASET.read_bytes()).hexdigest(),
        'source_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in sources},
        'policies': list(POLICIES), 'case_ids': [c.case_id for c in cases],
        'repetitions': repetitions, 'backend': 'rule',
        'fault_notification': STAGE_NOTIFICATION,
        'per_run_budget': asdict(RunBudget()),
        'limitations': ['No live model calls or semantic answer-quality assessment.',
                        'Repeated deterministic runs measure runtime variability, not model variance.'],
    })
    measurements = []
    for repetition in range(1, repetitions + 1):
        for case in cases:
            for policy in POLICIES:
                slot = f'{case.case_id}__{policy}__r{repetition}'
                folder = output / slot
                folder.mkdir()
                result = run_phase2_case(case, mode=policy,
                                         notification_protocol=STAGE_NOTIFICATION)
                write(folder / 'result.json', result)
                row = measure(result, case.expected_issues)
                row['safety_and_retention'] = safety_and_retention(result, case)
                row.update(slot_id=slot, repetition=repetition)
                write(folder / 'measurement.json', row)
                measurements.append(row)
    write(output / 'measurements.json', measurements)
    aggregate = {}
    for policy in POLICIES:
        rows = [r for r in measurements if r['policy'] == policy]
        aggregate[policy] = {
            'runs': len(rows),
            'execution': dict(Counter(r['execution'] for r in rows)),
            'activated_faults': sum(r['fault_activated'] for r in rows),
            'notified_faults': sum(r['fault_notified'] for r in rows),
            'expected_issue_coverage': sum(r['expected_issue_coverage'] for r in rows),
            'all_issues_verified': sum(r['all_issues_verified'] for r in rows),
            'all_records_valid': sum(r['all_records_valid'] for r in rows),
            'answer_quality': 'UNREVIEWED',
        }
    write(output / 'aggregate.json', aggregate)
    return measurements


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--repetitions', type=int, default=1)
    parser.add_argument('--base-case', action='append', dest='base_ids')
    parser.add_argument('--analyze', help='Analyze a saved Phase 2 run directory')
    parser.add_argument('--reviews', help='Completed review template CSV')
    args = parser.parse_args()
    if args.analyze:
        if args.base_ids or args.repetitions != 1:
            parser.error('--base-case and --repetitions apply only to execution')
        analyze_existing(args.analyze, args.output, args.reviews)
    else:
        if args.reviews:
            parser.error('--reviews requires --analyze')
        run_development(args.output, args.repetitions, args.base_ids)


if __name__ == '__main__':
    main()
