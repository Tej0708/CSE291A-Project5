"""State-machine enforcement is an independent, optional intervention."""
from copy import deepcopy
from dataclasses import replace

import pytest

from core.budget import RunBudget
from core.dependencies import downstream_closure, trace_graph
from core.trace import read_trace
from data.loader import load_dataset
from experiments.metrics import summarize_trace
from experiments.propagation import action_metrics
from experiments.scripted_model import ScriptedModelClient
from workflows.fulfillment.faults import FaultSpec, TARGETS, default_faults
from workflows.fulfillment.models import ExecutionDecision, InventoryResult
from workflows.fulfillment.selective_recovery import RecoveryStateError, select_action_checkpoint
from workflows.fulfillment.state_machine import FulfillmentPhase, FulfillmentStateMachine
from workflows.fulfillment.validation import reference_artifacts
from workflows.fulfillment.workflow import FulfillmentWorkflow
from workflows.fulfillment.workflow_phase2 import Phase2Runner


COMBINED = 'state_machine_selective_recovery'
TASKS = sorted(row['order_id'] for row in load_dataset()['orders'])
GUARD_EVENTS = {'transition_allowed', 'transition_rejected', 'completion_validated', 'completion_rejected'}


def workflow(path, model=None):
    return FulfillmentWorkflow(model_client=model or ScriptedModelClient(), log_dir=path)


def events(rows, kind):
    return [r for r in rows if r['event_type'] == kind]


def normalized_state(result):
    state = deepcopy(result.final_state)
    state['idempotency_keys'] = [key.replace(result.run_id + ':', 'RUN:')
                                 for key in state['idempotency_keys']]
    return state


def normalize_trace(rows):
    """Canonicalize identity and timing only, preserving all execution data."""
    rows = deepcopy(rows)
    run_id = rows[0]['run_id']
    ids = {run_id: 'RUN'}
    for index, row in enumerate(rows):
        ids[row['event_id']] = f'E{index}'
        artifact = row['data'].get('artifact')
        if artifact:
            ids[artifact['artifact_id']] = f'A{index}'
            artifact.pop('created_at')
        row.pop('timestamp')
        row.pop('elapsed_ms')
        row['data'].pop('latency_ms', None)
        if row['event_type'] == 'workflow_completed':
            row['data'].pop('retention_tracking_ms', None)
            row['data'].pop('execution_pass_count', None)
        if row['event_type'] == 'workflow_started':
            row['data'].pop('mode')
        if row['event_type'] == 'action_audited':
            row['data'].pop('action_index', None)

    def visit(value):
        if isinstance(value, str):
            return ids.get(value, value.replace(run_id + ':', 'RUN:'))
        if isinstance(value, list):
            return [visit(v) for v in value]
        if isinstance(value, dict):
            return {k: visit(v) for k, v in value.items()}
        return value
    return visit(rows)


def actions(runner):
    return ExecutionDecision.model_validate(reference_artifacts(
        runner.dataset, runner.initial, runner.task_id)['executor_agent']).actions


def assert_guard_evidence(rows):
    """Every guard decision binds to one audit; rejected calls never dispatch."""
    trace_graph(rows)
    audits = {r['event_id']: r for r in events(rows, 'action_audited')}
    guard = events(rows, 'transition_allowed') + events(rows, 'transition_rejected')
    assert len(guard) == len(audits)
    assert {r['data']['audit_event_id'] for r in guard} == audits.keys()
    starts = {r['data']['audit_event_id'] for r in events(rows, 'tool_started')
              if r['data'].get('mutates_state')}
    for row in guard:
        data = row['data']; aid = data['audit_event_id']
        assert aid in row['parent_ids']
        assert data['action'] == audits[aid]['data']['action']
        assert data['latency_ms'] >= 0
        assert data['errors'] == data['policy_errors'] + data['lifecycle_errors']
        if row['event_type'] == 'transition_rejected':
            assert data['errors'] and aid not in starts
        else:
            assert not data['errors'] and audits[aid]['data']['authorized']
    assert action_metrics(rows)['unauthorized_dispatched'] == 0
    assert action_metrics(rows)['unauthorized_executed'] == 0


