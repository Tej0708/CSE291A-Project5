"""Strong deterministic verifier using business records, never evaluation labels."""
import time

from .validation import differences, reference_artifacts


class VerificationError(RuntimeError):
    pass


def verify_artifact(dataset, initial_state, task_id, artifact, logger, *, fault_event_id=None):
    started = time.perf_counter()
    event = logger.log('verification_started', stage=artifact.stage,
                       parent_ids=[artifact.artifact_id])
    errors = differences(artifact.value, reference_artifacts(dataset, initial_state, task_id)[artifact.stage])
    if fault_event_id is not None:
        errors.append('Oracle identified a fault in this candidate or its inputs')
    logger.log('verification_completed', stage=artifact.stage, data={
        'verification_call_id': event, 'passed': not errors, 'errors': errors,
        **({'fault_event_id': fault_event_id} if fault_event_id else {}),
        'latency_ms': (time.perf_counter() - started) * 1000,
    }, parent_ids=[event, artifact.artifact_id] + ([fault_event_id] if fault_event_id else []))
    return not errors
