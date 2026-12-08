"""Resumable fulfillment execution for dependency-aware recovery.

One runner owns one logical trace, state, injector and budget. Historical
execution semantics remain available through the legacy notification protocol.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from time import perf_counter

from core.artifact import AgentArtifact, artifact_source, tool_event_source
from core.budget import RunBudget
from core.execution_modes import ENFORCEMENT_MODES, PHASE2_MODES, SELECTIVE_MODES
from core.trace import TraceLogger
from core.workflow import CheckResult, WorkflowResult
from .checker import assess_run
from .faults import FaultInjector
from .models import ExecutionDecision
from .notification import FaultNotifier, LEGACY_NOTIFICATION, OracleFaultNotified
from .state import FulfillmentState
from .state_machine import (FulfillmentStateMachine, IncompleteFulfillmentError,
                            StateTransitionRejected, TERMINAL_PHASES)
from .tools import FulfillmentTools
from .validation import differences, reference_artifacts


class Phase2Runner:
    """Retain completed work between execution passes within a single trial."""

    def __init__(self, workflow, task_id, *, fault=None, budget=None, mode='phase2_unprotected',
                 notification_protocol=LEGACY_NOTIFICATION):
        if mode not in PHASE2_MODES | {'phase2_unprotected'}:
            raise ValueError(f'Unknown Phase 2 mode: {mode}')
        self.mode = mode
        self.selective_recovery_enabled = mode in SELECTIVE_MODES
        self.enforce_transitions = mode in ENFORCEMENT_MODES
        self.state_machine = FulfillmentStateMachine() if self.enforce_transitions else None
        if fault is not None and fault.case_id != task_id:
            raise ValueError('Fault schedule does not match the selected case')
        self.workflow = workflow
        self.task_id = task_id
        self.dataset = workflow.dataset
        self.agents = workflow.agents
        self.budget = budget if budget is not None else RunBudget()
        self.state = FulfillmentState.from_dataset(self.dataset, task_id)
        self.initial = deepcopy(self.state)
        self.logger = TraceLogger(workflow=workflow.name, task_id=task_id,
                                  log_dir=workflow.log_dir)
        self.injector = FaultInjector(fault)
        self.notifier = FaultNotifier(self.injector, self.logger, notification_protocol)
        self.tools = FulfillmentTools(dataset=self.dataset, state=self.state,
                                      logger=self.logger, injector=self.injector,
                                      budget=self.budget)
        self.active_artifacts: dict[str, AgentArtifact] = {}
        self.stage_attempts: dict[str, int] = {}
        self.retention_tracking_ms = 0.0
        self.order_context = self.order_event_id = None
        self.action_cursor = 0
        self.action_executor_id: str | None = None
        # An exception during action dispatch may leave partial mutations.
        # Recovery must restore a safe checkpoint before clearing this flag.
        self.action_pending = False
        self.run_status = 'completed'
        self.error = self.error_type = self.failed_stage = None
        self._passes = 0
        self._finished = False
        self.logger.log('workflow_started', data={
            'initial_state': self.state.snapshot(), 'mode': self.mode,
            'fault': asdict(fault) if fault else None, 'budget': asdict(self.budget),
            'notification_protocol': notification_protocol,
        })

    def _ensure_open(self):
        if self._finished:
            raise RuntimeError('Workflow trace has already been finalized')

    def _notify(self, boundary, *, stage, result_id=None):
        fault_id = self.notifier.publish(boundary, stage=stage, result_id=result_id)
        if fault_id and self.selective_recovery_enabled:
            raise OracleFaultNotified(f'Oracle identified fault {fault_id}')

    def ensure_order_context(self):
        self._ensure_open()
        started = perf_counter()
        missing = self.order_event_id is None
        self.retention_tracking_ms += (perf_counter() - started) * 1000
        if missing:
            try:
                context, event_id = self.tools.get_order_context(self.task_id)
            except Exception:
                self.notifier.publish('context_failure', stage='get_order_context')
                raise
            started = perf_counter()
            self.order_context, self.order_event_id = context, event_id
            self.retention_tracking_ms += (perf_counter() - started) * 1000
            self._notify('order_context', stage='get_order_context', result_id=event_id)

    def resolve_stage(self, agent, factory):
        self._ensure_open()
        started = perf_counter()
        existing = self.active_artifacts.get(agent.name)
        self.retention_tracking_ms += (perf_counter() - started) * 1000
        if existing is not None:
            self.logger.log('artifact_reused', stage=agent.name,
                            data={'artifact_id': existing.artifact_id},
                            parent_ids=[existing.artifact_id])
            return existing
        if self.action_pending or self.action_cursor:
            raise RuntimeError('Restore execution state before regenerating agent artifacts')
        attempt = self.stage_attempts.get(agent.name, 0) + 1
        self.stage_attempts[agent.name] = attempt
        self.logger.log('stage_started', stage=agent.name, data={'attempt': attempt})
        try:
            payload, sources = factory()
            self.budget.model()
            artifact = agent.run(payload=payload, logger=self.logger, sources=sources)
            # Cache the actual exposed output, not the pre-injection value.
            artifact = self.injector.artifact(artifact, self.logger)
        except Exception:
            self.notifier.publish('stage_failure', stage=agent.name)
            raise
        started = perf_counter()
        self.active_artifacts[agent.name] = artifact
        self.retention_tracking_ms += (perf_counter() - started) * 1000
        self._notify('agent_output', stage=agent.name, result_id=artifact.artifact_id)
        return artifact

    def _read_factory(self, tool):
        payload, event_id = getattr(self.tools, tool)(self.task_id)
        return payload, [tool_event_source(event_id)]

    def execute_stages(self):
        self._ensure_open()
        # A failed action cannot safely be replayed without restoration.
        if self.action_pending:
            raise RuntimeError('Restore failed action checkpoint before resuming')
        self.ensure_order_context()
        inventory = self.resolve_stage(self.agents.inventory,
                                       lambda: self._read_factory('get_inventory_inputs'))
        pricing = self.resolve_stage(self.agents.pricing,
                                     lambda: self._read_factory('get_pricing_inputs'))
        shipping = self.resolve_stage(self.agents.shipping,
                                      lambda: self._read_factory('get_shipping_inputs'))

        def plan_factory():
            return ({'order': self.order_context['order'], 'inventory': inventory.value,
                     'pricing': pricing.value, 'shipping': shipping.value},
                    [tool_event_source(self.order_event_id), artifact_source(inventory),
                     artifact_source(pricing), artifact_source(shipping)])

        plan = self.resolve_stage(self.agents.planner, plan_factory)

        def executor_factory():
            return ({'order': self.order_context, 'plan': plan.value},
                    [tool_event_source(self.order_event_id), artifact_source(plan)])

        return self.resolve_stage(self.agents.executor, executor_factory)

    def _audit_and_execute(self, action, *, executor, index, expected_actions):
        policy_errors = (differences(action.model_dump(mode='json'), expected_actions[index])
                         if index < len(expected_actions) else ['Unexpected extra action'])
        audit_id = self.logger.log('action_audited', stage=action.tool,
                                   data={'authorized': not policy_errors, 'errors': policy_errors,
                                         'action': action.model_dump(mode='json'), 'attempt': max(1, self._passes),
                                         'action_index': index},
                                   parent_ids=[executor.artifact_id])
        if self.enforce_transitions:
            self._enforce_transition(action, executor=executor, index=index,
                                     audit_id=audit_id, policy_errors=policy_errors)
        # Auditing alone does not block unauthorized actions in non-enforcing modes.
        self.tools.execute_action(action, triggered_by_artifact_id=executor.artifact_id,
                                  audit_event_id=audit_id)

    def _enforce_transition(self, action, *, executor, index, audit_id, policy_errors):
        started = perf_counter()
        decision = self.state_machine.validate_transition(
            self.state, action, policy_errors=policy_errors,
            already_applied=self.tools._idempotency_key(action.tool) in self.state.idempotency_keys)
        self.logger.log('transition_allowed' if decision.allowed else 'transition_rejected',
                        stage=action.tool, data={
                            'audit_event_id': audit_id, 'executor_id': executor.artifact_id,
                            'action_index': index, 'action': action.model_dump(mode='json'),
                            'attempt': self._passes, 'from_phase': decision.from_phase.value,
                            'to_phase': decision.to_phase.value, 'errors': list(decision.errors),
                            'policy_errors': list(decision.policy_errors),
                            'lifecycle_errors': list(decision.lifecycle_errors),
                            'latency_ms': (perf_counter() - started) * 1000,
                        }, parent_ids=[audit_id, executor.artifact_id] +
                        ([self.tools.last_write_event_id] if self.tools.last_write_event_id else []))
        if not decision.allowed:
            raise StateTransitionRejected('; '.join(decision.errors))

    def _require_terminal_phase(self, executor):
        # A truncated or empty action list may never request an illegal action.
        # It still cannot count as completed without a terminal state.
        started = perf_counter()
        phase = self.state_machine.phase(self.state)
        complete = phase in TERMINAL_PHASES
        self.logger.log('completion_validated' if complete else 'completion_rejected',
                        stage=executor.stage, data={
                            'phase': phase.value, 'attempt': self._passes,
                            'latency_ms': (perf_counter() - started) * 1000,
                        }, parent_ids=[executor.artifact_id] +
                        ([self.tools.last_write_event_id] if self.tools.last_write_event_id else []))
        if not complete:
            raise IncompleteFulfillmentError(f'Execution ended in nonterminal phase: {phase.value}')

    def execute_actions(self, executor):
        self._ensure_open()
        if self.action_pending:
            raise RuntimeError('Restore failed action checkpoint before resuming')
        if self.active_artifacts.get(self.agents.executor.name) is not executor:
            raise RuntimeError('Executor is not the active artifact')
        if self.action_executor_id not in (None, executor.artifact_id):
            raise RuntimeError('Reset action progress before changing Executor artifact')
        execution = ExecutionDecision.model_validate(executor.value)
        if not 0 <= self.action_cursor <= len(execution.actions):
            raise RuntimeError('Action cursor is outside the execution plan')
        self.action_executor_id = executor.artifact_id
        expected_actions = reference_artifacts(self.dataset, self.initial, self.task_id)['executor_agent']['actions']
        for index in range(self.action_cursor, len(execution.actions)):
            self.action_pending = True
            self._audit_and_execute(execution.actions[index], executor=executor,
                                   index=index, expected_actions=expected_actions)
            self.action_cursor = index + 1
            self.action_pending = False
        if self.enforce_transitions:
            self._require_terminal_phase(executor)

    def execute_pass(self):
        """Attempt the remaining work, retaining progress and error information."""
        self._ensure_open()
        if self.action_pending:
            raise RuntimeError('Restore failed action checkpoint before resuming')
        self._passes += 1
        self.run_status = 'completed'
        self.error = self.error_type = self.failed_stage = None
        try:
            executor = self.execute_stages()
            self.execute_actions(executor)
        except Exception as exc:
            self.notifier.publish('execution_failure', stage=self.logger.last_stage)
            self.run_status = 'error'
            self.error, self.error_type = str(exc), getattr(exc, 'error_type', type(exc).__name__)
            self.failed_stage = self.logger.last_stage

    def finish(self) -> WorkflowResult:
        """Evaluate active results and append exactly one terminal event."""
        self._ensure_open()
        if not self._passes:
            raise RuntimeError('Execute a pass before finalizing the workflow')
        # Recovery can change insertion order; expose the canonical stage order.
        artifacts = tuple(self.active_artifacts[agent.name] for agent in
                          (self.agents.inventory, self.agents.pricing, self.agents.shipping,
                           self.agents.planner, self.agents.executor)
                          if agent.name in self.active_artifacts)
        check, task_check, stage_checks = assess_run(
            order_id=self.task_id, dataset=self.dataset, initial_state=self.initial,
            final_state=self.state, artifacts=artifacts)
        if self.run_status == 'error':
            check = CheckResult(False, check.errors + (f'{self.failed_stage}: {self.error}',))
        self.logger.log('workflow_completed', data={
            'outcome': self.state.order_status, 'run_status': self.run_status,
            'check_passed': check.passed, 'check_errors': list(check.errors),
            'task_passed': task_check.passed, 'task_errors': list(task_check.errors),
            'stage_checks': {name: asdict(value) for name, value in stage_checks.items()},
            'failed_stage': self.failed_stage, 'error_type': self.error_type, 'error': self.error,
            'fault_applied': self.injector.applied, 'final_state': self.state.snapshot(),
            'execution_pass_count': self._passes,
            'retention_tracking_ms': self.retention_tracking_ms,
        }, parent_ids=[artifact.artifact_id for artifact in artifacts])
        self._finished = True
        return WorkflowResult(
            workflow=self.workflow.name, task_id=self.task_id, run_id=self.logger.run_id,
            outcome=self.state.order_status, artifacts=artifacts, check=check,
            log_path=str(self.logger.path), run_status=self.run_status, failed_stage=self.failed_stage,
            error_type=self.error_type, error=self.error, initial_state=self.initial.snapshot(),
            final_state=self.state.snapshot(), task_check=task_check, stage_checks=stage_checks,
            fault_applied=self.injector.applied,
            recovery_detected=(self.injector.applied if self.selective_recovery_enabled
                               else self.run_status == 'error'),
        )

    def run(self) -> WorkflowResult:
        """Execute one logical trial and finalize exactly once."""
        if self._passes:
            raise RuntimeError('Use finish() after executing passes explicitly')
        if self.selective_recovery_enabled:
            from .selective_recovery import run_selective_recovery
            run_selective_recovery(self)
        else:
            self.execute_pass()
        return self.finish()
