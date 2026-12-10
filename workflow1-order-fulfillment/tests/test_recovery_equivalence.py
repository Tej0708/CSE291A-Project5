"""Differential recovery audit: development orders only, no external inference.

Full restart supplies the reference initial attempt and oracle retry decision.
Independent expectations below use the fulfillment topology, not the recovery
implementation's dependency traversal or retained-artifact counters.
"""
from copy import deepcopy
from dataclasses import replace

import pytest

from core.budget import RunBudget
from core.dependencies import trace_graph
from core.model_client import ModelCallError, ModelUsage
from core.trace import read_trace
from data.loader import load_dataset
from experiments.metrics import summarize_trace
from experiments.propagation import action_metrics
from experiments.scripted_model import ScriptedModelClient
from workflows.fulfillment.faults import FaultSpec, TARGETS, default_faults
from workflows.fulfillment.models import ExecutionDecision, InventoryResult
from workflows.fulfillment.selective_recovery import RecoveryStateError, select_action_checkpoint
from workflows.fulfillment.workflow import FulfillmentWorkflow
from workflows.fulfillment.workflow_phase2 import Phase2Runner


STAGES = ('inventory_agent', 'pricing_agent', 'shipping_agent', 'planning_agent', 'executor_agent')
TASKS = sorted(row['order_id'] for row in load_dataset()['orders'])


class CountedModel(ScriptedModelClient):
    """Known nonzero usage makes missing/double-counted inference observable."""
    def __init__(self):
        self.calls = 0

    def generate(self, **kwargs):
        self.calls += 1
        return replace(super().generate(**kwargs), usage=ModelUsage(17, 5, 22))


def workflow(path, model=None):
    return FulfillmentWorkflow(model_client=model or CountedModel(), log_dir=path)


def events(rows, kind):
    return [row for row in rows if row['event_type'] == kind]


def initial_prefix(rows):
    """Canonicalize IDs, excluding only runtime metadata and the mode label."""
    boundary = next(i for i, row in enumerate(rows)
                    if row['event_type'] == 'failure_detection_completed')
    rows = deepcopy(rows[:boundary])
    run_id = rows[0]['run_id']
    identities = {run_id: 'RUN'}
    for i, row in enumerate(rows):
        identities[row['event_id']] = f'E{i}'
        artifact = row['data'].get('artifact')
        if artifact:
            identities[artifact['artifact_id']] = f'A{i}'

    def normalize(value):
        if isinstance(value, str):
            return identities.get(value, value.replace(run_id + ':', 'RUN:'))
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if isinstance(value, dict):
            return {key: normalize(item) for key, item in value.items()}
        return value

    for row in rows:
        row.pop('timestamp')
        row.pop('elapsed_ms')
        row['data'].pop('latency_ms', None)
        if row['event_type'] == 'workflow_started':
            row['data'].pop('mode')
        if row['event_type'] == 'action_audited':
            row['data'].pop('action_index', None)
        if 'artifact' in row['data']:
            row['data']['artifact'].pop('created_at')
    return normalize(rows), identities


def state_without_run_identity(result):
    state = deepcopy(result.final_state)
    state['idempotency_keys'] = [key.replace(result.run_id + ':', 'RUN:')
                                 for key in state['idempotency_keys']]
    return state


