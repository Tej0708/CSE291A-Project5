import csv
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from run_fault_audit import ScriptedLLM
from test_recovery_smoke_pilot import FakeSDK, client
from workflow2_comparison import analyze, execute, prepare, validate_manifest


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        network = patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden'))
        network.start()
        self.addCleanup(network.stop)

    def test_paired_offline_matrix_and_review(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = prepare(root / 'manifest.json', backend='rule',
                               base_ids=['BASE-0011'], repetitions=1)
            self.assertEqual(len(manifest['run_order']), 45)
            self.assertEqual(len(manifest['policies']), 9)
            self.assertIn('different notification', manifest['notification_protocol']['comparability'])
            execute(root / 'manifest.json', root / 'runs')
            rows = analyze(root / 'runs', root / 'analysis')
            self.assertEqual(len(rows), 45)
            self.assertTrue(all(r['status'] == 'completed' for r in rows
                                if r['policy'] != 'oracle_state_machine'))
            self.assertTrue(all(r['sanity_passed'] for r in rows))
            qa = [r for r in rows if r['scenario'] == 'QA_CORRUPTION']
            self.assertTrue(all(r['fault_activated'] for r in qa))
            self.assertTrue(all(not r['fault_notified'] for r in qa if r['group'] == 'historical'))
            self.assertTrue(all(r['fault_notified'] for r in qa if r['group'] == 'oracle'))
            self.assertTrue(all(r['recovery_success'] is None for r in rows))
            combined = next(r for r in rows if r['policy'] == 'oracle_combined')
            self.assertFalse(combined['paired_comparisons']['phase1_always_verify']['notification_conditions_match'])
            self.assertTrue(combined['paired_comparisons']['oracle_full_restart']['notification_conditions_match'])
            self.assertTrue(combined['paired_comparisons']['oracle_always_verify']['notification_conditions_match'])
            selective = next(r for r in rows if r['policy'] == 'oracle_selective_recovery')
            self.assertTrue(selective['paired_comparisons']['oracle_always_verify']['notification_conditions_match'])
            with (root / 'analysis/review_template.csv').open(newline='') as stream:
                reviews = list(csv.DictReader(stream))
            selected = next(r for r in reviews if
                            r['slot_id'] == 'BASE-0011-QA_CORRUPTION__oracle_combined__r1')
            selected.update(verdict='PASS', reviewer='reviewer', review_timestamp='2026-01-01',
                            rationale='Reviewed final outputs')
            review_path = root / 'reviews.csv'
            with review_path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=reviews[0].keys())
                writer.writeheader()
                writer.writerows(reviews)
            reviewed = analyze(root / 'runs', root / 'reviewed', review_path)
            self.assertTrue(next(r['recovery_success'] for r in reviewed
                                 if r['slot_id'] == selected['slot_id']))
            self.assertTrue(next(r['task_correct'] for r in reviewed
                                 if r['slot_id'] == selected['slot_id']))
            selected['result_sha256'] = 'incorrect'
            with review_path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=reviews[0].keys())
                writer.writeheader()
                writer.writerows(reviews)
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                analyze(root / 'runs', root / 'tampered', review_path)
            with self.assertRaises(FileExistsError):
                execute(root / 'manifest.json', root / 'runs')

    def test_live_cap_and_partial_slots_are_preserved(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare(root / 'manifest.json', backend='openai', model='api-glm-5.3-flash',
                    base_url='https://example.invalid/v1', request_limit=1,
                    base_ids=['BASE-0011'])
            sdk = FakeSDK()
            sdk.fixture = ScriptedLLM(['duplicate_charge', 'installation_failure'])
            sdk.base_url = SimpleNamespace(host='example.invalid')
            fake_client = client(sdk)
            with patch('workflow2_comparison.OpenAIClient', return_value=fake_client), \
                    patch('workflow2_comparison.load_dotenv'):
                execute(root / 'manifest.json', root / 'runs', allow_provider_calls=True)
            self.assertEqual(len(sdk.requests), 1)
            summary = json.loads((root / 'runs/execution_summary.json').read_text())
            self.assertEqual(summary['provider_gate']['provider_requests'], 1)
            self.assertEqual(summary['completed_slots'], 1)
            self.assertEqual(summary['stop_reason'], 'budget_exhausted')
            rows = analyze(root / 'runs', root / 'analysis')
            self.assertEqual(len(rows), 45)
            self.assertEqual(sum(r['status'] == 'NOT_RUN' for r in rows), 44)
            first = next(r for r in rows if r['status'] != 'NOT_RUN')
            self.assertEqual(first['status'], 'budget_exhausted')
            self.assertTrue(first['sanity_passed'])

    def test_mock_model_runs_both_groups_with_usage_accounting(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare(root / 'manifest.json', backend='openai', model='api-glm-5.3-flash',
                    base_url='https://example.invalid/v1', request_limit=500,
                    base_ids=['BASE-0011'])
            sdk = FakeSDK()
            sdk.fixture = ScriptedLLM(['duplicate_charge', 'installation_failure'])
            sdk.base_url = SimpleNamespace(host='example.invalid')
            with patch('workflow2_comparison.OpenAIClient', return_value=client(sdk)), \
                    patch('workflow2_comparison.load_dotenv'):
                execute(root / 'manifest.json', root / 'runs', allow_provider_calls=True)
            rows = analyze(root / 'runs', root / 'analysis')
            self.assertEqual(len(rows), 45)
            self.assertTrue(all(r.get('sanity_passed') for r in rows))
            self.assertEqual(sum(r['model_calls'] for r in rows), len(sdk.requests))
            self.assertTrue(all(r['total_tokens'] == 19 * r['model_calls'] for r in rows))
            self.assertTrue(all(r['estimated_observed_usd'] is None for r in rows))

    def test_protocol_validation_and_heldout_guard(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, 'positive request limit'):
                prepare(root / 'bad.json', backend='openai', model='fake', base_url='https://example.invalid')
            with self.assertRaisesRegex(ValueError, 'without credentials'):
                prepare(root / 'url.json', backend='openai', model='fake',
                        base_url='https://user:password@example.invalid', request_limit=1)
            with self.assertRaisesRegex(ValueError, 'Held-out'):
                prepare(root / 'heldout.json', backend='rule', split='test')
            manifest = prepare(root / 'good.json', backend='rule', base_ids=['BASE-0011'])
            validate_manifest(manifest)
            manifest['run_order'].reverse()
            with self.assertRaisesRegex(ValueError, 'identity'):
                validate_manifest(manifest)


if __name__ == '__main__':
    unittest.main()
