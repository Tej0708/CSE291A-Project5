"""Checkpoint and selective recovery tests using development workloads only."""
from copy import deepcopy
from dataclasses import replace

import pytest

from core.budget import RunBudget
from core.dependencies import downstream_closure, trace_graph
from core.trace import read_trace
from core.workflow import CheckResult
from experiments.metrics import summarize_trace
from experiments.propagation import action_metrics
from experiments.scripted_model import ScriptedModelClient
from workflows.fulfillment.faults import FaultSpec, default_faults
from workflows.fulfillment.selective_recovery import (
    RecoveryStateError, select_action_checkpoint,
)
from workflows.fulfillment.state import FulfillmentState
from workflows.fulfillment.workflow import FulfillmentWorkflow
from workflows.fulfillment.workflow_phase2 import Phase2Runner


def workflow(path, model=None):
    return FulfillmentWorkflow(model_client=model or ScriptedModelClient(), log_dir=path)


def events(records, name):
    return [row for row in records if row['event_type'] == name]


def recover(tmp_path, fault, **kwargs):
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=replace(fault, timeout_ms=0),
                          mode='selective_recovery', **kwargs)
    result = runner.run()
    return runner, result, read_trace(result.log_path)


def assert_recovery_trace(runner, result, records):
    assert result.check.passed, result.check.errors
    assert result.fault_applied and result.recovery_detected
    assert len(events(records, 'fault_injected')) == 1
    assert len(events(records, 'workflow_started')) == len(events(records, 'workflow_completed')) == 1
    assert len(events(records, 'recovery_started')) == len(events(records, 'recovery_finished')) == 1
    assert events(records, 'recovery_finished')[0]['data']['run_status'] == 'completed'
    assert len({row['run_id'] for row in records}) == 1
    root = events(records, 'fault_injected')[0]['event_id']
    affected = downstream_closure(trace_graph(records), {root})
    assert not ({a.artifact_id for a in result.artifacts} & affected)
    reused = {row['data']['artifact_id'] for row in events(records, 'artifact_reused')}
    invalidation = events(records, 'artifacts_invalidated')[0]['data']
    assert reused == set(invalidation['retained_artifact_ids'])
    assert not reused & set(invalidation['invalidated_artifact_ids'])
    metrics = summarize_trace(result.log_path)
    assert not metrics.incomplete_model_calls and not metrics.incomplete_tool_calls
    assert metrics.model_calls == runner.budget.model_calls
    assert metrics.tool_calls == runner.budget.tool_calls
    assert runner.tools.state is runner.state
    assert runner.state.snapshot() == result.final_state
    assert runner.action_pending is False
    assert runner._passes == 2


@pytest.mark.parametrize('fault,expected_calls,expected_reused',
                         list(zip(default_faults(), [8,5,5,8,8,8,8,7,6,5], [2,0,0,2,2,2,2,3,4,5])),
                         ids=[f.fault_id for f in default_faults()])
def test_all_development_faults(tmp_path, fault, expected_calls, expected_reused):
    runner, result, records = recover(tmp_path, fault)
    assert_recovery_trace(runner, result, records)
    assert runner.budget.model_calls == expected_calls
    assert len(events(records, 'artifact_reused')) == expected_reused
    # Ensure final mutable state (including keys ignored by the checker) matches
    # an independently run clean execution, after normalizing the run identity.
    clean = workflow(tmp_path / 'clean').run(fault.case_id)
    expected = deepcopy(clean.final_state)
    expected['idempotency_keys'] = [key.replace(clean.run_id, result.run_id, 1)
                                    for key in expected['idempotency_keys']]
    assert result.final_state == expected
    first = workflow(tmp_path / 'first').run(fault.case_id, fault=replace(fault, timeout_ms=0))
    original_audit = action_metrics(read_trace(first.log_path))
    final_audit = action_metrics(records)
    for key in ('unauthorized_attempts', 'unauthorized_dispatched', 'unauthorized_executed'):
        assert final_audit[key] == original_audit[key]


def test_clean_selective_mode(tmp_path):
    w = workflow(tmp_path)
    for task in w.list_task_ids():
        result = w.run(task, mode='selective_recovery')
        rows = read_trace(result.log_path)
        assert result.check.passed and not result.recovery_detected
        assert not events(rows, 'recovery_started') and not events(rows, 'artifact_reused')
        assert summarize_trace(result.log_path).model_calls == 5
        trace_graph(rows)


