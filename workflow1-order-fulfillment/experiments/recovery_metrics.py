"""Trial-level recovery evidence, separate from execution and final evaluation.

Counts describe recorded work, not a guarantee that an artifact is correct.
The first recovery boundary is the denominator for retained work. Local
verification retries implicitly retain accepted artifacts; selective recovery
records explicit reuse. A missing measurement is None, not a measured zero.
"""
from collections import Counter
import math

from core.dependencies import downstream_closure, trace_graph
from core.execution_modes import MODES, ENFORCEMENT_MODES, PHASE2_MODES, SELECTIVE_MODES
from core.trace import read_trace
from .metrics import _sum_latency, _timing, summarize_trace

ORACLE_RECOVERY_LATENCY_SCOPE = 'through_final_validation'

# Stable export schema: these are the 17 agreed Step 7 measurements.
RECOVERY_FIELDS = (
    'execution_pass_count', 'recovery_attempted', 'recovery_succeeded',
    'recovery_latency_ms', 'artifacts_before_recovery', 'invalidated_artifacts',
    'retained_artifacts', 'reused_artifacts', 'valid_reused_artifacts',
    'invalid_reused_artifacts', 'valid_retained_fraction',
    'retained_authorized_actions', 'replayed_completed_actions',
    'transitions_rejected', 'transition_validation_ms',
    'retention_tracking_ms', 'recovery_bookkeeping_ms',
)


def _events(records, *kinds):
    return [r for r in records if r['event_type'] in kinds]


def _one(records, kind):
    rows = _events(records, kind)
    if len(rows) > 1:
        raise ValueError(f'Expected at most one {kind} event')
    return rows[0] if rows else None


def _artifact_ids(records):
    return {r['data']['artifact']['artifact_id']: r['stage'] for r in records
            if r['event_type'] in ('agent_completed', 'artifact_overridden')}


def _active_before(records):
    """Reconstruct the exposed, completed stage outputs before an oracle retry."""
    active = {}
    for row in records:
        if row['event_type'] in ('agent_completed', 'artifact_overridden'):
            active[row['stage']] = row['data']['artifact']['artifact_id']
        elif row['event_type'] == 'fault_injected':
            schedule = row['data']['schedule']
            if (schedule['surface'] == 'artifact'
                    and schedule['fault_type'] in {'timeout', 'malformed_json'}):
                active.pop(row['stage'], None)
    return set(active.values())


def _latency(data, key):
    value = data.get(key)
    if value is not None and (not math.isfinite(value) or value < 0):
        raise ValueError(f'Invalid {key}')
    return value


def _action_work(before, after, restoration, *, restarted, retained_by_recovery):
    """Successful writes are counted by event ID, not just tool name.

    A replay is a subsequent dispatch of a tool whose earlier successful write
    was rolled back (not necessarily with identical arguments). No guard
    rejection is a tool call.
    """
    completed = [r for r in _events(before, 'tool_completed')
                 if r['data'].get('mutates_state')]
    if restarted or not retained_by_recovery:
        retained = []
    elif restoration is None:
        retained = completed
    else:
        last = restoration['data']['last_write_event_id']
        ids = [r['event_id'] for r in completed]
        if last is not None and last not in ids:
            raise ValueError('Retained write is missing from initial action history')
        retained = completed[:ids.index(last) + 1] if last is not None else []
    retained_ids = {r['event_id'] for r in retained}
    # When bookkeeping fails before applying a recovery decision, no rollback
    # or retention is credited. The original effects are still in the trace.
    rolled_back = ([r for r in completed if r['event_id'] not in retained_ids]
                   if restarted or restoration is not None else [])
    audits = {r['event_id']: r for r in _events(before, 'action_audited')}
    dispatches = Counter(r['stage'] for r in _events(after, 'tool_started')
                         if r['data'].get('mutates_state'))
    replayed = Counter(r['stage'] for r in rolled_back) & dispatches
    return {
        'retained_authorized_actions': sum(
            audits.get(r['data'].get('audit_event_id'), {}).get('data', {}).get('authorized') is True
            for r in retained),
        'replayed_completed_actions': sum(replayed.values()),
    }


