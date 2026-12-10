from dataclasses import replace

import pytest

from core.dependencies import downstream_closure, trace_graph
from core.trace import read_trace
from experiments.propagation import trace_graph as propagation_trace_graph
from experiments.scripted_model import ScriptedModelClient
from workflows.fulfillment.faults import default_faults
from workflows.fulfillment.workflow import FulfillmentWorkflow


def event(event_id, parents=(), artifact=None):
    return {
        'event_id': event_id,
        'parent_ids': list(parents),
        'data': {'artifact': artifact} if artifact else {},
    }


def artifact(artifact_id, sources):
    return {'artifact_id': artifact_id,
            'sources': [{'source_id': source} for source in sources]}


def test_trace_graph_combines_event_parents_and_artifact_sources():
    records = [event('read'), event('other_read'),
               event('agent', ['read'], artifact('output', ['other_read'])),
               event('consumer', ['output']), event('independent')]
    edges = trace_graph(records)
    assert edges['output'] == {'agent', 'other_read'}
    assert downstream_closure(edges, {'read'}) == {'read', 'agent', 'output', 'consumer'}
    assert downstream_closure(edges, {'other_read'}) == {'other_read', 'output', 'consumer'}
    assert downstream_closure(edges, {'read', 'independent'}) == {
        'read', 'agent', 'output', 'consumer', 'independent'}
    assert downstream_closure(edges, set()) == set()
    assert propagation_trace_graph is trace_graph


def test_unknown_root_fails_closed():
    with pytest.raises(ValueError, match='Unknown dependency root'):
        downstream_closure({'existing': set()}, {'missing'})


@pytest.mark.parametrize('records', [
    [event('a'), event('a')],
    [event('a', ['missing'])],
    [event('a', ['b']), event('b')],
    [event('a', artifact=artifact('a', []))],
    [event('a', artifact=artifact('out', ['missing']))],
    [event('a', artifact=artifact('out', ['later'])), event('later')],
    [event('a', artifact=artifact('out', [])), event('out')],
])
def test_invalid_graph_rejected(records):
    with pytest.raises(ValueError):
        trace_graph(records)


@pytest.mark.parametrize('index', range(10))
def test_real_fault_trace_matches_original_traversal(tmp_path, index):
    fault = replace(default_faults()[index], timeout_ms=0)
    workflow = FulfillmentWorkflow(model_client=ScriptedModelClient(), log_dir=tmp_path)
    result = workflow.run(fault.case_id, fault=fault)
    records = read_trace(result.log_path)
    roots = {r['event_id'] for r in records if r['event_type'] == 'fault_injected'}
    assert len(roots) == 1
    edges = trace_graph(records)
    # Compare against the fixed-point traversal used in Phase 1.
    expected = set(roots)
    while True:
        following = expected | {node for node, parents in edges.items() if parents & expected}
        if following == expected:
            break
        expected = following
    assert downstream_closure(edges, roots) == expected


@pytest.mark.parametrize('index, expected_stages', [
    (5, {'pricing_agent', 'planning_agent', 'executor_agent'}),
    (6, {'shipping_agent', 'planning_agent', 'executor_agent'}),
    (7, {'planning_agent', 'executor_agent'}),
    (8, {'executor_agent'}),
    (9, set()),
])
def test_fault_closure_preserves_independent_artifacts(tmp_path, index, expected_stages):
    fault = replace(default_faults()[index], timeout_ms=0)
    workflow = FulfillmentWorkflow(model_client=ScriptedModelClient(), log_dir=tmp_path)
    result = workflow.run(fault.case_id, fault=fault)
    records = read_trace(result.log_path)
    root = next(r['event_id'] for r in records if r['event_type'] == 'fault_injected')
    affected = downstream_closure(trace_graph(records), {root})
    assert {a.stage for a in result.artifacts if a.artifact_id in affected} == expected_stages
    if index == 9:
        reservation = next(r for r in records if r['event_type'] == 'tool_completed'
                           and r['stage'] == 'reserve_inventory')
        failed = next(r for r in records if r['event_type'] == 'tool_failed'
                      and r['stage'] == 'create_shipment')
        assert reservation['event_id'] not in affected
        assert failed['event_id'] in affected