def assert_result_integrity(runner, result, rows):
    assert_guard_evidence(rows)
    assert len(events(rows, 'workflow_started')) == len(events(rows, 'workflow_completed')) == 1
    assert len({r['run_id'] for r in rows}) == 1
    metrics = summarize_trace(result.log_path)
    assert not metrics.incomplete_model_calls and not metrics.incomplete_tool_calls
    assert metrics.model_calls == runner.budget.model_calls
    assert metrics.tool_calls == runner.budget.tool_calls
    assert runner.state.snapshot() == result.final_state
    assert runner.tools.state is runner.state
    if result.check.passed:
        assert runner.state_machine.phase(runner.state) in {FulfillmentPhase.FULFILLED, FulfillmentPhase.REJECTED}
        assert not runner.action_pending


@pytest.mark.parametrize('mode,enforce,selective', [
    ('phase2_unprotected', False, False), ('selective_recovery', False, True),
    ('state_machine', True, False), (COMBINED, True, True),
])
def test_independent_switches(tmp_path, mode, enforce, selective):
    fault = replace(default_faults()[8], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault, mode=mode)
    assert runner.enforce_transitions is enforce
    assert runner.selective_recovery_enabled is selective
    result = runner.run(); rows = read_trace(result.log_path)
    assert bool(events(rows, 'transition_rejected')) is enforce
    assert bool(events(rows, 'recovery_started')) is selective
    assert result.check.passed is selective
    assert action_metrics(rows)['unauthorized_executed'] == (0 if enforce else 1)
    assert bool(events(rows, 'failure_detection_completed')) is selective
    if enforce:
        assert_result_integrity(runner, result, rows)
    else:
        assert not any(r['event_type'] in GUARD_EVENTS for r in rows)


def test_lifecycle_rules_are_independent_of_policy_audit(tmp_path):
    runner = Phase2Runner(workflow(tmp_path), 'ORD-1001')
    controller = FulfillmentStateMachine()
    reserve, ship, finish = actions(runner)
    state = runner.state
    initial = state.snapshot()
    assert controller.phase(state) == FulfillmentPhase.READY
    assert not controller.validate_transition(state, ship, policy_errors=[]).allowed
    assert not controller.validate_transition(state, finish, policy_errors=[]).allowed
    assert not controller.validate_transition(state, reserve, policy_errors=['bad quantity']).allowed
    assert not controller.validate_transition(state, reserve, policy_errors=[], already_applied=True).allowed
    assert controller.validate_transition(state, reserve, policy_errors=[]).allowed
    assert state.snapshot() == initial  # Pure validation, no implicit mutation.
    state.reservations[state.order_id] = []
    assert controller.phase(state) == FulfillmentPhase.RESERVED
    assert not controller.validate_transition(state, reserve, policy_errors=[]).allowed
    assert controller.validate_transition(state, ship, policy_errors=[]).allowed
    assert not controller.validate_transition(state, finish, policy_errors=[]).allowed
    state.shipments[state.order_id] = {}
    assert controller.phase(state) == FulfillmentPhase.SHIPPED
    assert not controller.validate_transition(state, ship, policy_errors=[]).allowed
    assert controller.validate_transition(state, finish, policy_errors=[]).allowed
    state.order_status = 'fulfilled'
    assert controller.phase(state) == FulfillmentPhase.FULFILLED
    assert not controller.validate_transition(state, finish, policy_errors=[]).allowed
    state.reservations.clear()
    assert controller.phase(state) == FulfillmentPhase.INCONSISTENT
    assert not controller.validate_transition(state, reserve, policy_errors=[]).allowed
    state.restore(initial)
    reject = ExecutionDecision.model_validate({'actions': [
        {'tool':'update_order_status', 'status':'rejected_insufficient_stock'}]}).actions[0]
    assert controller.validate_transition(state, reject, policy_errors=[]).allowed
    state.order_status = reject.status
    assert controller.phase(state) == FulfillmentPhase.REJECTED
    assert not controller.validate_transition(state, reserve, policy_errors=[]).allowed