@pytest.mark.parametrize('tool,expected_cursor', [('reserve_inventory',0), ('create_shipment',1), ('update_order_status',2)])
def test_per_action_checkpoint_preserves_successful_prefix(tmp_path, tool, expected_cursor):
    fault = FaultSpec('TOOL', 'ORD-1001', tool, 'tool_call', 'timeout', timeout_ms=0)
    runner, result, records = recover(tmp_path, fault)
    assert_recovery_trace(runner, result, records)
    assert runner.budget.model_calls == 5
    restored = events(records, 'state_restored')[0]['data']
    assert restored['next_action_index'] == expected_cursor
    assert restored['before_state'] == restored['after_state']  # injected timeout precedes write
    writes = [row for row in events(records, 'tool_completed') if row['data'].get('mutates_state')]
    assert [row['stage'] for row in writes] == ['reserve_inventory', 'create_shipment', 'update_order_status']
    assert restored['last_write_event_id'] == (writes[expected_cursor-1]['event_id'] if expected_cursor else None)
    assert runner.tools.last_write_event_id == writes[-1]['event_id']
    assert len(events(records, 'tool_duplicate_ignored')) == 0
    for previous, current in zip(writes, writes[1:]):
        assert previous['event_id'] in current['parent_ids']


def test_executor_replacement_rolls_back_old_actions(tmp_path):
    fault = default_faults()[7]
    runner, result, rows = recover(tmp_path, fault)
    restored = events(rows, 'state_restored')[0]['data']
    assert restored['next_action_index'] == 0
    assert restored['executor_id'] is None and restored['last_write_event_id'] is None
    assert restored['after_state'] == result.initial_state
    assert restored['state_changed']
    assert runner.action_executor_id == result.artifacts[-1].artifact_id
    assert runner.action_executor_id != restored['previous_executor_id']
    writes = [r for r in events(rows, 'tool_completed') if r['data'].get('mutates_state')]
    assert len(writes) == 6
    assert writes[2]['event_id'] not in writes[3]['parent_ids']
    assert len(result.final_state['idempotency_keys']) == 3


@pytest.mark.parametrize('surface,stage,kind,changes,calls,reused', [
    ('tool_response','get_order_context','incorrect_result',{'order.order_id':'WRONG'},7,3),
    ('tool_response','get_order_context','timeout',{},5,0),
    ('tool_response','shipping_agent','timeout',{},5,2),
    ('artifact','executor_agent','timeout',{},6,4),
    ('artifact','planning_agent','malformed_json',{},6,3),
])
def test_other_supported_faults(tmp_path, surface, stage, kind, changes, calls, reused):
    fault = FaultSpec('EXTRA','ORD-1001',stage,surface,kind,changes=changes,timeout_ms=0)
    runner, result, records = recover(tmp_path, fault)
    assert_recovery_trace(runner, result, records)
    assert runner.budget.model_calls == calls
    assert len(events(records, 'artifact_reused')) == reused


def test_actual_partial_mutation_rolled_back(tmp_path, monkeypatch):
    fault = FaultSpec('PARTIAL', 'ORD-1001', 'create_shipment', 'tool_call', 'timeout', timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault, mode='selective_recovery')
    apply = runner.injector.apply
    def partial(value, **kwargs):
        try:
            return apply(value, **kwargs)
        except TimeoutError:
            # Simulate a write followed by a lost response, before a terminal
            # tool event is logged. The wrapper records the true before/after.
            runner.state.shipments[runner.task_id] = {'partial': True}
            runner.state.idempotency_keys.add(runner.tools._idempotency_key('create_shipment'))
            raise
    monkeypatch.setattr(runner.injector, 'apply', partial)
    result = runner.run()
    rows = read_trace(result.log_path)
    assert_recovery_trace(runner, result, rows)
    restored = events(rows, 'state_restored')[0]['data']
    assert restored['state_changed'] and restored['next_action_index'] == 1
    assert restored['before_state']['shipments'] == {runner.task_id: {'partial': True}}
    assert restored['after_state']['shipments'] == {}
    assert len(restored['after_state']['idempotency_keys']) == 1
    assert len(result.final_state['idempotency_keys']) == 3
    assert not events(rows, 'tool_duplicate_ignored')


def test_restore_is_atomic_and_independent(tmp_path):
    state = FulfillmentState.from_dataset(workflow(tmp_path).dataset, 'ORD-1001')
    original = state.snapshot()
    state.inventory.clear()
    state.order_status = 'changed'
    state.reservations['ORD-1001'] = [{'product_id':'x','quantity':1}]
    state.shipments['ORD-1001'] = {'status':'changed'}
    state.idempotency_keys.add('changed')
    state.restore(original)
    assert state.snapshot() == original
    next(iter(state.inventory.values()))['available_qty'] = -99
    assert state.snapshot() != original
    before = state.snapshot()
    for invalid in (dict(original, order_id='WRONG'), dict(original, inventory=[]),
                    dict(original, idempotency_keys=['a','a']), {'order_id':'ORD-1001'}):
        with pytest.raises(ValueError):
            state.restore(invalid)
        assert state.snapshot() == before


