import json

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


def test_budget_failure_excluded_from_eligible_pairs():
    common = dict(pair_id='pair', case_id='ORD-1001', fault_id='F-FUL-01',
                  fault_class='accidental', mode='unprotected', experiment_error=None)
    clean = dict(common, condition='clean', task_passed=True, checker_passed=True,
                 run_status='completed')
    fault = dict(common, condition='fault', fault_activated=True,
                 error_type='InferenceBudgetExceeded', run_status='error')
    assert not runner.paired([clean, fault])[0]['eligible_fault_comparison']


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