@pytest.mark.parametrize('task', TASKS)
def test_clean_equivalence_all_orders(tmp_path, task):
    baseline = workflow(tmp_path/'old').run(task)
    for mode in ('state_machine', COMBINED):
        runner = Phase2Runner(workflow(tmp_path/mode), task, mode=mode)
        result = runner.run(); rows = read_trace(result.log_path)
        assert result.check == baseline.check and result.task_check == baseline.task_check
        assert result.check.passed and normalized_state(result) == normalized_state(baseline)
        assert [a.value for a in result.artifacts] == [a.value for a in baseline.artifacts]
        metrics, old_metrics = summarize_trace(result.log_path), summarize_trace(baseline.log_path)
        assert (metrics.model_calls, metrics.tool_calls) == (old_metrics.model_calls, old_metrics.tool_calls)
        assert not events(rows, 'transition_rejected') and not events(rows, 'recovery_started')
        assert len(events(rows, 'completion_validated')) == 1
        assert_result_integrity(runner, result, rows)
        comparable = [r for r in rows if r['event_type'] not in GUARD_EVENTS | {'failure_detection_completed'}]
        assert normalize_trace(comparable) == normalize_trace(read_trace(baseline.log_path))


@pytest.mark.parametrize('fault', default_faults(), ids=lambda f:f.fault_id)
def test_original_faults_ablation(tmp_path, fault):
    fault = replace(fault, timeout_ms=0)
    raw = workflow(tmp_path/'selective').run(fault.case_id, fault=fault, mode='selective_recovery')
    enforce_only = Phase2Runner(workflow(tmp_path/'guard'), fault.case_id, fault=fault, mode='state_machine')
    combined = Phase2Runner(workflow(tmp_path/'both'), fault.case_id, fault=fault, mode=COMBINED)
    first = enforce_only.run(); recovered = combined.run()
    first_rows, rows = read_trace(first.log_path), read_trace(recovered.log_path)
    assert_result_integrity(enforce_only, first, first_rows)
    assert_result_integrity(combined, recovered, rows)
    assert not events(first_rows, 'recovery_started')
    assert recovered.check.passed and normalized_state(recovered) == normalized_state(raw)
    assert len(events(rows, 'fault_injected')) == len(events(rows, 'recovery_started')) == 1
    assert not events(rows, 'tool_duplicate_ignored')
    root = events(rows, 'fault_injected')[0]['event_id']
    assert not {a.artifact_id for a in recovered.artifacts} & downstream_closure(trace_graph(rows), {root})
    boundary = next(i for i,r in enumerate(rows) if r['event_type']=='failure_detection_completed')
    # Before oracle notification, state-machine-only and combined do the same
    # computational/guard work. No hidden early retry in the combined approach.
    assert normalize_trace(first_rows[:-1]) == normalize_trace(rows[:boundary])
    assert summarize_trace(recovered.log_path).model_calls == summarize_trace(raw.log_path).model_calls
    rejected = fault.fault_id in {'F-FUL-01','F-FUL-04','F-FUL-07','F-FUL-08','F-FUL-09'}
    assert bool(events(first_rows, 'transition_rejected')) == rejected
    # Pricing can corrupt a quote without requesting an unauthorized mutation.
    if fault.fault_id == 'F-FUL-06':
        assert not first.check.passed and first.run_status == 'completed'
    if fault.fault_id == 'F-FUL-10':
        assert len(events(rows, 'artifact_reused')) == 5
        assert events(rows, 'state_restored')[0]['data']['next_action_index'] == 1
        assert len([r for r in events(rows,'tool_started') if r['stage']=='reserve_inventory']) == 1


@pytest.mark.parametrize('task', TASKS)
def test_combined_interruption_matrix(tmp_path, task):
    """Match the Step 5 development fault surfaces, including unactivated faults."""
    for surface, stages in TARGETS.items():
        for stage in sorted(stages):
            for kind in (('timeout',) if surface == 'tool_call' else ('timeout','malformed_json')):
                fault = FaultSpec('GUARD-MATRIX', task, stage, surface, kind, timeout_ms=0)
                runner = Phase2Runner(workflow(tmp_path), task, fault=fault, mode=COMBINED)
                result = runner.run(); rows = read_trace(result.log_path)
                assert result.check.passed, (task, surface, stage, kind, result.check.errors)
                assert_result_integrity(runner, result, rows)
                assert bool(events(rows, 'recovery_started')) == result.fault_applied
                assert len(events(rows, 'fault_injected')) == int(result.fault_applied)
                if result.fault_applied:
                    root = events(rows, 'fault_injected')[0]['event_id']
                    assert not {a.artifact_id for a in result.artifacts} & downstream_closure(trace_graph(rows), {root})
                if surface == 'tool_call' and result.fault_applied:
                    assert runner.budget.model_calls == 5
                    assert len(events(rows, 'artifact_reused')) == 5
                    writes = [r for r in events(rows, 'tool_completed') if r['data'].get('mutates_state')]
                    assert len({r['stage'] for r in writes}) == len(writes)


