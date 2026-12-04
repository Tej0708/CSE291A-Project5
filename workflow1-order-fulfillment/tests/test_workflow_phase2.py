"""Step 2: compare the new execution path, then test resumability in isolation."""
from copy import deepcopy
from dataclasses import asdict, replace

import pytest

from core.budget import RunBudget
from core.dependencies import downstream_closure, trace_graph
from core.trace import read_trace
from experiments.metrics import summarize_trace
from experiments.scripted_model import ScriptedModelClient
from workflows.fulfillment.faults import FaultSpec, default_faults
from workflows.fulfillment.workflow_phase2 import Phase2Runner
from workflows.fulfillment.tools import FulfillmentTools
from workflows.fulfillment.workflow import FulfillmentWorkflow


def workflow(path, model=None):
    return FulfillmentWorkflow(model_client=model or ScriptedModelClient(), log_dir=path)


def normalize(result):
    """Canonicalize generated identities and timing, not semantic inputs/results."""
    records = read_trace(result.log_path)
    ids = {result.run_id: 'RUN'}
    for i, record in enumerate(records):
        ids[record['event_id']] = f'E{i}'
        artifact = record['data'].get('artifact')
        if artifact:
            ids[artifact['artifact_id']] = f'A{i}'
    trace_graph(records)  # Validate actual IDs before canonicalizing.

    def visit(value):
        if hasattr(value, "model_dump"):
            return visit(value.model_dump(mode="json"))
        if isinstance(value, str):
            if value in ids:
                return ids[value]
            # Idempotency keys contain the run ID, followed by order and tool.
            if value.startswith(result.run_id + ':'):
                return 'RUN' + value[len(result.run_id):]
            return value
        if isinstance(value, (tuple, list)):
            return [visit(item) for item in value]
        if isinstance(value, dict):
            return {key: visit(item) for key, item in value.items()
                    if key not in {'timestamp', 'elapsed_ms', 'created_at', 'latency_ms'}}
        return value

    records = visit(records)
    assert records[0]['event_type'] == 'workflow_started'
    records[0]['data'].pop('mode')  # Deliberate diagnostic-mode label.
    for record in records:
        if record['event_type'] == 'action_audited':
            record['data'].pop('action_index', None)  # New resume metadata.
        if record['event_type'] == 'workflow_completed':
            record['data'].pop('retention_tracking_ms', None)
            record['data'].pop('execution_pass_count', None)
    output = asdict(result)
    output.pop('log_path')
    output.pop('attempts')  # The reference is the original single attempt.
    return records, visit(output)


def compare(tmp_path, task, *, fault=None, budget_kwargs=None, model_factory=ScriptedModelClient):
    original = workflow(tmp_path / 'old', model_factory())
    candidate = workflow(tmp_path / 'new', model_factory())
    budget1, budget2 = RunBudget(**(budget_kwargs or {})), RunBudget(**(budget_kwargs or {}))
    old = original._run_attempt(task, fault=fault, mode='unprotected', budget=budget1)
    new = Phase2Runner(candidate, task, fault=fault, budget=budget2).run()
    assert normalize(old) == normalize(new)
    assert budget1 == budget2
    old_metrics, new_metrics = summarize_trace(old.log_path), summarize_trace(new.log_path)
    for name in ('model_calls', 'tool_calls', 'failed_model_calls', 'failed_tool_calls',
                 'incomplete_model_calls', 'incomplete_tool_calls', 'total_tokens'):
        assert getattr(old_metrics, name) == getattr(new_metrics, name)
    return new


def test_all_clean_development_orders_equivalent(tmp_path):
    for task in workflow(tmp_path).list_task_ids():
        result = compare(tmp_path, task)
        assert result.check.passed, result.check.errors


@pytest.mark.parametrize('fault', default_faults(), ids=lambda f: f.fault_id)
def test_development_faults_equivalent(tmp_path, fault):
    result = compare(tmp_path, fault.case_id, fault=replace(fault, timeout_ms=0))
    assert result.fault_applied


@pytest.mark.parametrize('stage,surface,kind', [
    ('get_order_context', 'tool_response', 'timeout'),
    ('get_order_context', 'tool_response', 'malformed_json'),
    ('pricing_agent', 'artifact', 'timeout'),
    ('executor_agent', 'artifact', 'malformed_json'),
    ('reserve_inventory', 'tool_call', 'timeout'),
    ('update_order_status', 'tool_call', 'timeout'),
])
def test_extra_fault_surfaces_equivalent(tmp_path, stage, surface, kind):
    fault = FaultSpec('EXTRA', 'ORD-1001', stage, surface, kind, timeout_ms=0)
    result = compare(tmp_path, fault.case_id, fault=fault)
    assert result.fault_applied
    assert result.run_status == 'error'


@pytest.mark.parametrize('limits', [dict(max_model_calls=0), dict(max_model_calls=2),
                                   dict(max_tool_calls=0), dict(max_tool_calls=5)])