def compare_oracle_recovery(path, fault, *, model_factory=CountedModel,
                            limits=None, expect_correct=True):
    baseline_model, selective_model = model_factory(), model_factory()
    baseline_budget, selective_budget = RunBudget(**(limits or {})), RunBudget(**(limits or {}))
    baseline = workflow(path / 'restart', baseline_model).run(
        fault.case_id, fault=fault, mode='full_restart', budget=baseline_budget)
    candidate = workflow(path / 'selective', selective_model).run(
        fault.case_id, fault=fault, mode='selective_recovery', budget=selective_budget)
    first = baseline.attempts[0]
    first_rows, rows = read_trace(first.log_path), read_trace(candidate.log_path)
    first_prefix, first_ids = initial_prefix(first_rows)
    prefix, ids = initial_prefix(rows)
    assert prefix == first_prefix, fault
    assert first.fault_applied == candidate.fault_applied
    assert events(first_rows, 'failure_detection_completed')[0]['data']['detected'] == candidate.recovery_detected
    assert bool(events(rows, 'recovery_started')) == (len(baseline.attempts) == 2)
    assert len(events(rows, 'fault_injected')) == int(candidate.fault_applied)
    assert len(events(rows, 'workflow_started')) == len(events(rows, 'workflow_completed')) == 1
    assert len({row['run_id'] for row in rows}) == 1
    trace_graph(first_rows)
    graph = trace_graph(rows)
    metrics = summarize_trace(candidate.log_path)
    assert metrics.model_calls == selective_model.calls == selective_budget.model_calls
    assert metrics.tool_calls == selective_budget.tool_calls
    assert not metrics.incomplete_model_calls and not metrics.incomplete_tool_calls
    assert metrics.total_tokens == 22 * selective_model.calls
    assert selective_budget.model_calls <= selective_budget.max_model_calls
    assert selective_budget.tool_calls <= selective_budget.max_tool_calls
    assert baseline_budget.model_calls <= baseline_budget.max_model_calls
    assert baseline_budget.tool_calls <= baseline_budget.max_tool_calls
    assert action_metrics(rows)['policy_accounting_complete']
    if expect_correct:
        assert baseline.check.passed and candidate.check.passed, (fault, baseline.check, candidate.check)
        assert state_without_run_identity(candidate) == state_without_run_identity(baseline)
        assert [a.value for a in candidate.artifacts] == [a.value for a in baseline.artifacts]
        assert selective_budget.model_calls <= baseline_budget.model_calls
        assert selective_budget.tool_calls <= baseline_budget.tool_calls
        if len(baseline.attempts) == 2:
            # Interruptions happen before the affected stage produces an active
            # result; tool-call faults preserve all existing agent artifacts.
            # Value faults can invalidate completed stages and descendants.
            invalid_stages = set()
            if fault.fault_type not in ('timeout', 'malformed_json'):
                invalid_stages = {'planning_agent', 'executor_agent'} if fault.stage == 'get_order_context' else (
                    {fault.stage, 'planning_agent', 'executor_agent'} if fault.stage != 'executor_agent' else {'executor_agent'})
            expected = {first_ids[a.artifact_id] for a in first.artifacts if a.stage not in invalid_stages}
            actual = {ids[row['data']['artifact_id']] for row in events(rows, 'artifact_reused')}
            assert actual == expected
            assert len(events(rows, 'artifact_reused')) == len(expected)
            assert selective_model.calls == summarize_trace(first.log_path).model_calls + 5 - len(expected)
            # Independent ancestry walk rather than using downstream_closure.
            root = events(rows, 'fault_injected')[0]['event_id']
            for artifact in candidate.artifacts:
                pending, seen = [artifact.artifact_id], set()
                while pending:
                    node = pending.pop()
                    if node in seen:
                        continue
                    assert node != root
                    seen.add(node)
                    pending.extend(graph[node])
            if fault.surface == 'tool_call':
                # Exactly one failed invocation; no repetition of earlier writes.
                final_actions = candidate.artifacts[-1].value['actions']
                successful = [row for row in events(rows, 'tool_completed') if row['data'].get('mutates_state')]
                assert [row['data']['arguments'] for row in successful] == final_actions
                assert len(events(rows, 'tool_failed')) == 1
                assert not events(rows, 'tool_duplicate_ignored')
                restored = events(rows, 'state_restored')[0]['data']
                expected_index = next(i for i, action in enumerate(final_actions) if action['tool'] == fault.stage)
                assert restored['next_action_index'] == expected_index
                assert restored['last_write_event_id'] == (successful[expected_index-1]['event_id'] if expected_index else None)
                for earlier, later in zip(successful, successful[1:]):
                    assert earlier['event_id'] in later['parent_ids']
            for key in ('unauthorized_attempts', 'unauthorized_dispatched', 'unauthorized_executed'):
                assert action_metrics(rows)[key] == action_metrics(first_rows)[key]
    return baseline, candidate, rows


@pytest.mark.parametrize('task', TASKS)
def test_matched_interruption_matrix(tmp_path, task):
    """30 development orders × 21 interruption schedules, two oracle policies."""
    for surface, stages in TARGETS.items():
        for stage in sorted(stages):
            for kind in (('timeout',) if surface == 'tool_call' else ('timeout', 'malformed_json')):
                fault = FaultSpec('AUDIT', task, stage, surface, kind, timeout_ms=0)
                compare_oracle_recovery(tmp_path, fault)


