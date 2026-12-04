"""Oracle-triggered dependency invalidation and per-action state recovery.

Only the injected event identity is used, never its original/injected values.
The simulated state is isolated to one order; no real external effects are undone.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import time

from core.dependencies import downstream_closure, trace_graph
from core.trace import read_trace
from .models import ExecutionDecision


class RecoveryStateError(RuntimeError):
    """Recovery cannot establish a consistent execution checkpoint."""


@dataclass(frozen=True)
class ActionCheckpoint:
    snapshot: dict[str, Any]
    next_action_index: int
    executor_id: str | None
    last_write_event_id: str | None
    checkpoint_event_id: str


def select_action_checkpoint(runner, records, affected, *, executor_invalid):
    """Return the valid action prefix's checkpoint, or None if no rollback is needed.

    Tool events carry full snapshots; action audits bind them to the originating
    Executor and index. Reconstruct only the prefix, never replay invalid writes.
    A replaced Executor invalidates the entire old action list conservatively.
    """
    initial = runner.initial.snapshot()
    if (not records or records[0]['event_type'] != 'workflow_started'
            or records[0]['data'].get('initial_state') != initial):
        raise RecoveryStateError('Initial checkpoint disagrees with execution history')
    if executor_invalid:
        # Includes empty/malformed action lists and errors before the first write.
        return ActionCheckpoint(initial, 0, None, None, records[0]['event_id'])

    audits = [row for row in records if row['event_type'] == 'action_audited']
    starts, terminals, rejections = {}, {}, {}
    for row in records:
        if row['event_type'] == 'transition_rejected':
            audit_id = row['data'].get('audit_event_id')
            rejections.setdefault(audit_id, []).append(row)
        if row['event_type'] == 'tool_started':
            audit_id = row['data'].get('audit_event_id')
            if audit_id is not None:
                starts.setdefault(audit_id, []).append(row)
        if row['event_type'] in ('tool_completed', 'tool_failed', 'tool_duplicate_ignored'):
            audit_id = row['data'].get('audit_event_id')
            if audit_id is not None:
                terminals.setdefault(audit_id, []).append(row)

    snapshot = initial
    last_write = None
    checkpoint_id = records[0]['event_id']
    executor_id = runner.action_executor_id
    actions = []
    if executor_id is not None:
        executor = runner.active_artifacts.get(runner.agents.executor.name)
        if executor is None or executor.artifact_id != executor_id:
            raise RecoveryStateError('Action history belongs to an inactive Executor')
        actions = ExecutionDecision.model_validate(executor.value).actions
    for index, audit in enumerate(audits):
        audit_id = audit['event_id']
        if (index >= len(actions) or audit['data'].get('action_index') != index
                or executor_id not in audit['parent_ids']
                or audit['data'].get('action') != actions[index].model_dump(mode='json')
                or audit['stage'] != actions[index].tool):
            raise RecoveryStateError('Action audit does not match the active execution plan')
        outcomes = terminals.get(audit_id, [])
        action_starts = starts.get(audit_id, [])
        rejected = rejections.get(audit_id, [])
        if rejected:
            # A guard rejection is evidence of *no dispatch*, not a failed
            # tool call. It must be the final, pending action with no writes.
            if len(rejected) != 1 or action_starts or outcomes:
                raise RecoveryStateError('Ambiguous transition rejection evidence')
            rejection = rejected[0]
            data = rejection['data']
            if (not runner.enforce_transitions or rejection['stage'] != audit['stage']
                    or data.get('executor_id') != executor_id
                    or data.get('action_index') != index
                    or data.get('action') != audit['data']['action']
                    or data.get('attempt') != audit['data'].get('attempt')
                    or not data.get('errors')
                    or not {audit_id, executor_id} <= set(rejection['parent_ids'])
                    or (last_write is not None and last_write not in rejection['parent_ids'])
                    or index != len(audits) - 1 or index != runner.action_cursor
                    or not runner.action_pending or runner.error_type != 'StateTransitionRejected'
                    or runner.state.snapshot() != snapshot
                    or runner.tools.last_write_event_id != last_write):
                raise RecoveryStateError('Transition rejection disagrees with retained action history')
            if audit_id not in affected and rejection['event_id'] not in affected:
                raise RecoveryStateError('Rejected action outside the invalidated dependency set')
            return ActionCheckpoint(snapshot, index, executor_id, last_write, checkpoint_id)
        # With the original tools, each dispatch has one terminal event. Do not
        # silently reuse an ambiguous or incomplete record as a valid checkpoint.
        if len(outcomes) != 1:
            raise RecoveryStateError('Missing or ambiguous action completion evidence')
        if len(action_starts) != 1:
            raise RecoveryStateError('Missing or ambiguous action start evidence')
        start = action_starts[0]
        outcome = outcomes[0]
        data = outcome['data']
        # An audit ID alone does not establish that the recorded operation is
        # the one we intended to retain. Cross-check its invocation and result.
        if (start['stage'] != audit['stage'] or outcome['stage'] != audit['stage']
                or start['data'].get('arguments') != audit['data']['action']
                or not {audit_id, executor_id} <= set(start['parent_ids'])
                or data.get('tool_call_id') != start['event_id']
                or not {audit_id, executor_id, start['event_id']} <= set(outcome['parent_ids'])
                or (outcome['event_type'] != 'tool_duplicate_ignored'
                    and data.get('arguments') != audit['data']['action'])):
            raise RecoveryStateError('Action completion does not match its audit and invocation')
        if audit_id in affected or outcome['event_id'] in affected:
            if index > runner.action_cursor:
                raise RecoveryStateError('Affected action lies beyond execution progress')
            if data.get('mutates_state') and data.get('before_state') != snapshot:
                raise RecoveryStateError('Affected action checkpoint disagrees with retained prefix')
            return ActionCheckpoint(snapshot, index, executor_id, last_write, checkpoint_id)
        if outcome['event_type'] == 'tool_failed' or index >= runner.action_cursor:
            raise RecoveryStateError('Unresolved action outside the invalidated dependency set')
        if outcome['event_type'] == 'tool_completed':
            if (not data.get('mutates_state') or data.get('before_state') != snapshot
                    or (last_write is not None and last_write not in outcome['parent_ids'])):
                raise RecoveryStateError('Retained action checkpoint chain is inconsistent')
            snapshot = data.get('after_state')
            if not isinstance(snapshot, dict):
                raise RecoveryStateError('Missing retained action state')
            last_write = checkpoint_id = outcome['event_id']
        elif outcome['event_type'] != 'tool_duplicate_ignored':
            raise RecoveryStateError('Unsupported action completion')

    if (runner.action_pending or runner.action_cursor != len(audits)
            or runner.tools.last_write_event_id != last_write
            or runner.state.snapshot() != snapshot):
        raise RecoveryStateError('Execution state disagrees with action history')
    return None


def recover_known_fault(runner, fault_event_id):
    """Invalidate dependent outputs, restore state and perform one recovery pass."""
    started = time.perf_counter()
    records = read_trace(runner.logger.path)
    trace_read_ms = (time.perf_counter() - started) * 1000
    dependency_started = time.perf_counter()
    edges = trace_graph(records)
    if not any(row['event_id'] == fault_event_id and row['event_type'] == 'fault_injected'
               for row in records):
        raise RecoveryStateError('Recovery root is not a recorded injected fault')
    active_ids = {artifact.artifact_id for artifact in runner.active_artifacts.values()}
    if not active_ids <= edges.keys() or (runner.order_event_id is not None
                                         and runner.order_event_id not in edges):
        raise RecoveryStateError('Active results are missing from the dependency graph')
    affected = downstream_closure(edges, {fault_event_id})
    dependency_ms = (time.perf_counter() - dependency_started) * 1000
    # Only active versions can be reused. Historical overwritten artifacts stay
    # in the trace for accounting, not as candidates for regeneration.
    invalid = {stage: artifact.artifact_id for stage, artifact in runner.active_artifacts.items()
               if artifact.artifact_id in affected}
    retained = {stage: artifact.artifact_id for stage, artifact in runner.active_artifacts.items()
                if stage not in invalid}
    executor_invalid = runner.agents.executor.name in invalid
    checkpoint_started = time.perf_counter()
    checkpoint = select_action_checkpoint(runner, records, affected,
                                          executor_invalid=executor_invalid)
    invalidate_context = runner.order_event_id in affected
    # Prepare all decisions before modifying active execution state. If restore
    # rejects the snapshot, do not claim that any artifact was invalidated.
    restoration = None
    if checkpoint is not None:
        before = runner.state.snapshot()
        previous_cursor = runner.action_cursor
        previous_executor = runner.action_executor_id
        runner.state.restore(checkpoint.snapshot)
        runner.tools.last_write_event_id = checkpoint.last_write_event_id
        runner.action_cursor = checkpoint.next_action_index
        runner.action_executor_id = checkpoint.executor_id
        runner.action_pending = False
        after = runner.state.snapshot()
        restoration = {
            'checkpoint_event_id': checkpoint.checkpoint_event_id,
            'before_state': before, 'after_state': after,
            'state_changed': before != after,
            'previous_action_cursor': previous_cursor,
            'next_action_index': checkpoint.next_action_index,
            'previous_executor_id': previous_executor,
            'executor_id': checkpoint.executor_id,
            'last_write_event_id': checkpoint.last_write_event_id,
        }
    checkpoint_ms = (time.perf_counter() - checkpoint_started) * 1000
    for stage in invalid:
        del runner.active_artifacts[stage]
    if invalidate_context:
        runner.order_context = runner.order_event_id = None
    runner.logger.log('artifacts_invalidated', data={
        'invalidated_artifact_ids': list(invalid.values()),
        'retained_artifact_ids': list(retained.values()),
        'invalidated_stages': list(invalid), 'order_context_invalidated': invalidate_context,
        'affected_dependency_ids': sorted(affected),
    }, parent_ids=[fault_event_id])
    if restoration is not None:
        runner.logger.log('state_restored', data=restoration,
                          parent_ids=[checkpoint.checkpoint_event_id, fault_event_id])
    runner.logger.log('recovery_bookkeeping_completed', data={
        'latency_ms': (time.perf_counter() - started) * 1000,
        'trace_read_ms': trace_read_ms, 'dependency_ms': dependency_ms,
        'checkpoint_ms': checkpoint_ms,
    })
    runner.execute_pass()


def run_selective_recovery(runner):
    """Use the same post-attempt oracle trigger and retry policy as full restart."""
    runner.execute_pass()
    detected = runner.injector.applied
    fault_id = runner.injector.event_id
    runner.logger.log('failure_detection_completed', data={
        'detected': detected, 'errors': [], 'latency_ms': 0,
        'error_type': runner.error_type, 'policy': 'oracle_fault_applied',
        'fault_event_id': fault_id,
    })
    if not detected or not runner.workflow._retryable(runner.error_type):
        return
    started = time.perf_counter()
    recovery_id = runner.logger.log('recovery_started', data={
        'fault_event_id': fault_id, 'initial_run_status': runner.run_status,
        'initial_error_type': runner.error_type, 'initial_error': runner.error,
        'initial_failed_stage': runner.failed_stage,
    }, parent_ids=[fault_id])
    try:
        recover_known_fault(runner, fault_id)
    except Exception as exc:
        # Keep the failure visible, never fall back to a hidden full restart.
        runner.run_status = 'error'
        runner.error = str(exc)
        runner.error_type = getattr(exc, 'error_type', type(exc).__name__)
        runner.failed_stage = 'selective_recovery'
    runner.logger.log('recovery_finished', data={
        'run_status': runner.run_status, 'error_type': runner.error_type,
        'error': runner.error, 'latency_ms': (time.perf_counter() - started) * 1000,
    }, parent_ids=[recovery_id])