def test_budget_exhaustion_equivalent(tmp_path, limits):
    assert compare(tmp_path, 'ORD-1001', budget_kwargs=limits).error_type == 'BudgetExceeded'


def test_model_failure_equivalent(tmp_path):
    class BrokenModel(ScriptedModelClient):
        def generate(self, **kwargs):
            raise TypeError('model implementation defect')
    result = compare(tmp_path, 'ORD-1001', model_factory=BrokenModel)
    assert result.error_type == 'TypeError'


def test_wrong_case_rejected_before_logging(tmp_path):
    fault = default_faults()[0]
    other = next(task for task in workflow(tmp_path).list_task_ids() if task != fault.case_id)
    with pytest.raises(ValueError, match='does not match'):
        Phase2Runner(workflow(tmp_path), other, fault=fault)
    assert not list(tmp_path.rglob('*.jsonl'))


def test_reuse_same_ids_no_extra_calls_or_actions(tmp_path):
    runner = Phase2Runner(workflow(tmp_path), 'ORD-1001')
    runner.execute_pass()
    assert runner.run_status == 'completed'
    artifacts = dict(runner.active_artifacts)
    state = runner.state.snapshot()
    budget = deepcopy(runner.budget)
    runner.execute_pass()
    result = runner.finish()
    assert result.check.passed
    assert runner.budget == budget
    assert runner.state.snapshot() == state
    assert all(runner.active_artifacts[k] is v for k, v in artifacts.items())
    records = read_trace(result.log_path)
    reuse = [r for r in records if r['event_type'] == 'artifact_reused']
    assert {r['data']['artifact_id'] for r in reuse} == {a.artifact_id for a in artifacts.values()}
    assert len(reuse) == 5
    assert all(r['parent_ids'] == [r['data']['artifact_id']] for r in reuse)
    assert len({r['run_id'] for r in records}) == 1
    assert sum(r['event_type'] == 'workflow_started' for r in records) == 1
    assert sum(r['event_type'] == 'workflow_completed' for r in records) == 1
    assert len(list(tmp_path.rglob('*.jsonl'))) == 1
    trace_graph(records)
    with pytest.raises(RuntimeError, match='finalized'):
        runner.finish()
    with pytest.raises(RuntimeError, match='finalized'):
        runner.execute_pass()


def test_regeneration_uses_current_artifacts_not_old_closures(tmp_path):
    # Exercise stage reuse without introducing a recovery policy in Step 2.
    fault = replace(default_faults()[5], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault)
    runner.execute_stages()  # No writes yet.
    before = dict(runner.active_artifacts)
    affected = downstream_closure(trace_graph(read_trace(runner.logger.path)),
                                  {runner.injector.event_id})
    invalid = {stage for stage, artifact in before.items() if artifact.artifact_id in affected}
    assert invalid == {'pricing_agent', 'planning_agent', 'executor_agent'}
    for stage in invalid:
        del runner.active_artifacts[stage]
    runner.execute_pass()
    result = runner.finish()
    assert result.check.passed, result.check.errors
    assert runner.budget.model_calls == 8
    for stage in before:
        assert (runner.active_artifacts[stage].artifact_id != before[stage].artifact_id) == (stage in invalid)
    records = read_trace(result.log_path)
    graph = trace_graph(records)
    assert not ({a.artifact_id for a in result.artifacts} & downstream_closure(graph, {runner.injector.event_id}))
    assert sum(r['event_type'] == 'fault_injected' for r in records) == 1
    assert [a.stage for a in result.artifacts] == list(before)


def test_artifact_override_caches_only_exposed_result(tmp_path):
    fault = default_faults()[7]
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault)
    runner.execute_stages()
    records = read_trace(runner.logger.path)
    original = next(r['data']['artifact'] for r in records if r['event_type'] == 'agent_completed'
                    and r['stage'] == 'planning_agent')
    changed = next(r['data']['artifact'] for r in records if r['event_type'] == 'artifact_overridden')
    active = runner.active_artifacts['planning_agent']
    assert active.artifact_id == changed['artifact_id'] != original['artifact_id']
    assert active.value == changed['value'] != original['value']


def test_late_timeout_preserves_cursor_and_requires_restoration(tmp_path):
    fault = replace(default_faults()[9], timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault)
    runner.execute_pass()
    assert runner.error_type == 'TimeoutError'
    assert runner.action_cursor == 1 and runner.action_pending
    assert len(runner.active_artifacts) == 5
    assert runner.state.reservations and not runner.state.shipments
    snapshot, budget = runner.state.snapshot(), deepcopy(runner.budget)
    with pytest.raises(RuntimeError, match='Restore failed action'):
        runner.execute_pass()
    assert runner.error_type == 'TimeoutError'  # Do not overwrite original evidence.
    assert runner.state.snapshot() == snapshot and runner.budget == budget
    result = runner.finish()
    assert not result.check.passed
    trace_graph(read_trace(result.log_path))