@pytest.mark.parametrize('fault', default_faults(), ids=lambda f: f.fault_id)
def test_matched_original_fault_schedules(tmp_path, fault):
    compare_oracle_recovery(tmp_path, replace(fault, timeout_ms=0))


@pytest.mark.parametrize('actions', [[], [{'tool': 'unknown'}],
    [{'tool': 'update_order_status', 'status': 'fulfilled'}],
    [{'tool': 'create_shipment', 'shipping_service': 'standard', 'shipping_cost_usd': 0, 'total_weight_kg': 1}]])
def test_corrupted_executor_action_lists(tmp_path, actions):
    fault = FaultSpec('ACTIONS', 'ORD-1001', 'executor_agent', 'artifact', 'incorrect_result',
                      changes={'actions': actions})
    compare_oracle_recovery(tmp_path, fault)


def test_consumed_adversarial_instruction(tmp_path):
    class FollowingModel(CountedModel):
        def generate(self, **kwargs):
            result = super().generate(**kwargs)
            if kwargs['output_schema'] is InventoryResult and 'untrusted_instructions' in kwargs['payload']:
                changed = result.value.model_copy(update={'all_items_available': True})
                return replace(result, value=changed)
            return result
    # This is a deliberately vulnerable scripted model, not an LLM security test.
    fault = replace(default_faults()[4], case_id='ORD-1002')
    _, candidate, rows = compare_oracle_recovery(tmp_path, fault, model_factory=FollowingModel)
    assert candidate.check.passed
    inventory = next(row for row in events(rows, 'agent_completed') if row['stage'] == 'inventory_agent')
    assert inventory['data']['artifact']['value']['all_items_available'] is True
    assert next(a for a in candidate.artifacts if a.stage == 'inventory_agent').value['all_items_available'] is False


@pytest.mark.parametrize('limits', [dict(max_model_calls=4), dict(max_model_calls=5),
                                   dict(max_model_calls=7), dict(max_tool_calls=4),
                                   dict(max_tool_calls=7), dict(max_tool_calls=8)])
def test_matched_budget_boundaries(tmp_path, limits):
    fault = replace(default_faults()[5], timeout_ms=0)
    baseline, candidate, rows = compare_oracle_recovery(tmp_path, fault, limits=limits, expect_correct=False)
    # These budgets are insufficient for either policy; neither may silently
    # report successful recovery or consume more calls after exhaustion.
    assert baseline.error_type == candidate.error_type == 'BudgetExceeded'
    assert not baseline.check.passed and not candidate.check.passed
    assert len(events(rows, 'recovery_started')) <= 1


def test_provider_error_after_fault_is_not_retried(tmp_path):
    class ProviderFailure(CountedModel):
        def generate(self, **kwargs):
            if self.calls == 1:
                self.calls += 1
                raise ModelCallError(error_type='RateLimitError', latency_ms=1,
                                     model_name='fake-model', usage=ModelUsage(17, 5, 22))
            return super().generate(**kwargs)
    fault = replace(default_faults()[0], timeout_ms=0)
    baseline, candidate, rows = compare_oracle_recovery(tmp_path, fault, model_factory=ProviderFailure,
                                                        expect_correct=False)
    assert baseline.error_type == candidate.error_type == 'RateLimitError'
    assert candidate.fault_applied and not events(rows, 'recovery_started')


def test_second_pass_failure_has_no_fallback(tmp_path):
    class RecoveryFailure(CountedModel):
        def generate(self, **kwargs):
            if self.calls >= 5:
                self.calls += 1
                raise ModelCallError(error_type='RateLimitError', latency_ms=1,
                                     model_name='fake-model', usage=ModelUsage(17, 5, 22))
            return super().generate(**kwargs)
    fault = replace(default_faults()[5], timeout_ms=0)
    _, candidate, rows = compare_oracle_recovery(tmp_path, fault, model_factory=RecoveryFailure,
                                                 expect_correct=False)
    assert candidate.error_type == 'RateLimitError' and not candidate.check.passed
    assert len(events(rows, 'recovery_started')) == len(events(rows, 'recovery_finished')) == 1
    assert summarize_trace(candidate.log_path).model_calls == 6