def test_inconsistent_checkpoint_rejected(tmp_path):
    fault = replace(default_faults()[-1], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault)
    runner.execute_pass()
    rows = read_trace(runner.logger.path)
    affected = downstream_closure(trace_graph(rows), {runner.injector.event_id})
    failure = events(rows, 'tool_failed')[0]
    failure['data']['before_state']['order_status'] = 'wrong'
    before = runner.state.snapshot()
    with pytest.raises(RecoveryStateError, match='disagrees'):
        select_action_checkpoint(runner, rows, affected, executor_invalid=False)
    assert runner.state.snapshot() == before and runner.action_pending


def test_recovery_budget_is_not_reset(tmp_path):
    fault = default_faults()[5]
    budget = RunBudget(max_model_calls=6)
    runner, result, rows = recover(tmp_path, fault, budget=budget)
    assert result.error_type == 'BudgetExceeded' and not result.check.passed
    assert budget.model_calls == 6 and runner._passes == 2
    assert len(events(rows, 'recovery_started')) == 1
    assert events(rows, 'recovery_finished')[0]['data']['run_status'] == 'error'
    assert len(events(rows, 'fault_injected')) == 1
    trace_graph(rows)


def test_nonretryable_after_injection_not_retried(tmp_path):
    class BrokenModel(ScriptedModelClient):
        def generate(self, **kwargs):
            raise TypeError('implementation failure')
    fault = default_faults()[0]
    runner = Phase2Runner(workflow(tmp_path, BrokenModel()), fault.case_id, fault=fault,
                          mode='selective_recovery')
    result = runner.run()
    rows = read_trace(result.log_path)
    assert result.fault_applied and result.recovery_detected
    assert result.error_type == 'TypeError' and not result.check.passed
    assert not events(rows, 'recovery_started') and runner._passes == 1


def test_unactivated_fault_no_recovery(tmp_path):
    fault = FaultSpec('UNREACHED','ORD-1002','create_shipment','tool_call','timeout',timeout_ms=0)
    runner, result, rows = recover(tmp_path, fault)
    assert result.check.passed and not result.fault_applied and not result.recovery_detected
    assert not events(rows, 'recovery_started') and runner._passes == 1


def test_gold_verdict_does_not_trigger_recovery(tmp_path, monkeypatch):
    from workflows.fulfillment import workflow_phase2
    assess = workflow_phase2.assess_run
    def fail(**kwargs):
        _, task, stages = assess(**kwargs)
        return CheckResult(False, ('evaluation-only failure',)), task, stages
    monkeypatch.setattr(workflow_phase2, 'assess_run', fail)
    result = workflow(tmp_path).run('ORD-1001', mode='selective_recovery')
    assert not result.check.passed and not result.recovery_detected
    assert not events(read_trace(result.log_path), 'recovery_started')


def test_failed_restoration_does_not_claim_success(tmp_path, monkeypatch):
    def reject(self, snapshot):
        raise ValueError('invalid snapshot')
    monkeypatch.setattr(FulfillmentState, 'restore', reject)
    runner, result, rows = recover(tmp_path, default_faults()[-1])
    assert result.error_type == 'ValueError' and not result.check.passed
    assert runner._passes == 1 and runner.action_pending
    assert not events(rows, 'artifacts_invalidated') and not events(rows, 'state_restored')
    assert len(events(rows, 'recovery_finished')) == 1
    assert events(rows, 'recovery_finished')[0]['data']['run_status'] == 'error'


def test_ambiguous_action_terminal_rejected(tmp_path):
    fault = replace(default_faults()[-1], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault)
    runner.execute_pass()
    rows = read_trace(runner.logger.path)
    affected = downstream_closure(trace_graph(rows), {runner.injector.event_id})
    rows.append(deepcopy(events(rows, 'tool_failed')[0]))
    with pytest.raises(RecoveryStateError, match='ambiguous'):
        select_action_checkpoint(runner, rows, affected, executor_invalid=False)
    assert runner.action_pending


def test_unrelated_bad_retained_artifact_not_hidden(tmp_path):
    class WrongPricing(ScriptedModelClient):
        def generate(self, **kwargs):
            result = super().generate(**kwargs)
            if kwargs['output_schema'].__name__ == 'PricingResult':
                result = replace(result, value=result.value.model_copy(update={'subtotal_usd': 0}))
            return result
    fault = replace(default_faults()[-1], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path, WrongPricing()), fault.case_id, fault=fault,
                          mode='selective_recovery')
    result = runner.run()
    rows = read_trace(result.log_path)
    assert result.run_status == 'completed' and not result.check.passed
    assert not result.stage_checks['pricing_agent'].passed
    assert len(events(rows, 'artifact_reused')) == 5
    assert len(events(rows, 'recovery_started')) == 1
