"""Phase 2 support workflow: issue transitions and dependency-aware recovery."""
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from enum import Enum
import hashlib
from pathlib import Path
from time import perf_counter

from . import services
from .agents import QAAgent, RouterAgent
from .llm import generate_response
from .recovery import RecoveryRunner, RunBudget, StageFailure
from .state import Evidence, IssueStatus, WorkflowState
from .taxonomy import ISSUE_ROUTE


POLICIES = ('unprotected', 'full_restart', 'state_machine',
            'selective_recovery', 'state_machine_recovery', 'always_verify')
DELAYED_NOTIFICATION = 'after_one_downstream_stage_when_possible'
STAGE_NOTIFICATION = 'stage_boundary_v2'


class IssuePhase(str, Enum):
    IDENTIFIED = 'identified'
    ASSIGNED = 'assigned'
    IN_PROGRESS = 'in_progress'
    RESOLVED = 'resolved'
    VERIFIED = 'verified'
    REOPENED = 'reopened'


@dataclass
class IssueSnapshot:
    phase: IssuePhase = IssuePhase.IDENTIFIED
    evidence: list[Evidence] = field(default_factory=list)
    record: object = None
    document: str | None = None
    answer: str | None = None
    helper_artifact: str | None = None
    qa_artifact: str | None = None
    assignment_artifact: str | None = None
    last_artifact: str | None = None


class IssueController:
    """All issue mutations are journaled against the artifact that caused them."""

    def __init__(self, state, enforce, emit, reference_lookup):
        self.state, self.enforce, self.emit = state, enforce, emit
        self.reference_lookup = reference_lookup
        self.initial = {name: IssueSnapshot() for name in state.issues}
        self.issues = deepcopy(self.initial)
        self.journal = []
        self.attempted_invalid = 0
        self.accepted_invalid = 0
        self.validation_ms = 0.0
        self.checkpoint_ms = 0.0

    def transition(self, issue, target, actor, artifact, *, record=None,
                   document=None, answer=None, qa_passed=False):
        started = perf_counter()
        current = self.issues.get(issue)
        allowed = {
            (IssuePhase.IDENTIFIED, IssuePhase.ASSIGNED): 'router',
            (IssuePhase.REOPENED, IssuePhase.ASSIGNED): 'router',
            (IssuePhase.ASSIGNED, IssuePhase.IN_PROGRESS): 'helper',
            (IssuePhase.IN_PROGRESS, IssuePhase.RESOLVED): 'helper',
            (IssuePhase.RESOLVED, IssuePhase.VERIFIED): 'qa',
            (IssuePhase.VERIFIED, IssuePhase.REOPENED): 'qa',
        }
        valid = current is not None and allowed.get((current.phase, target)) == actor
        reason = 'allowed' if valid else 'invalid_transition_or_actor'
        if valid and target == IssuePhase.RESOLVED:
            valid = (record is not None and record.status == 'ok'
                     and record.record is not None and bool(answer))
            reason = 'missing_resolution_evidence' if not valid else 'allowed'
            if valid and self.enforce:
                valid = (record == self.reference_lookup(issue)
                         and document == services.retrieve_support_text(issue))
                reason = 'resolution_evidence_mismatch' if not valid else 'allowed'
        if valid and target == IssuePhase.VERIFIED:
            valid = qa_passed and current.record is not None
            reason = 'qa_validation_required' if not valid else 'allowed'
        if valid and target == IssuePhase.REOPENED:
            reference = self.reference_lookup(issue)
            valid = (reference is not None and record == reference
                     and record.status == 'ok' and record.record is not None
                     and record != current.record)
            reason = 'new_contradictory_evidence_required' if not valid else 'allowed'
        self.validation_ms += (perf_counter() - started) * 1000
        if not valid:
            self.attempted_invalid += 1
            if (self.enforce or current is None or
                    (target == IssuePhase.RESOLVED and
                     (record is None or record.status != 'ok' or
                      record.record is None or not answer))):
                self.emit('transition_rejected', issue=issue, target=target.value,
                          actor=actor, reason=reason, artifact_id=artifact)
                return False
            self.accepted_invalid += 1
        start = perf_counter()
        updated = deepcopy(current)
        updated.phase = target
        updated.last_artifact = artifact
        if target == IssuePhase.ASSIGNED:
            updated.assignment_artifact = artifact
        if target == IssuePhase.RESOLVED:
            updated.record, updated.document, updated.answer = deepcopy(record), document, answer
            updated.helper_artifact = artifact
            updated.evidence = [Evidence('support_doc', document, False),
                Evidence('billing_service' if ISSUE_ROUTE[issue] == 'billing' else 'technical_tool',
                         answer, record.authoritative)]
        if target == IssuePhase.VERIFIED:
            updated.qa_artifact = artifact
        self.issues[issue] = updated
        self.journal.append((artifact, issue, deepcopy(updated)))
        self.checkpoint_ms += (perf_counter() - start) * 1000
        self._sync(issue)
        self.emit('transition_accepted', issue=issue, target=target.value,
                  actor=actor, valid=valid, reason=reason, artifact_id=artifact)
        return True

    def _sync(self, issue):
        snapshot = self.issues[issue]
        ledger = self.state.issues[issue]
        ledger.evidence = deepcopy(snapshot.evidence)
        ledger.status = (IssueStatus.RESOLVED if snapshot.phase in
                         (IssuePhase.RESOLVED, IssuePhase.VERIFIED) else IssueStatus.OPEN)

    def restore(self, invalid):
        started = perf_counter()
        self.issues = deepcopy(self.initial)
        self.journal = [entry for entry in self.journal if entry[0] not in invalid]
        for _, issue, snapshot in self.journal:
            self.issues[issue] = deepcopy(snapshot)
        for issue in self.issues:
            self._sync(issue)
        self.checkpoint_ms += (perf_counter() - started) * 1000