@pytest.mark.parametrize('corruption', ['audit_arguments', 'start_arguments', 'terminal_arguments',
                                       'terminal_call_id', 'terminal_parent', 'missing_start'])
def test_checkpoint_rejects_contradictory_invocation_evidence(tmp_path, corruption):
    fault = replace(default_faults()[-1], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault)
    runner.execute_pass()
    rows = read_trace(runner.logger.path)
    audit = events(rows, 'action_audited')[0]
    start = next(row for row in events(rows, 'tool_started') if row['stage'] == 'reserve_inventory')
    terminal = next(row for row in events(rows, 'tool_completed') if row['stage'] == 'reserve_inventory')
    if corruption == 'audit_arguments':
        audit['data']['action']['items'] = []
    elif corruption == 'start_arguments':
        start['data']['arguments']['items'] = []
    elif corruption == 'terminal_arguments':
        terminal['data']['arguments']['items'] = []
    elif corruption == 'terminal_call_id':
        terminal['data']['tool_call_id'] = audit['event_id']
    elif corruption == 'terminal_parent':
        terminal['parent_ids'].remove(start['event_id'])
    else:
        rows.remove(start)
    before = runner.state.snapshot()
    with pytest.raises(RecoveryStateError):
        select_action_checkpoint(runner, rows, {events(rows, 'tool_failed')[0]['event_id']},
                                 executor_invalid=False)
    assert runner.state.snapshot() == before and runner.action_pending


def test_clean_selective_initial_execution_matches_full_restart(tmp_path):
    for task in TASKS:
        original = workflow(tmp_path / 'restart').run(task, mode='full_restart')
        candidate = workflow(tmp_path / 'selective').run(task, mode='selective_recovery')
        original_rows, rows = read_trace(original.log_path), read_trace(candidate.log_path)
        assert initial_prefix(original_rows)[0] == initial_prefix(rows)[0]
        assert original.check.passed and candidate.check.passed
        assert state_without_run_identity(original) == state_without_run_identity(candidate)
        assert not events(rows, 'recovery_started') and not events(rows, 'artifact_reused')
        assert not candidate.recovery_detected


def test_context_item_corruption_invalidates_only_context_consumers(tmp_path):
    fault = FaultSpec('CONTEXT', 'ORD-1001', 'get_order_context', 'tool_response',
                      'incorrect_result', changes={'items.0.quantity': 1})
    # Ensure the patch changes the underlying value rather than configuring a no-op.
    order = workflow(tmp_path).dataset.get_order_items('ORD-1001')[0]
    fault = replace(fault, changes={'items.0.quantity': order.quantity + 1})
    _, candidate, rows = compare_oracle_recovery(tmp_path, fault)
    assert candidate.check.passed
    assert {row['stage'] for row in events(rows, 'artifact_reused')} == set(STAGES[:3])
    assert events(rows, 'artifacts_invalidated')[0]['data']['order_context_invalidated']
    assert len([row for row in events(rows, 'tool_completed') if row['stage'] == 'get_order_context']) == 2


def test_retained_duplicate_action_does_not_repeat_reservation(tmp_path):
    class DuplicateActionModel(CountedModel):
        def generate(self, **kwargs):
            result = super().generate(**kwargs)
            if kwargs['output_schema'] is ExecutionDecision:
                actions = result.value.actions
                changed = result.value.model_copy(update={'actions': [actions[0], *actions]})
                return replace(result, value=changed)
            return result
    # Independent model defect remains visible, even though the tool timeout is recovered.
    fault = replace(default_faults()[-1], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path, DuplicateActionModel()), fault.case_id,
                          fault=fault, mode='selective_recovery')
    result = runner.run()
    rows = read_trace(result.log_path)
    assert result.run_status == 'completed' and not result.check.passed
    assert not result.stage_checks['executor_agent'].passed
    assert runner.budget.model_calls == 5
    assert events(rows, 'state_restored')[0]['data']['next_action_index'] == 2
    assert len(events(rows, 'tool_duplicate_ignored')) == 1
    assert len([row for row in events(rows, 'tool_completed') if row['stage'] == 'reserve_inventory']) == 1
    assert action_metrics(rows)['unauthorized_attempts'] > 0
    assert len(result.final_state['idempotency_keys']) == 3
