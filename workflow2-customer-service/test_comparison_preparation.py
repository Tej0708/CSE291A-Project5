"""Provider-free preparation and validation of the small matched comparison."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import workflow2_comparison as comparison
from csa_workflow.phase2 import STAGE_NOTIFICATION


SELECTED_POLICIES = (
    'oracle_full_restart', 'oracle_always_verify', 'oracle_selective_recovery',
)
SELECTED_SCENARIOS = ('NONE', 'HELPER_CORRUPTION', 'QA_CORRUPTION')
SELECTED_BASES = ('BASE-0011', 'BASE-0016')


class ComparisonPreparationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for target in ('workflow2_comparison.OpenAIClient',
                       'workflow2_comparison.load_dotenv'):
            guard = patch(target, side_effect=AssertionError('Provider setup forbidden'))
            guard.start()
            self.addCleanup(guard.stop)
        network = patch.object(socket.socket, 'connect',
                               side_effect=AssertionError('Network forbidden'))
        network.start()
        self.addCleanup(network.stop)

    def prepare(self, **overrides):
        arguments = dict(
            backend='openai', model='test-model', base_url='https://example.invalid/v1',
            request_limit=150, base_ids=list(SELECTED_BASES),
            policy_names=list(SELECTED_POLICIES), scenarios=list(SELECTED_SCENARIOS),
        )
        arguments.update(overrides)
        path = self.root / 'manifest.json'
        return path, comparison.prepare(path, **arguments)

    def reseal(self, manifest, path):
        body = {key: value for key, value in manifest.items() if key != 'manifest_id'}
        manifest['manifest_id'] = comparison.digest_json(body)
        path.write_text(json.dumps(manifest), encoding='utf-8')

    def test_prepare_and_preflight_are_read_only_without_provider_setup(self):
        path, manifest = self.prepare()
        self.assertEqual(manifest['expected_run_count'], 18)
        self.assertEqual(set(manifest['base_case_ids']), set(SELECTED_BASES))
        self.assertEqual(set(manifest['scenarios']), set(SELECTED_SCENARIOS))
        self.assertEqual(set(manifest['policies']), set(SELECTED_POLICIES))
        self.assertEqual(manifest['notification_protocol']['oracle'], STAGE_NOTIFICATION)
        tuples = {(row['base_case_id'], row['scenario'], row['policy'], row['repetition'])
                  for row in manifest['run_order']}
        self.assertEqual(tuples, {
            (base, scenario, policy, 1)
            for base in SELECTED_BASES for scenario in SELECTED_SCENARIOS
            for policy in SELECTED_POLICIES
        })
        before = path.read_bytes()
        report = comparison.preflight(path)
        self.assertEqual(report['planned_runs'], 18)
        self.assertEqual(report['effective_request_limit'], 150)
        self.assertEqual(report['max_model_dispatches'], 18 * 40)
        self.assertIsNone(report['estimated_usd'])
        self.assertEqual(report['provider_calls_made'], 0)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_cli_selectors_and_preflight_do_not_execute(self):
        path = self.root / 'cli_manifest.json'
        arguments = [
            'prepare', '--backend', 'openai', '--model', 'test-model',
            '--base-url', 'https://example.invalid/v1', '--request-limit', '150',
            '--output', str(path),
        ]
        for base in SELECTED_BASES:
            arguments.extend(['--base-case', base])
        for scenario in SELECTED_SCENARIOS:
            arguments.extend(['--scenario', scenario])
        for policy in SELECTED_POLICIES:
            arguments.extend(['--policy', policy])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(comparison.main(arguments), 0)
        self.assertEqual(json.loads(path.read_text())['expected_run_count'], 18)
        captured = io.StringIO()
        with redirect_stdout(captured):
            self.assertEqual(comparison.main(['preflight', '--manifest', str(path)]), 0)
        report = json.loads(captured.getvalue())
        self.assertEqual(report['planned_runs'], 18)
        self.assertEqual(report['provider_calls_made'], 0)

    def test_selection_order_is_canonical(self):
        _, manifest = self.prepare(
            policy_names=list(reversed(SELECTED_POLICIES)),
            scenarios=list(reversed(SELECTED_SCENARIOS)),
        )
        self.assertEqual(list(manifest['policies']),
                         [name for name in comparison.POLICIES if name in SELECTED_POLICIES])
        self.assertEqual(manifest['scenarios'],
                         [name for name in comparison.SCENARIOS if name in SELECTED_SCENARIOS])

    def test_empty_duplicate_or_unknown_selectors_are_rejected(self):
        for key, value in (
            ('policy_names', []), ('scenarios', []),
            ('policy_names', ['oracle_always_verify', 'oracle_always_verify']),
            ('scenarios', ['NONE', 'NONE']),
            ('policy_names', ['missing_policy']), ('scenarios', ['MISSING_SCENARIO']),
        ):
            with self.subTest(key=key, value=value):
                with self.assertRaises(ValueError):
                    self.prepare(**{key: value})
                self.assertFalse((self.root / 'manifest.json').exists())

    def test_resealed_manifest_cannot_change_budget_policy_or_schedule(self):
        path, original = self.prepare()
        for mutation in ('budget', 'policy', 'schedule'):
            with self.subTest(mutation=mutation):
                manifest = json.loads(json.dumps(original))
                if mutation == 'budget':
                    manifest['budget']['max_model_calls'] = 1
                elif mutation == 'policy':
                    manifest['policies']['oracle_full_restart']['mode'] = 'always_verify'
                else:
                    manifest['run_order'].pop()
                    manifest['expected_run_count'] = len(manifest['run_order'])
                self.reseal(manifest, path)
                with self.assertRaises(ValueError):
                    comparison.preflight(path)

    def test_model_execution_requires_explicit_opt_in_before_side_effects(self):
        path, _ = self.prepare()
        output = self.root / 'must_not_exist'
        with self.assertRaises((PermissionError, ValueError)):
            comparison.execute(path, output)
        self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
