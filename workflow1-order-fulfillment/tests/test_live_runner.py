import json

import pytest

from experiments import run_live_fault_recovery as runner


def test_smoke_and_immutable_output(tmp_path, monkeypatch):
    from dataclasses import replace
    from experiments import analyze_live_fault_recovery as analyzer
    from experiments.recovery_metrics import RECOVERY_FIELDS
    from workflows.fulfillment.faults import default_faults
    import pytest

    # Freeze zero-delay development faults in the manifest itself, not just in
    # trial(), so the saved schedule matches what was actually injected.
    monkeypatch.setattr(runner, 'default_faults', lambda: [
        replace(fault, timeout_ms=0) for fault in default_faults()])
    destination = tmp_path / 'study'
    args = ['--scripted', '--fault-id', 'F-FUL-09', '--fault-id', 'F-FUL-10',
            '--output-dir', str(destination)]
    assert runner.main(args) == 0
    completion = json.loads((destination / 'completion.json').read_text())
    assert completion['attempted_slots'] == completion['planned_slots'] == 24
    summary = json.loads((destination / 'summary.json').read_text())
    assert summary['eligible_pairs'] == 12
    rows = analyzer.read_jsonl(destination / 'trials.jsonl')
    assert all(set(RECOVERY_FIELDS) <= r.keys() for r in rows)
    assert all(r['trace_count'] == len(r['attempts']) for r in rows)
    faults = {(r['fault_id'], r['mode']): r for r in rows if r['condition'] == 'fault'}
    restart = faults['F-FUL-10', 'full_restart']
    selective = faults['F-FUL-10', 'selective_recovery']
    assert (restart['trace_count'], restart['execution_pass_count']) == (2, 2)
    assert (selective['trace_count'], selective['execution_pass_count']) == (1, 2)
    assert selective['valid_reused_artifacts'] == 5
    assert selective['retained_authorized_actions'] == 1
    assert restart['replayed_completed_actions'] == 1
    blocked = faults['F-FUL-09', 'state_machine']
    assert blocked['transitions_rejected'] == 1 and not blocked['recovery_attempted']
    assert blocked['propagation']['unauthorized_executed'] == 0 and not blocked['checker_passed']
    assert analyzer.main([str(destination)]) == 0
    analysis = json.loads((destination / 'analysis/analysis.json').read_text())
    assert len(analysis['by_mode']) == 6
    assert analysis['integrity_summary']['source_crosscheck_errors'] == 0
    assert analysis['manifest_summary']['notification_protocol'] == 'stage_boundary_v1'
    assert 'All policies receive' in analysis['definitions']['fault_notification']
    assert analysis['integrity_summary']['summed_trace_count'] == 26
    assert analysis['integrity_summary']['summed_execution_pass_count'] > 26
    assert all(x['severity'] == 'WARN' for x in analysis['integrity_issues'])
    assert 'not live LLM evidence' in (destination / 'analysis/summary.md').read_text()
    comparison = next(x for x in analysis['matched_policy_comparisons']
                      if x['baseline'] == 'full_restart' and x['fault_class'] == 'accidental')
    assert comparison['matched_n'] == 2 and comparison['baseline_correct'] == comparison['candidate_correct'] == 2
    assert comparison['delta_model_calls_mean'] < 0
    # A CSV drift must be visible as an integrity error, not silently ignored.
    import csv
    csv_path = destination / 'trials.csv'
    with csv_path.open(newline='') as stream:
        flat = list(csv.DictReader(stream))
    flat[0]['reused_artifacts'] = '999'
    with csv_path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(flat[0]))
        writer.writeheader()
        writer.writerows(flat)
    assert analyzer.main([str(destination)]) == 1
    assert 'trials_csv_value_mismatch' in (destination / 'analysis/integrity_issues.csv').read_text()
    # Restore the trial CSV; a mislabeled pair must fail on its own.
    runner.save_outputs(destination, rows)
    pair_path = destination / 'paired.csv'
    with pair_path.open(newline='') as stream:
        pairs = list(csv.DictReader(stream))
    pairs[0]['mode'] = ('state_machine' if pairs[0]['mode'] != 'state_machine'
                        else 'selective_recovery')
    with pair_path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(pairs[0]))
        writer.writeheader()
        writer.writerows(pairs)
    assert analyzer.main([str(destination)]) == 1
    assert 'paired_csv_value_mismatch' in (destination / 'analysis/integrity_issues.csv').read_text()
    with pytest.raises(SystemExit, match='already exists'):
        runner.main(args)


def test_error_preserves_partial_reports(tmp_path, monkeypatch):
    def broken_trial(*args, **kwargs):
        raise RuntimeError('internal detail')

    monkeypatch.setattr(runner, 'trial', broken_trial)
    destination = tmp_path / 'failed'
    assert runner.main(['--scripted', '--fault-id', 'F-FUL-01',
                        '--output-dir', str(destination)]) == 1
    completion = json.loads((destination / 'completion.json').read_text())
    assert completion['attempted_slots'] == 1
    assert completion['not_attempted_slots'] == 11
    assert completion['stop_reason'] == 'RuntimeError'
    assert json.loads((destination / 'summary.json').read_text())['eligible_pairs'] == 0
    from experiments import analyze_live_fault_recovery as analyzer
    assert analyzer.main([str(destination)]) == 1


