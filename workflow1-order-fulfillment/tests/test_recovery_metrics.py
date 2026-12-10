"""Focused metric checks with independently known expected counts (no live API)."""
from dataclasses import replace
import json

import pytest

from core.budget import RunBudget
from core.model_client import ModelUsage
from core.trace import read_trace
from core.workflow import CheckResult, WorkflowResult
from experiments.metric_cases import Ledger
from experiments.metrics import _timing, summarize_trace
from experiments.propagation import action_metrics, discarded_calls
from experiments.recovery_metrics import summarize_recovery
from experiments.scripted_model import ScriptedModelClient
from workflows.fulfillment.faults import FaultSpec, default_faults
from workflows.fulfillment.models import PricingResult
from workflows.fulfillment.state import FulfillmentState
from workflows.fulfillment.workflow import FulfillmentWorkflow


class KnownUsageModel(ScriptedModelClient):
    def generate(self, **kwargs):
        return replace(super().generate(**kwargs), usage=ModelUsage(17, 5, 22))


def run(tmp_path, mode, fault=None, *, budget=None, model=None, task='ORD-1001'):
    workflow = FulfillmentWorkflow(model_client=model or KnownUsageModel(), log_dir=tmp_path)
    if fault:
        fault = replace(fault, timeout_ms=0)
        task = fault.case_id
    result = workflow.run(task, mode=mode, fault=fault, budget=budget)
    return result, summarize_recovery(result, mode), discarded_calls(result.attempts or (result,), mode)


def test_selective_timing_uses_interval_and_counts_failed_incomplete_recovery():
    ledger = Ledger('timing')
    ledger.add('workflow_started', 0)
    ledger.add('recovery_started', 10)
    ledger.add('recovery_finished', 40, data={'run_status': 'error'})
    ledger.add('workflow_completed', 45)
    assert _timing(ledger.rows) == (45, 30, 0)
    assert _timing(ledger.rows[:2] + ledger.rows[3:]) == (45, 35, 1)
    with pytest.raises(ValueError, match='without start'):
        _timing(ledger.rows[:1] + ledger.rows[2:])


def test_recovery_latency_includes_final_validation(tmp_path):
    ledger = Ledger('failed_recovery')
    ledger.add('workflow_started', 0)
    ledger.add('recovery_started', 10)
    ledger.add('recovery_finished', 40, data={'run_status': 'error'})
    # Five milliseconds of independent validation still belong to recovery.
    ledger.add('workflow_completed', 45, data={
        'run_status': 'error', 'execution_pass_count': 1, 'retention_tracking_ms': 0})
    path = tmp_path / 'trace.jsonl'
    path.write_text(''.join(json.dumps(row) + '\n' for row in ledger.rows))
    result = WorkflowResult(workflow='fulfillment', task_id='ORD-1001',
                            run_id=ledger.name, outcome='pending_fulfillment',
                            artifacts=(), check=CheckResult(False), log_path=str(path),
                            run_status='error')
    metrics = summarize_recovery(result, 'selective_recovery')
    assert metrics['recovery_latency_ms'] == 35
    assert metrics['recovery_succeeded'] is False
    assert summarize_trace(path).repair_latency_ms == 30


def test_pricing_recovery_measures_actual_retention_and_nonzero_cost(tmp_path):
    fault = default_faults()[5]
    result, m, d = run(tmp_path, 'selective_recovery', fault)
    assert result.check.passed and m['recovery_succeeded']
    assert len(result.attempts or (result,)) == 1 and m['execution_pass_count'] == 2
    assert (m['artifacts_before_recovery'], m['invalidated_artifacts'],
            m['retained_artifacts'], m['valid_reused_artifacts']) == (5, 3, 2, 2)
    assert m['valid_retained_fraction'] == .4
    assert m['reused_artifacts'] == m['retained_artifacts'] == 2
    assert d['recomputed_stages'] == d['discarded_model_calls'] == 3
    assert d['discarded_tokens'] == 66
    assert summarize_trace(result.log_path).model_calls == 8
    assert m['replayed_completed_actions'] == 3 and m['retained_authorized_actions'] == 0
    assert m['recovery_latency_ms'] > 0
    assert m['retention_tracking_ms'] >= 0
    book = next(r['data'] for r in read_trace(result.log_path)
                if r['event_type'] == 'recovery_bookkeeping_completed')
    assert 0 <= sum(book[k] for k in ('trace_read_ms', 'dependency_ms', 'checkpoint_ms')) <= m['recovery_bookkeeping_ms']


def test_late_timeout_preserves_reservation_and_does_not_charge_reuse(tmp_path):
    fault = default_faults()[-1]
    result, m, d = run(tmp_path, 'state_machine_selective_recovery', fault)
    assert result.check.passed and m['valid_retained_fraction'] == 1
    assert m['valid_reused_artifacts'] == 5
    assert d['recomputed_stages'] == d['discarded_model_calls'] == 0
    assert m['retained_authorized_actions'] == 1
    assert m['replayed_completed_actions'] == m['transitions_rejected'] == 0
    assert m['transition_validation_ms'] >= 0


def test_overridden_artifact_has_only_one_model_call_owner(tmp_path):
    result, m, d = run(tmp_path, 'selective_recovery', default_faults()[8])
    assert m['invalidated_artifacts'] == d['discarded_model_calls'] == 1
    assert d['discarded_tokens'] == 22 and d['recomputed_stages'] == 1
    assert m['valid_reused_artifacts'] == 4
    assert summarize_trace(result.log_path).model_calls == 6


