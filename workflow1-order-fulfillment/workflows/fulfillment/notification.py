"""Experiment-supplied fault identity, separate from detection and repair.

The shared boundary is the affected agent's candidate output (or failure),
the initial order-context read, or a mutating action failure. For a corrupted
agent input, that agent runs before disclosure; downstream agents have not run.
Only identity is disclosed, never the injector's original or replacement value.
"""

from core.execution_modes import (LEGACY_NOTIFICATION, STAGE_NOTIFICATION,
                                  NOTIFICATION_PROTOCOLS)


class OracleFaultNotified(RuntimeError):
    """Stop this pass so its recovery policy can act on the supplied identity."""


class FaultNotifier:
    def __init__(self, injector, logger, protocol):
        if protocol not in NOTIFICATION_PROTOCOLS:
            raise ValueError(f'Unknown fault notification protocol: {protocol}')
        self.injector = injector
        self.logger = logger
        self.protocol = protocol
        self.notification_id = None

    def publish(self, boundary, *, stage, result_id=None):
        """Disclose one committed injection once, to any selected policy."""
        if (self.protocol != STAGE_NOTIFICATION or not self.injector.applied
                or self.notification_id is not None):
            return None
        fault_id = self.injector.event_id
        self.notification_id = self.logger.log(
            'fault_notification', stage=stage,
            data={'protocol': self.protocol, 'fault_event_id': fault_id,
                  'boundary': boundary, 'result_id': result_id},
            parent_ids=[fault_id] + ([result_id] if result_id else []))
        return fault_id