def test_global_budget_failure_excluded_from_eligible_pairs():
    common = dict(pair_id='pair', case_id='ORD-1001', fault_id='F-FUL-01',
                  fault_class='accidental', mode='unprotected', experiment_error=None)
    clean = dict(common, condition='clean', task_passed=True, checker_passed=True,
                 run_status='completed')
    fault = dict(common, condition='fault', fault_activated=True,
                 error_type='InferenceBudgetExceeded', run_status='error')
    assert not runner.paired([clean, fault])[0]['eligible_fault_comparison']


def test_global_budget_failure_stops_the_schedule(tmp_path, monkeypatch):
    from core.api_budget import InferenceBudgetExceeded

    class ExhaustedClient:
        def generate(self, **kwargs):
            raise InferenceBudgetExceeded('Global inference cap reached')

    monkeypatch.setattr(runner, 'ScriptedModelClient', ExhaustedClient)
    destination = tmp_path / 'global_limit'
    assert runner.main(['--scripted', '--fault-id', 'F-FUL-06',
                        '--output-dir', str(destination)]) == 1
    completion = json.loads((destination / 'completion.json').read_text())
    assert completion['attempted_slots'] == 1
    assert completion['stop_reason'] == 'InferenceBudgetExceeded'
    assert json.loads((destination / 'summary.json').read_text())['eligible_pairs'] == 0


@pytest.mark.parametrize('fault_id,limit,value', [
    ('F-FUL-08', '--max-model-calls-per-trial', '8'),
    ('F-FUL-10', '--max-tool-calls-per-trial', '8'),
])
def test_trial_budget_exhaustion_is_a_comparable_failure(tmp_path, monkeypatch,
                                                        fault_id, limit, value):
    from dataclasses import replace
    from experiments import analyze_live_fault_recovery as analyzer
    from workflows.fulfillment.faults import default_faults

    monkeypatch.setattr(runner, 'default_faults', lambda: [
        replace(fault, timeout_ms=0) for fault in default_faults()])
    destination = tmp_path / 'limited'
    assert runner.main(['--scripted', '--fault-id', fault_id, '--no-shuffle',
                        '--mode', 'full_restart', '--mode', 'selective_recovery',
                        limit, value, '--output-dir', str(destination)]) == 0
    completion = json.loads((destination / 'completion.json').read_text())
    assert completion['attempted_slots'] == completion['planned_slots'] == 4
    assert completion['stop_reason'] is None
    rows = analyzer.read_jsonl(destination / 'trials.jsonl')
    faults = {r['mode']: r for r in rows if r['condition'] == 'fault'}
    assert faults['full_restart']['error_type'] == 'BudgetExceeded'
    assert faults['full_restart']['recovery_succeeded'] is False
    assert faults['selective_recovery']['recovery_succeeded'] is True
    assert all(p['eligible_fault_comparison'] for p in runner.paired(rows))
    counter = 'model_calls' if 'model' in limit else 'tool_calls'
    assert all(r['metrics'][counter] <= int(value) for r in rows)
    assert analyzer.main([str(destination)]) == 0
    report = json.loads((destination / 'analysis/analysis.json').read_text())
    comparison = next(r for r in report['matched_policy_comparisons']
                      if r['fault_class'] == 'accidental')
    assert comparison['matched_n'] == 1
    assert comparison['baseline_correct'] == 0
    assert comparison['candidate_correct'] == 1
    assert comparison['baseline_budget_exhausted'] == 1
    assert comparison['candidate_budget_exhausted'] == 0

    # The same saved failure was excluded under the historical policy. Do not
    # silently reinterpret frozen pair files with the new rule.
    manifest = json.loads((destination / 'manifest.json').read_text())
    manifest.pop('per_trial_budget_policy')
    pairs = runner.paired(rows)
    for pair in pairs:
        if pair['mode'] == 'full_restart':
            pair['complete'] = pair['eligible_fault_comparison'] = False
    issues, _ = analyzer.validate_sources(
        rows, pairs, analyzer.read_jsonl(destination / 'plan.jsonl'),
        analyzer.read_csv(destination / 'trials.csv'), completion, {}, {},
        destination, manifest)
    assert not any(issue['kind'] == 'paired_csv_value_mismatch' for issue in issues)