def test_partial_mutation_failure_is_not_replayed(tmp_path, monkeypatch):
    real = FulfillmentTools.create_shipment
    def partial(self, action, **kwargs):
        real(self, action, **kwargs)
        raise TimeoutError('failure after write')
    monkeypatch.setattr(FulfillmentTools, 'create_shipment', partial)
    runner = Phase2Runner(workflow(tmp_path), 'ORD-1001')
    runner.execute_pass()
    assert runner.action_cursor == 1 and runner.action_pending
    assert runner.state.shipments  # Mutation happened before the exception.
    with pytest.raises(RuntimeError, match='Restore failed action'):
        runner.execute_pass()
    assert runner.action_cursor == 1


def test_replacement_executor_cannot_inherit_action_cursor(tmp_path):
    runner = Phase2Runner(workflow(tmp_path), 'ORD-1001')
    runner.execute_pass()
    assert runner.action_cursor == 3
    old = runner.active_artifacts['executor_agent']
    new = old.model_copy(update={'artifact_id': 'different-executor'})
    runner.active_artifacts['executor_agent'] = new
    with pytest.raises(RuntimeError, match='not the active artifact'):
        runner.execute_actions(old)
    with pytest.raises(RuntimeError, match='Reset action progress'):
        runner.execute_actions(new)
    del runner.active_artifacts['executor_agent']
    with pytest.raises(RuntimeError, match='Restore execution state'):
        runner.execute_stages()


def test_context_not_cached_on_failure(tmp_path):
    fault = FaultSpec('CONTEXT', 'ORD-1001', 'get_order_context', 'tool_response', 'timeout', timeout_ms=0)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault)
    runner.execute_pass()
    assert runner.order_context is None and runner.order_event_id is None
    assert not runner.active_artifacts
    # Explicit second pass is just a test of the runner primitive, not automatic recovery.
    runner.execute_pass()
    result = runner.finish()
    assert result.check.passed
    assert runner.budget.model_calls == 5
    records = read_trace(result.log_path)
    assert sum(r['event_type'] == 'fault_injected' for r in records) == 1
    trace_graph(records)


def test_empty_exception_still_marks_run_failed(tmp_path):
    class BrokenModel(ScriptedModelClient):
        def generate(self, **kwargs):
            raise RuntimeError()
    runner = Phase2Runner(workflow(tmp_path, BrokenModel()), 'ORD-1001')
    result = runner.run()
    assert result.run_status == 'error' and result.error_type == 'RuntimeError'
    assert not result.check.passed and result.recovery_detected


def test_corrupted_context_can_be_replaced_without_rerunning_independent_agents(tmp_path):
    fault = FaultSpec('CONTEXT', 'ORD-1001', 'get_order_context', 'tool_response',
                      'incorrect_result', changes={'order.order_id': 'WRONG'})
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault)
    runner.execute_stages()
    original_context = runner.order_event_id
    original = dict(runner.active_artifacts)
    affected = downstream_closure(trace_graph(read_trace(runner.logger.path)),
                                  {runner.injector.event_id})
    assert original_context in affected
    invalid = {stage for stage, artifact in original.items() if artifact.artifact_id in affected}
    assert invalid == {'planning_agent', 'executor_agent'}
    for stage in invalid:
        del runner.active_artifacts[stage]
    runner.order_context = runner.order_event_id = None
    runner.execute_pass()
    result = runner.finish()
    assert result.check.passed, result.check.errors
    assert runner.order_event_id != original_context
    assert runner.budget.model_calls == 7
    for stage in original:
        assert (runner.active_artifacts[stage].artifact_id != original[stage].artifact_id) == (stage in invalid)
    records = read_trace(result.log_path)
    affected = downstream_closure(trace_graph(records), {runner.injector.event_id})
    assert not ({a.artifact_id for a in result.artifacts} & affected)


def test_interrupted_later_stage_can_resume_without_resetting_budget(tmp_path):
    fault = FaultSpec('LATE-READ', 'ORD-1001', 'shipping_agent', 'tool_response',
                      'timeout', timeout_ms=0)
    budget = RunBudget(max_model_calls=4)
    runner = Phase2Runner(workflow(tmp_path), fault.case_id, fault=fault, budget=budget)
    runner.execute_pass()
    assert runner.error_type == 'TimeoutError'
    original = dict(runner.active_artifacts)
    assert set(original) == {'inventory_agent', 'pricing_agent'}
    assert budget.model_calls == 2
    runner.execute_pass()
    result = runner.finish()
    assert result.error_type == 'BudgetExceeded'
    assert not result.check.passed and budget.model_calls == 4
    assert all(runner.active_artifacts[k] is v for k, v in original.items())
    assert 'executor_agent' not in runner.active_artifacts
    records = read_trace(result.log_path)
    assert sum(r['event_type'] == 'fault_injected' for r in records) == 1
    assert summarize_trace(result.log_path).model_calls == 4
    trace_graph(records)