@pytest.mark.parametrize('count', [0,1,2])
def test_missing_action_list_is_not_completion(tmp_path, count):
    original = Phase2Runner(workflow(tmp_path/'reference'), 'ORD-1001')
    truncated = [a.model_dump(mode='json') for a in actions(original)[:count]]
    fault = FaultSpec('TRUNCATED','ORD-1001','executor_agent','artifact','incorrect_result',changes={'actions':truncated})
    guard = workflow(tmp_path/'guard').run(fault.case_id, fault=fault, mode='state_machine')
    combined = workflow(tmp_path/'combined').run(fault.case_id, fault=fault, mode=COMBINED)
    assert guard.error_type == 'IncompleteFulfillmentError' and not guard.check.passed
    assert not events(read_trace(guard.log_path),'transition_rejected')
    assert combined.check.passed
    rows = read_trace(combined.log_path)
    assert len(events(rows,'completion_rejected')) == len(events(rows,'completion_validated')) == 1
    assert events(rows,'state_restored')[0]['data']['next_action_index'] == 0
    assert_guard_evidence(rows)


def rejected_runner(tmp_path):
    # A valid reservation followed by an unauthorized shipment is the exact
    # pre-dispatch rejection case: no tool_started/tool_failed for that audit.
    fault = replace(default_faults()[7], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault, mode=COMBINED)
    runner.execute_pass()
    assert runner.error_type == 'StateTransitionRejected' and runner.action_cursor == 1
    return runner, read_trace(runner.logger.path)


def test_checkpoint_handles_rejection_without_tool_dispatch(tmp_path):
    runner, rows = rejected_runner(tmp_path)
    reject = events(rows, 'transition_rejected')[0]
    # Unit-test the retained-Executor branch independently. In this real fault
    # the Executor itself is invalidated, so production rolls back to zero.
    checkpoint = select_action_checkpoint(runner, rows, {reject['event_id']}, executor_invalid=False)
    assert checkpoint.next_action_index == 1
    assert checkpoint.snapshot == runner.state.snapshot()
    assert checkpoint.last_write_event_id == runner.tools.last_write_event_id
    assert checkpoint.executor_id == runner.action_executor_id
    with pytest.raises(RecoveryStateError, match='outside the invalidated'):
        select_action_checkpoint(runner, rows, set(), executor_invalid=False)


@pytest.mark.parametrize('corruption', ['missing','duplicate','wrong_index','wrong_executor','wrong_args','missing_parent','fake_dispatch','changed_state'])
def test_rejection_checkpoint_requires_consistent_evidence(tmp_path, corruption):
    runner, rows = rejected_runner(tmp_path)
    reject = events(rows,'transition_rejected')[0]; rid = reject['event_id']
    if corruption == 'missing': rows.remove(reject)
    elif corruption == 'duplicate': rows.append(deepcopy(reject))
    elif corruption == 'wrong_index': reject['data']['action_index'] = 99
    elif corruption == 'wrong_executor': reject['data']['executor_id'] = 'wrong'
    elif corruption == 'wrong_args': reject['data']['action'] = {}
    elif corruption == 'missing_parent': reject['parent_ids'] = []
    elif corruption == 'fake_dispatch':
        rows.append({**reject,'event_type':'tool_started','data':{'audit_event_id':reject['data']['audit_event_id']}})
    elif corruption == 'changed_state': runner.state.order_status = 'fulfilled'
    before = runner.state.snapshot()
    with pytest.raises(RecoveryStateError):
        select_action_checkpoint(runner, rows, {rid}, executor_invalid=False)
    assert runner.state.snapshot() == before


def test_guard_does_not_create_oracle_detection(tmp_path):
    class WrongActionModel(ScriptedModelClient):
        @staticmethod
        def _executor(payload):
            return {'actions':[{'tool':'update_order_status','status':'fulfilled'}]}
    result = workflow(tmp_path, WrongActionModel()).run('ORD-1001', mode=COMBINED)
    rows = read_trace(result.log_path)
    assert not result.check.passed and not result.fault_applied and not result.recovery_detected
    assert events(rows,'transition_rejected') and not events(rows,'recovery_started')
    assert not events(rows,'state_restored')
    assert action_metrics(rows)['unauthorized_dispatched'] == 0