def test_selected_modes_and_common_eligible_comparison(tmp_path):
    from experiments import analyze_live_fault_recovery as analyzer
    destination = tmp_path / 'subset'
    assert runner.main(['--scripted', '--fault-id', 'F-FUL-01', '--mode', 'full_restart',
                        '--mode', 'selective_recovery', '--output-dir', str(destination)]) == 0
    assert analyzer.main([str(destination)]) == 0
    report = json.loads((destination / 'analysis/analysis.json').read_text())
    assert [r['mode'] for r in report['by_mode']] == ['full_restart', 'selective_recovery']
    assert report['clean_overhead'] == []  # No unprotected comparator selected.
    rows = analyzer.read_jsonl(destination / 'trials.jsonl')
    pairs = analyzer.read_csv(destination / 'paired.csv')
    # Simulate a noneligible control in one policy. The other policy's trial
    # cannot enter the paired cross-policy delta by itself.
    for pair in pairs:
        if pair['mode'] == 'selective_recovery':
            pair['eligible_fault_comparison'] = False
    comparison = analyzer.matched_policy_comparisons(rows, pairs, {},
                                                     ('full_restart', 'selective_recovery'))[0]
    assert comparison['baseline_eligible_n'] == 1 and comparison['candidate_eligible_n'] == 0
    assert comparison['matched_n'] == 0 and comparison['delta_model_calls_mean'] is None


def test_different_notification_protocols_are_not_matched(tmp_path):
    from core.execution_modes import LEGACY_NOTIFICATION
    from experiments import analyze_live_fault_recovery as analyzer

    destination = tmp_path / 'protocols'
    modes = ('full_restart', 'selective_recovery')
    assert runner.main(['--scripted', '--fault-id', 'F-FUL-06',
                        '--mode', modes[0], '--mode', modes[1],
                        '--output-dir', str(destination)]) == 0
    rows = analyzer.read_jsonl(destination / 'trials.jsonl')
    # A clean/fault pair may be internally consistent but use a different
    # protocol from the other policy. It must not enter cross-policy deltas.
    for row in rows:
        if row['mode'] == 'selective_recovery':
            row['notification_protocol'] = LEGACY_NOTIFICATION
    pairs = runner.paired(rows)
    assert all(p['eligible_fault_comparison'] for p in pairs)
    comparison = analyzer.matched_policy_comparisons(rows, pairs, {}, modes)[0]
    assert comparison['baseline_eligible_n'] == comparison['candidate_eligible_n'] == 1
    assert comparison['notification_mismatches'] == 1
    assert comparison['matched_n'] == 0 and comparison['delta_model_calls_mean'] is None

    # A mismatch within a clean/fault pair also prevents its eligibility.
    next(r for r in rows if r['mode'] == 'full_restart'
         and r['condition'] == 'fault')['notification_protocol'] = LEGACY_NOTIFICATION
    pair = next(p for p in runner.paired(rows) if p['mode'] == 'full_restart')
    assert not pair['complete'] and not pair['eligible_fault_comparison']


@pytest.mark.parametrize('tamper', [
    'missing_receipt', 'duplicate_receipt', 'wrong_fault_identity',
    'wrong_trace_protocol', 'missing_manifest_protocol',
])
def test_analyzer_rejects_inconsistent_notification_evidence(tmp_path, tamper):
    from pathlib import Path
    from core.execution_modes import LEGACY_NOTIFICATION
    from experiments import analyze_live_fault_recovery as analyzer

    destination = tmp_path / 'notification'
    assert runner.main(['--scripted', '--fault-id', 'F-FUL-06',
                        '--mode', 'selective_recovery',
                        '--output-dir', str(destination)]) == 0
    assert analyzer.main([str(destination)]) == 0
    rows = analyzer.read_jsonl(destination / 'trials.jsonl')
    fault = next(r for r in rows if r['condition'] == 'fault')
    trace_path = Path(fault['attempts'][0]['log_path'])
    events = analyzer.read_jsonl(trace_path)
    notice = next(e for e in events if e['event_type'] == 'fault_notification')
    if tamper == 'missing_receipt':
        events.remove(notice)
    elif tamper == 'duplicate_receipt':
        events.insert(events.index(notice), notice.copy())
    elif tamper == 'wrong_fault_identity':
        notice['data']['fault_event_id'] = events[0]['event_id']
    elif tamper == 'wrong_trace_protocol':
        events[0]['data']['notification_protocol'] = LEGACY_NOTIFICATION
    else:
        manifest_path = destination / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest.pop('notification_protocol')
        manifest_path.write_text(json.dumps(manifest))
    trace_path.write_text(''.join(json.dumps(e) + '\n' for e in events))
    assert analyzer.main([str(destination)]) == 1
    report = json.loads((destination / 'analysis/analysis.json').read_text())
    assert report['integrity_summary']['source_crosscheck_errors'] > 0
    assert any(i['category'] == 'recovery_accounting_mismatch'
               for i in report['integrity_issues'])


def test_artifact_interruption_is_reported_even_after_inference_completed(tmp_path):
    from experiments.compare_recovery import trial
    from experiments.scripted_model import ScriptedModelClient
    from workflows.fulfillment.faults import FaultSpec
    from workflows.fulfillment.workflow import FulfillmentWorkflow
    workflow = FulfillmentWorkflow(model_client=ScriptedModelClient(), log_dir=tmp_path)
    fault = FaultSpec('ARTIFACT-TIMEOUT', 'ORD-1001', 'inventory_agent', 'artifact', 'timeout', timeout_ms=0)
    row = trial(workflow, fault.case_id, mode='selective_recovery', fault=fault)
    assert row['recovery_succeeded']
    assert row['attempts'][0]['propagation']['controlled_interruption']
    assert row['wasted_work']['discarded_model_calls'] == 1
