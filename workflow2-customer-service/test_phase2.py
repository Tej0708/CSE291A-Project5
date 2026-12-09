import csv
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from csa_workflow.dataset import load_cases
from csa_workflow.phase2 import (DELAYED_NOTIFICATION, STAGE_NOTIFICATION, IssueController,
                                 IssuePhase, POLICIES, run_phase2_case)
from csa_workflow.recovery import RunBudget, run_recovery_case
from csa_workflow.services import ToolResult
from csa_workflow.services import retrieve_support_text
from csa_workflow.state import WorkflowState
from workflow2_phase2 import analyze_existing, effective_case, run_development, safety_and_retention


ROOT = Path(__file__).resolve().parent
CASES = {c.case_id: effective_case(c) for c in load_cases(ROOT / 'support_cases_unique40.jsonl')}


class Phase2Tests(unittest.TestCase):
    def test_qa_fault_rejects_reopen_and_preserves_verified_issue(self):
        case = CASES['BASE-0011-QA_CORRUPTION']
        result = run_recovery_case(case, mode='state_machine_recovery')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['transition_metrics']['invalid_accepted'], 0)
        self.assertEqual(result['transition_metrics']['downstream_prevented'], 1)
        fault = result['fault_notification']['artifact_id']
        artifacts = result['artifacts']
        self.assertFalse(artifacts[fault]['valid'])
        routes = [a for a in artifacts.values() if a['kind'] == 'routing' and fault in a['dependencies']]
        self.assertEqual(len(routes), 1)
        self.assertFalse(routes[0]['valid'])
        first = result['issue_validation']['duplicate_charge']
        self.assertTrue(artifacts[first['helper_artifact']]['valid'])
        self.assertTrue(artifacts[first['qa_artifact']]['valid'])
        self.assertEqual(first['phase'], 'verified')
        self.assertEqual(result['transition_metrics']['recomputed_helpers'], 0)
        self.assertEqual(result['transition_metrics']['recomputed_qa_feedback'], 1)
        qa_candidates = [e for e in result['events'] if e['event'] == 'qa_candidate']
        self.assertFalse(artifacts[qa_candidates[0]['artifact_id']]['valid'])
        self.assertEqual(qa_candidates[1]['feedback']['missing_issue'], 'installation_failure')

    def test_helper_fault_rolls_back_and_recomputes(self):
        case = CASES['BASE-0006-HELPER_CORRUPTION']
        for mode in ('selective_recovery', 'state_machine_recovery'):
            with self.subTest(mode=mode):
                result = run_phase2_case(case, mode=mode)
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(result['transition_metrics']['recomputed_helpers'], 1)
                self.assertTrue(all(x['record_valid'] and x['document_valid']
                                    for x in result['issue_validation'].values()))
                fault = result['fault_notification']['artifact_id']
                self.assertEqual(result['artifacts'][fault]['kind'], 'helper_output')
                self.assertFalse(result['artifacts'][fault]['valid'])
                self.assertTrue(any(not a['valid'] and fault in a['dependencies']
                                    for a in result['artifacts'].values()))

    def test_safety_and_retention_metrics_compare_actual_decisions(self):
        case = CASES['BASE-0011-QA_CORRUPTION']
        combined_result = run_phase2_case(
            case, mode='state_machine_recovery', notification_protocol=DELAYED_NOTIFICATION)
        combined = safety_and_retention(combined_result, case)
        selective = safety_and_retention(run_phase2_case(
            case, mode='selective_recovery', notification_protocol=DELAYED_NOTIFICATION), case)
        restart = safety_and_retention(run_phase2_case(
            case, mode='full_restart', notification_protocol=DELAYED_NOTIFICATION), case)
        early = safety_and_retention(run_phase2_case(
            case, mode='state_machine_recovery', notification_protocol=STAGE_NOTIFICATION), case)
        self.assertEqual(combined['verified_issue_revisit_attempts'], 1)
        self.assertEqual(combined['verified_issue_revisit_rejected'], 1)
        self.assertEqual(combined['unauthorized_verified_issue_revisit_accepted'], 0)
        self.assertEqual(selective['unauthorized_verified_issue_revisit_accepted'], 1)
        self.assertEqual(combined['independent_reference_aligned_verified_issues'], 1)
        self.assertEqual(combined['independent_verified_issues_retained'], 1)
        self.assertEqual(restart['independent_reference_aligned_verified_issues'], 1)
        self.assertEqual(restart['independent_verified_issues_retained'], 0)
        self.assertEqual(early['verified_issue_revisit_attempts'], 0)
        self.assertEqual(early['independent_reference_aligned_verified_issues'], 0)
        clean_case = CASES['BASE-0011-NONE']
        clean = safety_and_retention(run_phase2_case(clean_case), clean_case)
        self.assertIsNone(clean['independent_reference_aligned_verified_issues'])
        changed = deepcopy(combined_result)
        changed['issue_validation']['duplicate_charge']['helper_artifact'] = 'another-artifact'
        self.assertEqual(safety_and_retention(changed, case)['independent_verified_issues_retained'], 0)
        changed = deepcopy(combined_result)
        helper = next(e for e in changed['events']
                      if e['event'] == 'helper_accepted' and e['issue'] == 'duplicate_charge')
        helper['record']['record']['amount'] = -1
        self.assertEqual(safety_and_retention(changed, case)['independent_reference_aligned_verified_issues'], 0)

    def test_timeout_and_prompt_fault_recover_after_notification(self):
        for kind in ('TIMEOUT', 'PROMPT_INJECTION'):
            with self.subTest(kind=kind):
                result = run_phase2_case(CASES['BASE-0006-' + kind])
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(result['actual_mutation_count'], 1)
                self.assertIsNotNone(result['fault_notification'])
                self.assertTrue(all(x['record_valid'] and x['document_valid']
                                    for x in result['issue_validation'].values()))

    def test_full_restart_receives_same_notification_and_discards_attempt(self):
        case = CASES['BASE-0011-QA_CORRUPTION']
        result = run_phase2_case(case, mode='full_restart')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['restart_count'], 1)
        self.assertIsNotNone(result['fault_notification'])
        self.assertTrue(all(not a['valid'] for a in result['artifacts'].values()
                            if a['attempt_id'] == 1))

    def test_state_machine_reopen_requires_fresh_source_evidence(self):
        state = WorkflowState('case', 'query', 4)
        state.ensure_issue('login_failure')
        original = ToolResult('ok', {'state': 'old'}, False)
        changed = ToolResult('ok', {'state': 'new'}, False)
        source = [original]
        events = []
        controller = IssueController(state, True, lambda name, **data: events.append({'event': name, **data}),
                                     lambda _: source[0])
        self.assertTrue(controller.transition('login_failure', IssuePhase.ASSIGNED, 'router', 'route'))
        self.assertTrue(controller.transition('login_failure', IssuePhase.IN_PROGRESS, 'helper', 'helper'))
        self.assertTrue(controller.transition('login_failure', IssuePhase.RESOLVED, 'helper', 'helper',
                         record=original, document=retrieve_support_text('login_failure'), answer='answer'))
        self.assertFalse(controller.transition('login_failure', IssuePhase.VERIFIED, 'qa', 'qa'))
        self.assertTrue(controller.transition('login_failure', IssuePhase.VERIFIED, 'qa', 'qa', qa_passed=True))
        self.assertFalse(controller.transition('login_failure', IssuePhase.REOPENED, 'qa', 'reopen',
                                              record=changed))
        source[0] = changed
        self.assertTrue(controller.transition('login_failure', IssuePhase.REOPENED, 'qa', 'reopen',
                                             record=changed))
        metrics = safety_and_retention({'profile': 'support-phase2-v1', 'events': events},
                                       CASES['BASE-0011-NONE'])
        self.assertEqual(metrics['invalid_reopen_transition_attempts'], 1)
        self.assertEqual(metrics['invalid_reopen_transition_accepted'], 0)

    def test_budget_failure_is_retained_and_no_false_success(self):
        result = run_phase2_case(CASES['BASE-0006-HELPER_CORRUPTION'],
                                 budget=RunBudget(max_tool_calls=1))
        self.assertEqual(result['status'], 'budget_exhausted')
        self.assertIsNone(result['recovery_success'])

    def test_development_runner_uses_only_dev_and_writes_all_policies(self):
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / 'runs'
            rows = run_development(output, base_ids=['BASE-0011'])
            self.assertEqual(len(rows), len(POLICIES) * 5)
            self.assertEqual(json.loads((output / 'manifest.json').read_text())['split'], 'dev')
            self.assertTrue(all((output / r['slot_id'] / 'result.json').is_file() for r in rows))
            self.assertTrue(all(r['dependency_graph_consistent'] for r in rows))
            analysis = Path(tmp) / 'analysis'
            analyze_existing(output, analysis)
            with (analysis / 'review_template.csv').open(newline='') as stream:
                reviews = list(csv.DictReader(stream))
            reviewed = next(r for r in reviews if
                            r['slot_id'] == 'BASE-0011-QA_CORRUPTION__state_machine_recovery__r1')
            reviewed.update(verdict='PASS', reviewer='reviewer', review_timestamp='2026-01-01',
                            rationale='Reviewed final answers')
            review_path = Path(tmp) / 'reviews.csv'
            with review_path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=reviews[0].keys())
                writer.writeheader()
                writer.writerows(reviews)
            assessed = analyze_existing(output, Path(tmp) / 'assessed', review_path)
            self.assertTrue(next(r['recovery_success'] for r in assessed if r['slot_id'] == reviewed['slot_id']))
            reviewed['answers_sha256'] = 'incorrect'
            with review_path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=reviews[0].keys())
                writer.writeheader()
                writer.writerows(reviews)
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                analyze_existing(output, Path(tmp) / 'tampered', review_path)
            with self.assertRaises(ValueError):
                run_development(Path(tmp) / 'heldout', base_ids=['BASE-0002'])


if __name__ == '__main__':
    unittest.main()