def _enforcement(records, enabled, *, completed):
    checks = _events(records, 'transition_allowed', 'transition_rejected')
    rejected = _events(checks, 'transition_rejected')
    completion = _events(records, 'completion_validated', 'completion_rejected')
    audits = {r['event_id']: r for r in _events(records, 'action_audited')}
    dispatched = {r['data'].get('audit_event_id') for r in _events(records, 'tool_started')
                  if r['data'].get('mutates_state')}
    seen = set()
    if not enabled and (checks or completion):
        raise ValueError('Unexpected state-machine validation in non-enforcing mode')
    for row in checks:
        data = row['data']
        aid = data['audit_event_id']
        if aid not in audits or aid in seen or aid not in row['parent_ids']:
            raise ValueError('Missing or duplicate transition audit')
        seen.add(aid)
        if (data['action'] != audits[aid]['data']['action']
                or data['errors'] != data['policy_errors'] + data['lifecycle_errors']
                or bool(data['policy_errors']) != (audits[aid]['data']['authorized'] is False)
                or bool(data['errors']) != (row['event_type'] == 'transition_rejected')
                or (row['event_type'] == 'transition_rejected' and aid in dispatched)):
            raise ValueError('Transition decision disagrees with action evidence')
    # Every dispatch must have passed a guard. An unexpected exception during
    # validation may leave an audit without a decision, but cannot dispatch it.
    if enabled and (not dispatched <= seen or (completed and seen != audits.keys())):
        raise ValueError('Missing state-machine decision for audited action')
    return {
        'transitions_rejected': len(rejected),
        'transition_validation_ms': _sum_latency(checks + completion),
    }


