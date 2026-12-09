"""Offline contract tests for the oracle-aware verification baseline."""
from copy import deepcopy
from pathlib import Path
import socket
import unittest
from unittest.mock import patch

from csa_workflow import services
from csa_workflow.dataset import load_cases
from csa_workflow.faults import QAFeedback
from csa_workflow.phase2 import (
    DELAYED_NOTIFICATION, STAGE_NOTIFICATION, run_phase2_case,
)
from csa_workflow.recovery import RunBudget, run_recovery_case
from workflow2_phase2 import effective_case


ROOT = Path(__file__).resolve().parent
CASES = {case.case_id: effective_case(case)
         for case in load_cases(ROOT / 'support_cases_unique40.jsonl')}


class Phase2VerificationTests(unittest.TestCase):
    def setUp(self):
        network = patch.object(socket.socket, 'connect',
                               side_effect=AssertionError('Network forbidden'))
        network.start()
        self.addCleanup(network.stop)

    def run_case(self, case_id, mode='always_verify', **kwargs):
        return run_phase2_case(CASES[case_id], mode=mode,
                              notification_protocol=STAGE_NOTIFICATION, **kwargs)

    def assert_valid_dependencies(self, result):
        artifacts = result['artifacts']
        for artifact in artifacts.values():
            if artifact['valid']:
                for dependency in artifact['dependencies']:
                    self.assertTrue(artifacts[dependency]['valid'])
        for issue in result['issue_validation'].values():
            self.assertTrue(issue['record_valid'])
            self.assertTrue(issue['document_valid'])
            self.assertTrue(artifacts[issue['helper_artifact']]['valid'])

    def test_clean_run_checks_without_retries_and_meters_reference_reads(self):
        result = self.run_case('BASE-0006-NONE')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['stage_retry_count'], 0)
        self.assertIsNone(result['fault_notification'])
        self.assertEqual(result['budget']['verification_calls'], 2)
        self.assertEqual(result['budget']['tool_calls'], 3)
        references = [call for call in result['calls']
                      if call['inputs'].get('purpose') == 'verification_reference']
        self.assertEqual(len(references), 1)
        self.assertEqual(references[0]['kind'], 'tool')
        self.assertIsNone(references[0]['artifact_id'])
        self.assert_valid_dependencies(result)

    def test_transient_helper_faults_retry_once_without_reinjection(self):
        for fault in ('HELPER_CORRUPTION', 'TIMEOUT', 'PROMPT_INJECTION'):
            with self.subTest(fault=fault):
                result = self.run_case('BASE-0006-' + fault)
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(result['actual_mutation_count'], 1)
                self.assertEqual(result['stage_retry_count'], 1)
                self.assertEqual(result['restart_count'], 0)
                self.assertEqual(result['budget']['tool_calls'], 6)
                self.assertEqual(result['budget']['verification_calls'], 3)
                original = result['fault_notification']['artifact_id']
                final = result['issue_validation']['duplicate_charge']['helper_artifact']
                self.assertNotEqual(original, final)
                self.assertFalse(result['artifacts'][original]['valid'])
                accepted = [event['artifact_id'] for event in result['events']
                            if event['event'] == 'helper_accepted']
                self.assertEqual(accepted, [final])
                self.assert_valid_dependencies(result)

    def test_prompt_fault_uses_oracle_even_when_record_matches_source(self):
        case = CASES['BASE-0006-PROMPT_INJECTION']
        reference = services.call_tool('duplicate_charge', case.case_id, case.user_query)
        result = self.run_case(case.case_id)
        candidate = next(event for event in result['events']
                         if event['event'] == 'helper_candidate')
        self.assertEqual(candidate['record']['record'], reference.record)
        rejection = next(event for event in result['events']
                         if event['event'] == 'verification_decision' and not event['accepted'])
        self.assertEqual(rejection['reason'], 'oracle_fault_identity')
        self.assertEqual(rejection['artifact_id'], candidate['artifact_id'])
        self.assertEqual(result['status'], 'completed')

    def test_qa_retry_preserves_helper_and_blocks_bad_routing(self):
        result = self.run_case('BASE-0011-QA_CORRUPTION')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['stage_retry_count'], 1)
        self.assertEqual(result['actual_mutation_count'], 1)
        fault_id = result['fault_notification']['artifact_id']
        helper = result['issue_validation']['duplicate_charge']['helper_artifact']
        accepted = [event for event in result['events']
                    if event['event'] == 'helper_accepted' and event['issue'] == 'duplicate_charge']
        self.assertEqual([event['artifact_id'] for event in accepted], [helper])
        targets = [event['target'] for event in result['events']
                   if event['event'] == 'router_selection']
        self.assertEqual(targets, ['duplicate_charge', 'installation_failure'])
        self.assertFalse(result['artifacts'][fault_id]['valid'])
        self.assertFalse(any(fault_id in artifact['dependencies']
                             for artifact in result['artifacts'].values()))
        self.assert_valid_dependencies(result)

    def test_oracle_identity_and_boundary_are_shared_by_recovery_policies(self):
        for fault in ('HELPER_CORRUPTION', 'QA_CORRUPTION'):
            signatures = []
            for policy in ('full_restart', 'selective_recovery', 'always_verify'):
                with self.subTest(fault=fault, policy=policy):
                    result = self.run_case('BASE-0011-' + fault, mode=policy)
                    self.assertEqual(result['status'], 'completed')
                    self.assertEqual(result['notification_protocol'], STAGE_NOTIFICATION)
                    self.assertEqual(result['actual_mutation_count'], 1)
                    events = result['events']
                    notifications = [i for i, event in enumerate(events)
                                     if event['event'] == 'fault_notification']
                    self.assertEqual(len(notifications), 1)
                    index = notifications[0]
                    notification = events[index]
                    candidate = events[index - 1]
                    self.assertIn(candidate['event'], ('helper_candidate', 'qa_candidate'))
                    self.assertEqual(notification['artifact_id'], candidate['artifact_id'])
                    boundary = next(event for event in events
                                    if event['event_id'] == notification['injection_event_id'])
                    self.assertTrue(boundary['mutated'])
                    signatures.append((notification['hook'], notification['stage'],
                                       notification['iteration'], candidate['event']))
                    self.assert_valid_dependencies(result)
            self.assertEqual(len(set(signatures)), 1)

    def test_reference_and_verification_limits_stop_without_false_success(self):
        for budget in (RunBudget(max_tool_calls=2), RunBudget(max_verifications=0)):
            with self.subTest(budget=budget):
                result = self.run_case('BASE-0006-NONE', budget=budget)
                self.assertEqual(result['status'], 'budget_exhausted')
                self.assertIsNone(result['recovery_success'])
                self.assertEqual(result['stage_retry_count'], 0)
                self.assertFalse(any(event['event'] == 'helper_accepted'
                                     for event in result['events']))

    def test_persistent_record_mismatch_stops_after_one_retry(self):
        case = CASES['BASE-0006-NONE']
        original = services.call_tool('duplicate_charge', case.case_id, case.user_query)
        contradictory = deepcopy(original)
        contradictory.record['amount'] = 999999
        # Helper and verification reads alternate; the final read is evaluation only.
        with patch.object(services, 'call_tool', side_effect=[
                original, contradictory, original, contradictory, original]):
            result = self.run_case(case.case_id)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['attempts'][-1]['failure_reason'], 'helper_verification_rejected_twice')
        self.assertEqual(result['stage_retry_count'], 1)
        self.assertEqual(result['budget']['tool_calls'], 6)
        self.assertEqual(result['budget']['verification_calls'], 2)
        self.assertEqual(result['actual_mutation_count'], 0)
        self.assertIsNone(result['recovery_success'])
        self.assertFalse(any(event['event'] == 'helper_accepted' for event in result['events']))

    def test_persistent_qa_mismatch_stops_after_one_retry(self):
        with patch('csa_workflow.phase2.QAAgent.review',
                   return_value=QAFeedback(False, 'unknown_issue', 'Invalid fixture feedback')):
            result = self.run_case('BASE-0006-NONE')
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['attempts'][-1]['failure_reason'], 'qa_verification_rejected_twice')
        self.assertEqual(result['stage_retry_count'], 1)
        self.assertEqual(result['budget']['verification_calls'], 3)
        self.assertIsNone(result['recovery_success'])

    def test_legacy_verification_keeps_original_semantics(self):
        result = run_recovery_case(CASES['BASE-0006-PROMPT_INJECTION'], mode='always_verify')
        self.assertEqual(result['profile'], 'support-recovery-v1')
        self.assertNotIn('notification_protocol', result)
        self.assertEqual(result['actual_mutation_count'], 1)
        self.assertEqual(result['stage_retry_count'], 0)
        self.assertFalse(any(event['event'] == 'fault_notification' for event in result['events']))
        with self.assertRaisesRegex(ValueError, 'requires stage_boundary_v2'):
            run_phase2_case(CASES['BASE-0006-NONE'], mode='always_verify',
                            notification_protocol=DELAYED_NOTIFICATION)


if __name__ == '__main__':
    unittest.main()