class Phase2Runner(RecoveryRunner):
    def __init__(self, case, mode, llm=None, budget=None, *,
                 notification_protocol=DELAYED_NOTIFICATION):
        if mode not in POLICIES:
            raise ValueError('Unknown Phase 2 policy')
        if notification_protocol not in (DELAYED_NOTIFICATION, STAGE_NOTIFICATION):
            raise ValueError('Unknown fault notification protocol')
        if mode == 'always_verify' and notification_protocol != STAGE_NOTIFICATION:
            raise ValueError('Phase 2 always_verify requires stage_boundary_v2')
        super().__init__(case, 'unprotected', llm, budget)
        self.mode = mode
        self.notification_protocol = notification_protocol
        self.enforce = mode in ('state_machine', 'state_machine_recovery')
        self.selective = mode in ('selective_recovery', 'state_machine_recovery')
        self.pending_fault = None
        self.notified = False
        self.invalidated = set()
        self.graph_ms = 0.0
        self.prevented = 0
        self.recomputed = 0
        self.recomputed_qa = 0
        self.invalidated_helper_issues = set()
        self.controller = None
        self.controllers = []
        self.active_repair = None
        self.fault.emit = self.emit

    def emit(self, event, **data):
        event_id = super().emit(event, **data)
        if event == 'fault_boundary' and data.get('mutated'):
            self.pending_fault = {'artifact_id': self.artifact_id,
                                  'hook': data['hook'], 'injection_event_id': event_id}
        if event == 'restart_triggered':
            for aid, artifact in self.artifacts.items():
                if artifact.get('valid'):
                    artifact['valid'] = False
                    self.invalidated.add(aid)
        return event_id

    def artifact(self, kind, dependencies=(), issue=None):
        start = perf_counter()
        deps = list(dict.fromkeys(x for x in dependencies if x))
        if any(x not in self.artifacts or x in self.invalidated for x in deps):
            raise StageFailure('invalid_artifact_dependency')
        artifact = self.new_artifact(kind)
        self.artifacts[artifact].update(dependencies=deps, issue=issue, valid=True)
        self.graph_ms += (perf_counter() - start) * 1000
        return artifact

    def notify(self):
        if self.pending_fault is None or self.notified:
            return
        self.notified = True
        fault = self.pending_fault
        self.emit('fault_notification', **fault)
        if self.mode == 'full_restart':
            raise StageFailure('fault_notification')
        if not self.selective:
            return
        self.active_repair = self.recovery_start('selective_recovery', 'fault_notification')
        start = perf_counter()
        invalid = {fault['artifact_id']}
        while True:
            descendants = {aid for aid, item in self.artifacts.items()
                           if item.get('valid') and set(item.get('dependencies', ())) & invalid}
            new = descendants - invalid
            if not new:
                break
            invalid.update(new)
        self.graph_ms += (perf_counter() - start) * 1000
        self.invalidated.update(invalid)
        for aid in invalid:
            if self.artifacts[aid]['kind'] == 'helper_output':
                self.invalidated_helper_issues.add(self.artifacts[aid]['issue'])
            self.artifacts[aid]['valid'] = False
            self.discard_artifact(aid, 'fault_dependency_invalidated')
        self.controller.restore(invalid)
        self.emit('artifacts_invalidated', fault_artifact_id=fault['artifact_id'],
                  artifact_ids=sorted(invalid))

    def reference(self, issue):
        return self.call('tool', lambda: services.call_tool(
            issue, case_id=self.case.case_id, user_query=self.case.user_query),
            tool='call_tool', issue=issue, purpose='verification_reference')

    def notify_candidate(self, artifact):
        """Disclose the faulty candidate before any policy accepts or checks it."""
        if (self.notification_protocol == STAGE_NOTIFICATION and self.pending_fault
                and self.pending_fault['artifact_id'] == artifact and not self.notified):
            self.notify()
        return artifact in self.invalidated

    def verify_candidate(self, check, fn, artifact):
        def assess():
            ok, reason = fn()
            # The oracle is shared information, not an added fault detector.
            if (self.notified and self.pending_fault
                    and self.pending_fault['artifact_id'] == artifact):
                return False, 'oracle_fault_identity'
            return ok, reason
        accepted = self.verify(check, assess, artifact)
        if not accepted:
            self.artifacts[artifact]['valid'] = False
            self.invalidated.add(artifact)
            self.discard_artifact(artifact, 'verification_rejected')
            self.controller.restore({artifact})
        return accepted

    def retry_stage(self, target):
        repair = self.recovery_start('stage_retry', self.last_rejection_reason)
        self.emit('stage_retry', target=target)
        return repair

    def helper_candidate(self, target, route_artifact):
        repair = None
        for retry in range(2 if self.mode == 'always_verify' else 1):
            if retry:
                repair = self.retry_stage(target)
                self.recomputed += 1
            helper_artifact = self.artifact(
                'helper_output', (route_artifact, self.controller.issues[target].assignment_artifact), target)
            if target in self.invalidated_helper_issues:
                self.recomputed += 1
                self.invalidated_helper_issues.remove(target)
            if self.controller.issues[target].phase != IssuePhase.IN_PROGRESS:
                self.controller.transition(target, IssuePhase.IN_PROGRESS, 'helper', helper_artifact)
            doc = self.call('tool', lambda: services.retrieve_support_text(target),
                            tool='retrieve_support_text', issue=target)
            doc = self.fault.apply('on_retrieved_text', target, doc)
            record = self.call('tool', lambda: services.call_tool(
                target, case_id=self.case.case_id, user_query=self.case.user_query),
                tool='call_tool', issue=target, purpose='helper')
            record = self.fault.apply('on_tool_call', target, record)
            record = self.fault.apply('on_helper_output', ISSUE_ROUTE[target], record)
            self.emit('helper_candidate', issue=target, record=asdict(record), artifact_id=helper_artifact)
            if self.notify_candidate(helper_artifact):
                return None
            if self.mode == 'always_verify' and not self.verify_candidate(
                    'helper_record', lambda: self.check_record(target, record), helper_artifact):
                if retry:
                    raise StageFailure('helper_verification_rejected_twice')
                continue
            return helper_artifact, doc, record, repair

    def review_candidate(self, qa, state, dependencies):
        repair = None
        # Selective recovery may also recompute a notified QA candidate once.
        attempts = 2 if self.mode == 'always_verify' or self.selective else 1
        for retry in range(attempts):
            if retry and self.mode == 'always_verify':
                repair = self.retry_stage('qa')
                self.recomputed_qa += 1
            artifact = self.artifact('qa_feedback', dependencies)
            qa_state = deepcopy(state)
            feedback = qa.review(qa_state)
            self.emit('qa_candidate', feedback=asdict(feedback), artifact_id=artifact)
            if self.notify_candidate(artifact):
                self.recomputed_qa += 1
                continue
            if self.mode == 'always_verify' and not self.verify_candidate(
                    'qa_feedback', lambda: self.check_qa(qa_state, feedback), artifact):
                if retry:
                    raise StageFailure('qa_verification_rejected_twice')
                continue
            if repair:
                self.recovery_end(repair, 'accepted')
            return artifact, feedback, qa_state
        raise StageFailure('qa_recovery_exhausted')

    def attempt_run(self):
        state = WorkflowState(self.case.case_id, self.case.user_query, self.case.max_iterations)
        self.current_state = state
        self.stage, self.iteration = 'classification', 0
        classification = self.artifact('classification')
        router = RouterAgent(self.llm)
        router.decompose(state)
        self.emit('classification', issues=list(state.issues), artifact_id=classification)
        if not state.issues or any(i not in ISSUE_ROUTE for i in state.issues):
            raise StageFailure('invalid_classification')
        self.controller = IssueController(state, self.enforce, self.emit, self.reference)
        self.controllers.append(self.controller)
        qa = QAAgent(self.fault, self.llm)
        feedback, feedback_artifact = None, None
        while state.iteration < state.max_iterations:
            state.iteration += 1
            self.iteration = state.iteration
            self.stage = 'router'
            route_artifact = self.artifact('routing', (classification, feedback_artifact))
            target = router.decide(state, feedback)
            graph_start = perf_counter()
            if feedback and feedback.missing_issue:
                snapshots = [self.controller.issues[target]] if target in self.controller.issues else []
            else:
                snapshots = self.controller.issues.values()
            dependencies = self.artifacts[route_artifact]['dependencies']
            for snapshot in snapshots:
                if snapshot.last_artifact and snapshot.last_artifact not in dependencies:
                    dependencies.append(snapshot.last_artifact)
            self.graph_ms += (perf_counter() - graph_start) * 1000
            resolved = target in self.controller.issues and self.controller.issues[target].phase == IssuePhase.VERIFIED
            self.emit('router_selection', input=asdict(feedback) if feedback else None,
                      target=target, selected_was_resolved=resolved,
                      unresolved=[i.issue_type for i in state.open_issues()],
                      artifact_id=route_artifact)
            accepted = False
            if target is not None:
                existing = self.controller.issues.get(target)
                if existing and existing.phase in (IssuePhase.ASSIGNED, IssuePhase.IN_PROGRESS):
                    accepted = True
                else:
                    accepted = self.controller.transition(target, IssuePhase.ASSIGNED, 'router', route_artifact)
                if not accepted:
                    self.prevented += 1
            if self.pending_fault and self.pending_fault['hook'] == 'on_qa_feedback' and not self.notified:
                self.notify()
                if self.selective:
                    self.stage = 'qa'
                    deps = [s.qa_artifact for s in self.controller.issues.values() if s.qa_artifact]
                    feedback_artifact = self.artifact('qa_feedback', deps)
                    feedback = qa.review(deepcopy(state))
                    self.recomputed_qa += 1
                    self.emit('qa_candidate', feedback=asdict(feedback), artifact_id=feedback_artifact)
                    continue
            if target is None:
                break
            if not accepted:
                raise StageFailure('routing_transition_rejected')
            self.stage = 'helper'
            candidate = self.helper_candidate(target, route_artifact)
            if candidate is None:
                feedback, feedback_artifact = None, None
                continue
            helper_artifact, doc, record, helper_repair = candidate
            answer = None
            if record.status == 'ok' and record.record is not None:
                answer = (generate_response(self.llm, target, doc, record.record,
                          user_query=state.user_query, record_authoritative=record.authoritative)
                          if self.llm is not None else str(record.record))
            resolved = self.controller.transition(
                target, IssuePhase.RESOLVED, 'helper', helper_artifact, record=record,
                document=doc, answer=answer)
            if self.enforce:
                self.verify('phase2_resolution', lambda: (
                    resolved, 'resolution_matches_sources' if resolved else 'resolution_rejected'),
                    helper_artifact)
            if resolved:
                self.emit('helper_accepted', issue=target, answer=answer, record=asdict(record),
                          artifact_id=helper_artifact)
                if helper_repair:
                    self.recovery_end(helper_repair, 'accepted')
            if self.pending_fault and self.pending_fault['hook'] == 'on_retrieved_text' and not self.notified:
                self.notify()
                if self.selective:
                    feedback, feedback_artifact = None, None
                    continue
            self.stage = 'qa'
            qa_artifact = self.artifact('qa_issue_review', (helper_artifact,), target)
            deps = [s.qa_artifact for s in self.controller.issues.values() if s.qa_artifact]
            feedback_artifact, feedback, qa_state = self.review_candidate(qa, state, deps + [qa_artifact])
            if resolved:
                self.controller.transition(
                    target, IssuePhase.VERIFIED, 'qa', qa_artifact,
                    qa_passed=qa_state.is_resolved(target) and qa_state.issues[target].has_supporting_evidence())
            if self.pending_fault and self.pending_fault['hook'] != 'on_qa_feedback' and not self.notified:
                self.notify()
                if self.selective:
                    feedback, feedback_artifact = None, None
                    continue
            if not resolved and self.enforce:
                raise StageFailure('resolution_transition_rejected')
            if feedback.passed and all(s.phase == IssuePhase.VERIFIED for s in self.controller.issues.values()):
                if self.pending_fault and not self.notified:
                    self.notify()
                    if self.selective:
                        feedback, feedback_artifact = None, None
                        continue
                break
        if self.pending_fault and not self.notified:
            self.notify()
        if not all(s.phase == IssuePhase.VERIFIED for s in self.controller.issues.values()):
            raise StageFailure('iteration_budget_exhausted')
        state.final_status = 'resolved'
        if self.active_repair:
            self.recovery_end(self.active_repair, 'completed')
            self.active_repair = None
        return state

    def run(self):
        result = super().run()
        result['source_revision']['file_sha256']['csa_workflow/phase2.py'] = hashlib.sha256(
            Path(__file__).read_bytes()).hexdigest()
        controller = self.controller
        final = {}
        if controller:
            for name, issue in controller.issues.items():
                reference = services.call_tool(name, case_id=self.case.case_id, user_query=self.case.user_query)
                final[name] = {
                    'phase': issue.phase.value, 'helper_artifact': issue.helper_artifact,
                    'qa_artifact': issue.qa_artifact,
                    'record_valid': issue.record == reference,
                    'document_valid': issue.document == services.retrieve_support_text(name),
                    'answer_quality': 'UNREVIEWED',
                }
        result.update(
            profile='support-phase2-v1', artifacts=self.artifacts,
            notification_protocol=self.notification_protocol,
            issue_validation=final,
            fault_notification=self.pending_fault if self.notified else None,
            invalidated_artifacts=sorted(self.invalidated),
            transition_metrics={
                'invalid_attempted': sum(c.attempted_invalid for c in self.controllers),
                'invalid_accepted': sum(c.accepted_invalid for c in self.controllers),
                'downstream_prevented': self.prevented,
                'recomputed_helpers': self.recomputed,
                'recomputed_qa_feedback': self.recomputed_qa,
                'validation_ms': sum(c.validation_ms for c in self.controllers),
                'checkpoint_ms': sum(c.checkpoint_ms for c in self.controllers),
                'dependency_tracking_ms': self.graph_ms,
            },
            limitations=result['limitations'] + [
                'Final record and document checks do not establish answer correctness.',
                'Fault identity is supplied by the experiment using the recorded notification protocol; this is not fault detection.',
            ])
        return result


def run_phase2_case(case, *, mode='state_machine_recovery', llm=None, budget=None,
                    notification_protocol=DELAYED_NOTIFICATION):
    return Phase2Runner(case, mode, llm, budget or RunBudget(),
                        notification_protocol=notification_protocol).run()