def test_artifact_interruption_after_inference_counts_discarded_across_modes(tmp_path):
    fault = FaultSpec('TEST', 'ORD-1001', 'pricing_agent', 'artifact', 'timeout', timeout_ms=0)
    for mode in ('unprotected', 'always_verify', 'state_machine', 'selective_recovery'):
        result, m, d = run(tmp_path / mode, mode, fault)
        assert d['discarded_model_calls'] == 1 and d['discarded_tokens'] == 22
        assert m['invalidated_artifacts'] == 0
        if m['recovery_attempted']:
            assert m['valid_reused_artifacts'] == 1 and d['recomputed_stages'] == 1


def test_early_interrupt_does_not_count_missing_stages_as_recomputed(tmp_path):
    _, m, d = run(tmp_path, 'selective_recovery', default_faults()[2])
    assert m['recovery_attempted'] and m['recovery_succeeded']
    assert m['artifacts_before_recovery'] == m['reused_artifacts'] == 0
    assert m['valid_retained_fraction'] is None
    assert d['recomputed_stages'] == d['recomputed_model_calls'] == d['discarded_model_calls'] == 0


def test_blocked_action_is_not_dispatched_or_a_failed_tool(tmp_path):
    result, m, _ = run(tmp_path, 'state_machine', default_faults()[8])
    assert not result.check.passed and not m['recovery_attempted']
    assert m['recovery_succeeded'] is None
    assert m['transitions_rejected'] == 1
    assert m['transition_validation_ms'] >= 0
    actions = action_metrics(read_trace(result.log_path))
    assert actions['unauthorized_attempts'] == 1 and actions['unauthorized_dispatched'] == 0
    assert summarize_trace(result.log_path).failed_tool_calls == 0


def test_failed_recovery_does_not_claim_correctness_or_unknown_time_as_zero(tmp_path, monkeypatch):
    def fail(self, snapshot):
        raise ValueError('Checkpoint unavailable')
    monkeypatch.setattr(FulfillmentState, 'restore', fail)
    result, m, _ = run(tmp_path, 'selective_recovery', default_faults()[-1])
    assert not result.check.passed and m['recovery_attempted'] and not m['recovery_succeeded']
    assert m['execution_pass_count'] == 1 and m['recovery_latency_ms'] > 0
    assert m['artifacts_before_recovery'] == 5
    assert m['reused_artifacts'] == m['retained_authorized_actions'] == 0
    assert m['recovery_bookkeeping_ms'] is None


def test_reuse_that_fails_independent_checker_is_not_valid_work(tmp_path):
    class WrongPricing(KnownUsageModel):
        def generate(self, **kwargs):
            result = super().generate(**kwargs)
            if kwargs['output_schema'] is PricingResult:
                value = result.value.model_copy(update={'subtotal_usd': 12345})
                return replace(result, value=value)
            return result
    result, m, _ = run(tmp_path, 'selective_recovery', default_faults()[-1], model=WrongPricing())
    assert not result.check.passed and m['reused_artifacts'] == 5
    assert m['valid_reused_artifacts'] < m['reused_artifacts']
    assert m['invalid_reused_artifacts'] >= 1
    assert m['valid_reused_artifacts'] + m['invalid_reused_artifacts'] == m['reused_artifacts']


def test_clean_and_unreached_fault_have_no_recovery(tmp_path):
    fault = FaultSpec('UNREACHED', 'ORD-1002', 'create_shipment', 'tool_call', 'timeout', timeout_ms=0)
    for mode in ('unprotected', 'full_restart', 'always_verify', 'state_machine',
                 'selective_recovery', 'state_machine_selective_recovery'):
        result, m, _ = run(tmp_path / mode, mode, fault)
        assert result.check.passed and not result.fault_applied
        assert len(result.attempts or (result,)) == 1 and m['execution_pass_count'] == 1
        assert not m['recovery_attempted'] and m['recovery_succeeded'] is None
        assert m['valid_retained_fraction'] is None and m['recovery_latency_ms'] == 0
        assert m['reused_artifacts'] == 0 and m['recovery_bookkeeping_ms'] == 0


def test_baselines_have_comparable_retention_and_distinct_trace_pass_counts(tmp_path):
    fault = default_faults()[5]
    restart, full, discarded = run(tmp_path/'full', 'full_restart', fault)
    verify, local, _ = run(tmp_path/'verify', 'always_verify', fault)
    assert full['recovery_succeeded'] and local['recovery_succeeded']
    assert len(restart.attempts) == 2
    assert (full['execution_pass_count'], full['retained_artifacts']) == (2, 0)
    assert full['artifacts_before_recovery'] == 5 and discarded['discarded_model_calls'] == 5
    assert full['recovery_latency_ms'] == summarize_trace(restart.attempts[1].log_path).e2e_latency_ms
    assert len(verify.attempts) == 1
    assert (local['execution_pass_count'], local['valid_reused_artifacts']) == (1, 1)
    assert local['artifacts_before_recovery'] == 1
    assert local['recovery_latency_ms'] == summarize_trace(verify.log_path).repair_latency_ms


def test_budget_failure_after_reuse_remains_a_failed_recovery(tmp_path):
    result, m, d = run(tmp_path, 'selective_recovery', default_faults()[5],
                       budget=RunBudget(max_model_calls=6))
    assert result.error_type == 'BudgetExceeded' and not m['recovery_succeeded']
    assert m['execution_pass_count'] == 2 and m['retained_artifacts'] == 2
    assert m['reused_artifacts'] == 2  # Both independent outputs were actually returned.
    assert d['recomputed_stages'] == 1 and d['discarded_model_calls'] == 3
