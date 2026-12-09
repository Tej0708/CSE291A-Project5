import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from workflow2_comparison import execute, prepare
from workflow2_judged_experiment import judge_saved, main, reanalyze_saved, validate_judgment


def assessment(context):
    issue = next(iter(context['original_authoritative_records']))
    record = context['original_authoritative_records'][issue]
    answer = context['answers'][0]['text']
    criteria = {}
    for name in ('record_alignment', 'relevance', 'grounding', 'coverage', 'status_responsibility'):
        source = ({'path': '/original_authoritative_records/' + issue, 'value': record}
                  if name == 'grounding' else
                  {'path': '/user_request', 'value': context['user_request']})
        criteria[name] = {
            'label': 'PASS', 'explanation': 'Supported by the evidence.',
            'answer_excerpts': [{'answer_index': 0, 'quote': answer}],
            'source_fields': [source], 'omissions': [], 'insufficient_evidence': [],
        }
    return {'criteria': criteria, 'overall_verdict': 'PASS', 'human_followup_needed': False}


class FakeJudge:
    def __init__(self, *, malformed=False, fail=False, usage=True):
        self._client = self
        self.chat = SimpleNamespace(completions=self)
        self.calls = []
        self.malformed, self.fail, self.usage = malformed, fail, usage

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError('provider failed')
        context = json.loads(kwargs['messages'][1]['content'])
        content = '{bad json' if self.malformed else json.dumps(assessment(context))
        return SimpleNamespace(
            choices=[SimpleNamespace(finish_reason='stop', message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=20, completion_tokens=5, total_tokens=25)
            if self.usage else None)


class JudgeExperimentTests(unittest.TestCase):
    def setUp(self):
        network = patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden'))
        network.start()
        self.addCleanup(network.stop)

    def _runs(self, root):
        prepare(root / 'manifest.json', backend='rule', base_ids=['BASE-0011'],
                scenarios=['NONE', 'QA_CORRUPTION'], policy_names=['oracle_combined'])
        execute(root / 'manifest.json', root / 'runs')

    def test_judge_budget_and_usage_are_separate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._runs(root)
            client = FakeJudge()
            report = judge_saved(root / 'runs', root / 'judged', model='judge',
                                 base_url='https://example.invalid/v1', request_limit=1,
                                 allow_provider_calls=True, client=client)
            rows = json.loads((root / 'judged/measurements.json').read_text())
            self.assertEqual(len(client.calls), 1)
            self.assertIn('authoritative=false on an ok technical tool record',
                          client.calls[0]['messages'][0]['content'])
            self.assertEqual(report['stop_reason'], 'judge_request_limit')
            self.assertEqual(report['judge_usage']['total_tokens'], 25)
            self.assertEqual(report['policies']['oracle_combined']['judge_verdicts'],
                             {'PASS': 1, 'UNREVIEWED': 1})
            self.assertEqual(sum(r['task_correct'] is True for r in rows), 1)
            self.assertTrue(all(r['total_tokens'] == 0 for r in rows))
            self.assertTrue((root / 'judged/judgments' / rows[0]['slot_id'] / 'started.json').exists())
            with self.assertRaises(FileExistsError):
                judge_saved(root / 'runs', root / 'judged', model='judge',
                            base_url='https://example.invalid/v1', request_limit=1,
                            allow_provider_calls=True, client=client)

    def test_invalid_or_failed_response_stops_without_retry(self):
        for kwargs, status in [({'malformed': True}, 'invalid_judge_response'),
                               ({'fail': True}, 'provider_error')]:
            with self.subTest(status=status), TemporaryDirectory() as tmp:
                root = Path(tmp)
                self._runs(root)
                client = FakeJudge(**kwargs)
                report = judge_saved(root / 'runs', root / 'judged', model='judge',
                                     base_url='https://example.invalid/v1', request_limit=10,
                                     allow_provider_calls=True, client=client)
                self.assertEqual(report['stop_reason'], status)
                self.assertEqual(len(client.calls), 1)
                rows = json.loads((root / 'judged/measurements.json').read_text())
                self.assertEqual(sum(r['judge_verdict'] == 'UNREVIEWED' for r in rows), 1)
                self.assertEqual(report['judge_usage']['total_tokens'], 25 if kwargs.get('malformed') else None)

    def test_no_completed_slots_and_missing_usage(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'runs').mkdir()
            prepare(root / 'runs/manifest.json', backend='rule', base_ids=['BASE-0011'],
                    scenarios=['NONE'], policy_names=['oracle_combined'])
            client = FakeJudge()
            report = judge_saved(root / 'runs', root / 'judged', model='judge',
                                 base_url='https://example.invalid/v1', request_limit=1,
                                 allow_provider_calls=True, client=client)
            self.assertEqual(len(client.calls), 0)
            self.assertIsNone(report['policies']['oracle_combined']['workflow_total_tokens'])
            self.assertEqual(report['policies']['oracle_combined']['judge_verdicts'], {'UNREVIEWED': 1})
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._runs(root)
            report = judge_saved(root / 'runs', root / 'judged', model='judge',
                                 base_url='https://example.invalid/v1', request_limit=3,
                                 allow_provider_calls=True, client=FakeJudge(usage=False))
            self.assertIsNone(report['judge_usage']['total_tokens'])

    def test_reanalysis_preserves_judgments_without_calls_and_checks_hashes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._runs(root)
            client = FakeJudge()
            original = judge_saved(root / 'runs', root / 'judged', model='judge',
                                   base_url='https://example.invalid/v1', request_limit=1,
                                   allow_provider_calls=True, client=client)
            report = reanalyze_saved(root / 'runs', root / 'judged', root / 'reanalysis')
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(report['judge_usage'], original['judge_usage'])
            self.assertEqual(report['policies']['oracle_combined']['judge_verdicts'],
                             original['policies']['oracle_combined']['judge_verdicts'])
            self.assertEqual(report['policies']['oracle_combined']['safety_measured_runs'], 2)
            self.assertEqual(report['policies']['oracle_combined']['retention_measured_runs'], 1)
            self.assertIsNone(report['policies']['oracle_combined']['independent_verified_issue_retention_rate'])
            result_path = next((root / 'judged/judgments').glob('*/result.json'))
            result = json.loads(result_path.read_text())
            result['answers_sha256'] = 'tampered'
            result_path.write_text(json.dumps(result))
            with self.assertRaisesRegex(ValueError, 'does not match'):
                reanalyze_saved(root / 'runs', root / 'judged', root / 'tampered')

    def test_evidence_quotes_and_pointers_are_checked(self):
        context = {'kind': 'bundle', 'execution_completed': True, 'user_request': 'Help',
                   'expected_issues': ['login'], 'answers': [{'assigned_issue': 'login', 'text': 'Try again'}],
                   'original_authoritative_records': {'login': {'state': 'retry'}},
                   'observed_records': {}, 'workflow_context': {}}
        result = assessment(context)
        self.assertEqual(validate_judgment(json.dumps(result), context)['overall_verdict'], 'PASS')
        result['criteria']['grounding']['answer_excerpts'][0]['quote'] = 'fabricated'
        with self.assertRaisesRegex(ValueError, 'Fabricated answer quote'):
            validate_judgment(json.dumps(result), context)
        result = assessment(context)
        result['criteria']['grounding']['source_fields'][0]['value'] = {'state': 'fabricated'}
        with self.assertRaisesRegex(ValueError, 'Fabricated source evidence'):
            validate_judgment(json.dumps(result), context)
        result = assessment(context)
        result['criteria']['record_alignment']['label'] = 'FAIL'
        result['overall_verdict'] = 'DATA_ISSUE'
        result['human_followup_needed'] = True
        self.assertEqual(validate_judgment(json.dumps(result), context)['overall_verdict'], 'DATA_ISSUE')

    def test_run_prepares_all_scenarios_with_matched_policies(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch('workflow2_judged_experiment.execute', return_value={'stop_reason': None}) as execute_mock:
                status = main(['run', '--output', str(root / 'out'),
                               '--workflow-model', 'model', '--workflow-base-url', 'https://example.invalid/v1',
                               '--workflow-request-limit', '100', '--base-case', 'BASE-0011',
                               '--allow-workflow-calls'])
            manifest = json.loads((root / 'out/manifest.json').read_text())
            self.assertEqual(status, 0)
            self.assertEqual(len(manifest['policies']), 6)
            self.assertEqual(set(manifest['scenarios']),
                             {'NONE', 'QA_CORRUPTION', 'HELPER_CORRUPTION', 'TIMEOUT', 'PROMPT_INJECTION'})
            self.assertEqual(len(manifest['run_order']), 30)
            execute_mock.assert_called_once()

    def test_explicit_opt_in_and_endpoint_required(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, 'explicit'):
                judge_saved(root, root / 'out', model='judge', base_url='https://example.invalid',
                            request_limit=1, client=FakeJudge())
            with self.assertRaisesRegex(ValueError, 'HTTPS'):
                judge_saved(root, root / 'out', model='judge', base_url='http://example.invalid',
                            request_limit=1, allow_provider_calls=True, client=FakeJudge())


if __name__ == '__main__':
    unittest.main()