def summarize_recovery(result, mode):
    """Measure one logical trial, regardless of whether it uses one or two traces.

    Call after finish()/independent checking. Phase 1 baselines are supported
    without requiring new trace fields. Retention uses IDs present before the
    first recovery, not the number of final outputs. Local retry reuse is
    inferred from later computational dependencies, not a fabricated reuse log.
    """
    if mode not in MODES:
        raise ValueError(f'Unknown mode: {mode}')
    attempts = result.attempts or (result,)
    traces = [read_trace(a.log_path) for a in attempts]
    if any(not rows for rows in traces):
        raise ValueError('Empty recovery trace')
    graphs = [trace_graph(rows) for rows in traces]
    if len(traces) > 1 and (mode != 'full_restart' or len(traces) != 2):
        raise ValueError('Unexpected number of traces for recovery mode')
    rows = traces[0]
    start = _one(rows, 'recovery_started')
    finish = _one(rows, 'recovery_finished')
    invalidation = _one(rows, 'artifacts_invalidated')
    restoration = _one(rows, 'state_restored')
    bookkeeping = _one(rows, 'recovery_bookkeeping_completed')
    if (finish or invalidation or restoration or bookkeeping) and not start:
        raise ValueError('Recovery evidence without a recovery start')
    if start and mode not in SELECTIVE_MODES:
        raise ValueError('Unexpected selective recovery interval')
    restarted = len(traces) == 2
    local_retries = _events(rows, 'stage_retry', 'tool_retry')
    attempted = restarted or start is not None or bool(local_retries)
    boundary = start or (local_retries[0] if local_retries else None)
    before = rows[:rows.index(boundary)] if boundary else rows if restarted else []
    after = traces[1] if restarted else rows[rows.index(boundary) + 1:] if boundary else []
    before_ids = _artifact_ids(before)
    final_ids = {a.artifact_id: a.stage for a in result.artifacts}
    if not final_ids.keys() <= graphs[-1].keys():
        raise ValueError('Final artifact missing from execution trace')
    pre = set()
    retained = set()
    reused = set()
    invalidated = set()
    if restarted:
        pre = {a.artifact_id for a in attempts[0].artifacts}
    elif start:
        if invalidation:
            data = invalidation['data']
            invalidated = set(data['invalidated_artifact_ids'])
            retained = set(data['retained_artifact_ids'])
            pre = invalidated | retained
            if (invalidated & retained or not pre <= before_ids.keys()
                    or len(pre) != len(data['invalidated_artifact_ids']) + len(data['retained_artifact_ids'])
                    or pre != _active_before(before)
                    or retained != (pre & final_ids.keys())):
                raise ValueError('Invalid artifact partition')
            tainted = downstream_closure(graphs[0], {start['data']['fault_event_id']})
            if retained & tainted or not invalidated <= tainted:
                raise ValueError('Artifact partition disagrees with fault dependencies')
        else:
            # Recovery failed before invalidation committed. No reuse credited.
            pre = _active_before(before)
        reuse_events = _events(after, 'artifact_reused')
        reused = {r['data']['artifact_id'] for r in reuse_events}
        if not reused <= retained or any(
                r['data']['artifact_id'] not in r['parent_ids']
                or r['stage'] != before_ids[r['data']['artifact_id']] for r in reuse_events):
            raise ValueError('Unsubstantiated artifact reuse')
    elif local_retries:
        # Only successfully verified artifacts were available to this baseline
        # at its first retry. Do not count the rejected output as retained.
        pre = {key for row in _events(before, 'verification_completed')
               if row['data'].get('passed') is True for key in row['parent_ids']
               if key in before_ids}
        retained = pre & final_ids.keys()
        later_calls = {r['event_id'] for r in _events(after, 'agent_started', 'tool_started')}
        reused = {key for key in retained
                  if downstream_closure(graphs[0], {key}) & later_calls}
    if not pre <= before_ids.keys():
        raise ValueError('Pre-recovery artifact not found in initial trace')
    # Independent stage checks are tied to final IDs, not just a stage name
    # that might have been regenerated. Failed/missing checks remain unknown.
    def validity(ids):
        outcomes = [result.stage_checks[final_ids[key]].passed
                    if key in final_ids and final_ids[key] in result.stage_checks else None
                    for key in ids]
        return outcomes.count(True), outcomes.count(False), outcomes.count(None)
    valid, invalid, _ = validity(reused)
    valid_retained, _, unknown_retained = validity(retained)
    measured = [summarize_trace(a.log_path) for a in attempts]
    recovery_ms = (sum(m.e2e_latency_ms for m in measured[1:])
                   + sum(m.repair_latency_ms for m in measured))
    if start:
        recovery_ms = _timing(rows, include_final_validation=True)[1]
    all_rows = [r for trace in traces for r in trace]
    terminal = _one(traces[-1], 'workflow_completed')
    terminal_data = terminal['data'] if terminal else {}
    book_data = bookkeeping['data'] if bookkeeping else {}
    # For old Phase 2 traces, instrumentation was not recorded. A failed
    # bookkeeping interval also has unknown partial cost, never zero.
    tracking_ms = (_latency(terminal_data, 'retention_tracking_ms')
                   if mode in PHASE2_MODES else 0.0)
    def book_time(key):
        return _latency(book_data, key) if start else 0.0
    passes = (terminal_data.get('execution_pass_count') if mode in PHASE2_MODES
              else len(traces))
    if passes is not None and (type(passes) is not int or passes not in (1, 2)):
        raise ValueError('Invalid execution pass count')
    actions = _action_work(before, after, restoration, restarted=restarted,
                           retained_by_recovery=bool(invalidation or local_retries))
    return {
        'execution_pass_count': passes,
        'recovery_attempted': attempted,
        'recovery_succeeded': (result.check.passed and result.run_status == 'completed') if attempted else None,
        'recovery_latency_ms': recovery_ms,
        'artifacts_before_recovery': len(pre),
        'invalidated_artifacts': len(invalidated),
        'retained_artifacts': len(retained),
        'reused_artifacts': len(reused),
        'valid_reused_artifacts': valid,
        'invalid_reused_artifacts': invalid,
        'valid_retained_fraction': valid_retained / len(pre) if pre and not unknown_retained else None,
        **actions,
        'retention_tracking_ms': tracking_ms,
        'recovery_bookkeeping_ms': book_time('latency_ms'),
        **_enforcement(all_rows, mode in ENFORCEMENT_MODES,
                       completed=result.run_status == 'completed'),
    }
