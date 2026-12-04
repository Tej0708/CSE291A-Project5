"""Optional pre-dispatch enforcement for the simulated fulfillment lifecycle.

Phases are derived from actual state, not a second mutable state variable.
The controller never changes state, retries work, or identifies injected faults.
Existing tool safeguards and policy auditing remain in every execution mode.
"""
from dataclasses import dataclass
from enum import Enum

from .models import ToolAction, UpdateOrderStatusAction
from .state import FulfillmentState


class FulfillmentPhase(str, Enum):
    READY = 'ready'
    RESERVED = 'inventory_reserved'
    SHIPPED = 'shipment_created'
    FULFILLED = 'fulfilled'
    REJECTED = 'rejected'
    INCONSISTENT = 'inconsistent'


TERMINAL_PHASES = {FulfillmentPhase.FULFILLED, FulfillmentPhase.REJECTED}
REJECTED_STATUSES = {'rejected_insufficient_stock', 'rejected_shipping_constraint'}
ALLOWED_TRANSITIONS = {
    (FulfillmentPhase.READY, 'reserve_inventory'): FulfillmentPhase.RESERVED,
    (FulfillmentPhase.RESERVED, 'create_shipment'): FulfillmentPhase.SHIPPED,
    (FulfillmentPhase.SHIPPED, 'fulfilled'): FulfillmentPhase.FULFILLED,
    (FulfillmentPhase.READY, 'rejected'): FulfillmentPhase.REJECTED,
}
REQUESTED_PHASES = {
    'reserve_inventory': FulfillmentPhase.RESERVED,
    'create_shipment': FulfillmentPhase.SHIPPED,
    'fulfilled': FulfillmentPhase.FULFILLED,
    'rejected': FulfillmentPhase.REJECTED,
}


class StateTransitionRejected(RuntimeError):
    """A proposed action was blocked before any tool dispatch."""


class IncompleteFulfillmentError(RuntimeError):
    """Execution ended without reaching a permitted terminal phase."""


@dataclass(frozen=True)
class TransitionDecision:
    from_phase: FulfillmentPhase
    to_phase: FulfillmentPhase
    policy_errors: tuple[str, ...]
    lifecycle_errors: tuple[str, ...]

    @property
    def errors(self) -> tuple[str, ...]:
        return self.policy_errors + self.lifecycle_errors

    @property
    def allowed(self) -> bool:
        return not self.errors


class FulfillmentStateMachine:
    """Check transitions against current effects and existing business policy."""

    @staticmethod
    def phase(state: FulfillmentState) -> FulfillmentPhase:
        reserved = state.order_id in state.reservations
        shipped = state.order_id in state.shipments
        if state.order_status == 'pending_fulfillment':
            if shipped and not reserved:
                return FulfillmentPhase.INCONSISTENT
            if shipped:
                return FulfillmentPhase.SHIPPED
            return FulfillmentPhase.RESERVED if reserved else FulfillmentPhase.READY
        if state.order_status == 'fulfilled' and reserved and shipped:
            return FulfillmentPhase.FULFILLED
        if state.order_status in REJECTED_STATUSES and not reserved and not shipped:
            return FulfillmentPhase.REJECTED
        return FulfillmentPhase.INCONSISTENT

    def validate_transition(self, state: FulfillmentState, action: ToolAction, *,
                            policy_errors: list[str], already_applied: bool = False) -> TransitionDecision:
        current = self.phase(state)
        operation = action.tool
        if isinstance(action, UpdateOrderStatusAction):
            operation = 'fulfilled' if action.status == 'fulfilled' else 'rejected'
        target = REQUESTED_PHASES[operation]
        errors = []
        if ALLOWED_TRANSITIONS.get((current, operation)) != target:
            errors.append(f'Illegal transition: {current.value} -> {target.value}')
        if already_applied:
            errors.append('Action idempotency key already committed')
        return TransitionDecision(current, target, tuple(policy_errors), tuple(errors))
