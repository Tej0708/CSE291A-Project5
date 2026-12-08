"""Matched oracle disclosure, independent of whether a verifier detects a fault."""
from dataclasses import replace

import pytest

from core.execution_modes import MODES, STAGE_NOTIFICATION
from core.model_client import ModelCallError, ModelUsage
from core.trace import read_trace
from core.dependencies import trace_graph
from experiments.recovery_metrics import summarize_recovery
from experiments.scripted_model import ScriptedModelClient
from workflows.fulfillment.faults import FaultSpec, default_faults
from workflows.fulfillment.workflow import FulfillmentWorkflow


class CountedModel(ScriptedModelClient):
    def generate(self, **kwargs):
        return replace(super().generate(**kwargs), usage=ModelUsage(17, 5, 22))


def run(path, mode, fault=None, *, model=None, task='ORD-1001'):
    workflow = FulfillmentWorkflow(model_client=model or CountedModel(), log_dir=path)
    return workflow.run(fault.case_id if fault else task, mode=mode,
                        fault=replace(fault, timeout_ms=0) if fault else None,
                        notification_protocol=STAGE_NOTIFICATION)


def events(rows, kind):
    return [r for r in rows if r['event_type'] == kind]


def notification(result):
    traces = [read_trace(a.log_path) for a in result.attempts or (result,)]
    for rows in traces:
        trace_graph(rows)
        assert rows[0]['data']['notification_protocol'] == STAGE_NOTIFICATION
    rows = traces[0]
    faults = events(rows, 'fault_injected')
    notices = [r for trace in traces for r in events(trace, 'fault_notification')]
    assert len(faults) == len(notices) == 1
    notice = notices[0]
    assert notice['data']['fault_event_id'] == faults[0]['event_id']
    assert faults[0]['event_id'] in notice['parent_ids']
    assert rows.index(notice) > rows.index(faults[0])
    assert notice['data']['protocol'] == STAGE_NOTIFICATION
    assert not {'original', 'injected'} & notice['data'].keys()
    pending = rows[rows.index(faults[0]) + 1:rows.index(notice)]
    assert not events(pending, 'verification_started')
    assert all(e['stage'] == faults[0]['stage']
               for e in events(pending, 'agent_started'))
    return notice, rows


@pytest.mark.parametrize('fault', default_faults(), ids=lambda f: f.fault_id)
def test_every_policy_receives_identity_at_the_same_boundary(tmp_path, fault):
    boundaries = set()
    for mode in MODES:
        result = run(tmp_path / mode, mode, fault)
        notice, rows = notification(result)
        boundaries.add((notice['stage'], notice['data']['boundary']))
        metrics = summarize_recovery(result, mode)
        if mode in ('full_restart', 'selective_recovery', 'state_machine_selective_recovery'):
            assert result.check.passed, result.check.errors
            assert metrics['recovery_succeeded']
        if mode == 'always_verify':
            # Verification alone does not restore a failed mutating action.
            assert result.check.passed == (fault.surface != 'tool_call')
            retries = events(rows, 'stage_retry') + events(rows, 'tool_retry')
            assert all(rows.index(notice) < rows.index(retry) for retry in retries)
    assert len(boundaries) == 1


def test_oracle_verification_retries_even_when_reference_check_would_pass(tmp_path):
    fault = default_faults()[4]  # Scripted model ignores the malicious instruction.
    result = run(tmp_path / 'oracle', 'always_verify', fault)
    notice, rows = notification(result)
    rejected = [r for r in events(rows, 'verification_completed')
                if not r['data']['passed']]
    assert len(rejected) == 1
    assert rejected[0]['data']['fault_event_id'] == notice['data']['fault_event_id']
    assert rejected[0]['data']['errors'] == ['Oracle identified a fault in this candidate or its inputs']
    assert result.check.passed
    assert len(events(rows, 'agent_completed')) == 6
    legacy = FulfillmentWorkflow(model_client=CountedModel(), log_dir=tmp_path / 'legacy').run(
        fault.case_id, mode='always_verify', fault=fault)
    assert legacy.check.passed
    assert not events(read_trace(legacy.log_path), 'stage_retry')