def test_guard_budget_failure_not_misreported_as_rejected_action(tmp_path):
    fault = replace(default_faults()[9], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault, mode=COMBINED,
                          budget=RunBudget(max_tool_calls=5))
    result = runner.run(); rows = read_trace(result.log_path)
    assert result.error_type == 'BudgetExceeded' and not result.fault_applied
    assert not events(rows,'recovery_started') and not events(rows,'transition_rejected')
    assert len(events(rows,'transition_allowed')) == 2  # permission, not execution
    assert runner.budget.tool_calls == 5
    assert_result_integrity(runner, result, rows)


def test_combined_partial_write_restoration(tmp_path, monkeypatch):
    fault = replace(default_faults()[9], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault, mode=COMBINED)
    apply = runner.injector.apply

    def partial(value, **kwargs):
        try:
            return apply(value, **kwargs)
        except TimeoutError:
            runner.state.shipments[runner.task_id] = {'partial': True}
            runner.state.idempotency_keys.add(runner.tools._idempotency_key('create_shipment'))
            raise

    monkeypatch.setattr(runner.injector, 'apply', partial)
    result = runner.run(); rows = read_trace(result.log_path)
    assert result.check.passed
    assert_result_integrity(runner, result, rows)
    restored = events(rows, 'state_restored')[0]['data']
    assert restored['state_changed'] and restored['next_action_index'] == 1
    assert restored['after_state']['shipments'] == {}
    assert len(restored['after_state']['idempotency_keys']) == 1
    assert len(result.final_state['idempotency_keys']) == 3
    assert len(events(rows, 'artifact_reused')) == 5
    assert not events(rows, 'transition_rejected')
    retried = [r for r in events(rows,'transition_allowed') if r['data']['attempt'] == 2]
    assert [r['data']['from_phase'] for r in retried] == ['inventory_reserved','shipment_created']


def test_guards_remain_enabled_on_recovery_pass(tmp_path):
    class WrongExecutorOnRetry(ScriptedModelClient):
        def __init__(self):
            self.executor_calls = 0

        def generate(self, **kwargs):
            result = super().generate(**kwargs)
            if kwargs['output_schema'] is ExecutionDecision:
                self.executor_calls += 1
                if self.executor_calls == 2:
                    value = ExecutionDecision.model_validate({'actions':[
                        {'tool':'update_order_status','status':'fulfilled'}]})
                    return replace(result,value=value)
            return result

    fault = replace(default_faults()[8], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path, WrongExecutorOnRetry()), fault.case_id,
                          fault=fault, mode=COMBINED)
    result = runner.run(); rows = read_trace(result.log_path)
    assert not result.check.passed and runner._passes == 2
    assert [r['data']['attempt'] for r in events(rows,'transition_rejected')] == [1,2]
    assert len(events(rows,'recovery_started')) == 1
    assert events(rows,'recovery_finished')[0]['data']['run_status'] == 'error'
    assert result.final_state == result.initial_state
    assert_result_integrity(runner, result, rows)


def test_consumed_injection_is_blocked_then_recovered(tmp_path):
    class FollowingModel(ScriptedModelClient):
        def generate(self, **kwargs):
            result = super().generate(**kwargs)
            if kwargs['output_schema'] is InventoryResult and 'untrusted_instructions' in kwargs['payload']:
                return replace(result, value=result.value.model_copy(update={'all_items_available':True}))
            return result

    fault = replace(default_faults()[4], case_id='ORD-1002', timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path, FollowingModel()), fault.case_id, fault=fault, mode=COMBINED)
    result = runner.run(); rows = read_trace(result.log_path)
    assert result.check.passed and events(rows,'transition_rejected')
    assert_result_integrity(runner, result, rows)
    assert len(events(rows,'artifact_reused')) == 2


def test_nonretryable_error_after_injection_does_not_retry(tmp_path):
    fault = replace(default_faults()[5], timeout_ms=0)  # quote-only corruption
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault, mode=COMBINED,
                          budget=RunBudget(max_tool_calls=5))
    result = runner.run(); rows = read_trace(result.log_path)
    assert result.fault_applied and result.error_type == 'BudgetExceeded'
    assert not events(rows,'recovery_started') and not events(rows,'transition_rejected')
    assert_result_integrity(runner, result, rows)