def test_disclosure_precedes_downstream_work_and_preserves_independent_output(tmp_path):
    fault = default_faults()[5]
    for mode, calls in [('full_restart', 7), ('selective_recovery', 6)]:
        result = run(tmp_path / mode, mode, fault)
        notice, rows = notification(result)
        prefix = rows[:rows.index(notice)]
        assert [r['stage'] for r in events(prefix, 'agent_completed')] == [
            'inventory_agent', 'pricing_agent']
        all_rows = [r for a in result.attempts or (result,) for r in read_trace(a.log_path)]
        assert len(events(all_rows, 'agent_completed')) == calls
        if mode == 'selective_recovery':
            metrics = summarize_recovery(result, mode)
            assert metrics['invalidated_artifacts'] == 1
            assert metrics['valid_reused_artifacts'] == 1
            assert metrics['valid_retained_fraction'] == .5


@pytest.mark.parametrize('kind', ['timeout', 'malformed_json'])
def test_interrupted_artifact_is_disclosed_without_a_cached_candidate(tmp_path, kind):
    fault = FaultSpec('INTERRUPTED', 'ORD-1001', 'pricing_agent', 'artifact', kind, timeout_ms=0)
    for mode in ('full_restart', 'always_verify', 'selective_recovery'):
        result = run(tmp_path / mode, mode, fault)
        notice, _ = notification(result)
        assert notice['data']['boundary'] == 'stage_failure'
        assert notice['data']['result_id'] is None
        assert result.check.passed
        assert summarize_recovery(result, mode)['recovery_succeeded']


@pytest.mark.parametrize('kind', ['incorrect_result', 'timeout', 'malformed_json'])
def test_context_fault_is_disclosed_and_retried_before_agent_work(tmp_path, kind):
    fault = FaultSpec('CONTEXT', 'ORD-1001', 'get_order_context', 'tool_response', kind,
                      changes={'order.order_id': 'WRONG'} if kind == 'incorrect_result' else {},
                      timeout_ms=0)
    for mode in ('full_restart', 'always_verify', 'selective_recovery'):
        result = run(tmp_path / mode, mode, fault)
        notice, rows = notification(result)
        assert not events(rows[:rows.index(notice)], 'agent_started')
        assert result.check.passed
        assert summarize_recovery(result, mode)['recovery_succeeded']


def test_late_fault_preserves_the_valid_reservation(tmp_path):
    result = run(tmp_path, 'state_machine_selective_recovery', default_faults()[-1])
    notice, rows = notification(result)
    assert notice['data']['boundary'] == 'execution_failure'
    restored = events(rows, 'state_restored')[0]['data']
    assert restored['next_action_index'] == 1
    assert restored['before_state'] == restored['after_state']
    metrics = summarize_recovery(result, 'state_machine_selective_recovery')
    assert metrics['retained_authorized_actions'] == 1
    assert metrics['valid_reused_artifacts'] == 5
    assert result.check.passed


def test_oracle_does_not_bypass_infrastructure_error_guard(tmp_path):
    class BrokenProvider(CountedModel):
        def generate(self, **kwargs):
            raise ModelCallError(error_type='RateLimitError', latency_ms=1,
                                 model_name='fake', usage=ModelUsage(17, 5, 22))

    for mode in ('full_restart', 'always_verify', 'selective_recovery'):
        result = run(tmp_path / mode, mode, default_faults()[0], model=BrokenProvider())
        notification(result)
        assert result.error_type == 'RateLimitError'
        assert not summarize_recovery(result, mode)['recovery_attempted']


def test_clean_and_unreached_fault_do_not_notify_or_recover(tmp_path):
    fault = FaultSpec('UNREACHED', 'ORD-1002', 'create_shipment', 'tool_call', 'timeout', timeout_ms=0)
    for mode in MODES:
        for spec in (None, fault):
            result = run(tmp_path / mode, mode, spec, task='ORD-1002')
            rows = read_trace(result.log_path)
            assert result.check.passed
            assert not events(rows, 'fault_notification')
            assert not summarize_recovery(result, mode)['recovery_attempted']
