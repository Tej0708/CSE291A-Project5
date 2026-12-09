"""Run matched Workflow 2 experiments and judge their saved final answers."""
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

from csa_workflow.llm import OpenAIClient, load_dotenv
from workflow2_comparison import analyze, digest_bytes, digest_json, execute, prepare, write

ROOT = Path(__file__).resolve().parent
RUBRIC = ROOT / 'BASELINE_EVALUATION_RULES.md'
POLICIES = ('oracle_unprotected', 'oracle_full_restart', 'oracle_always_verify',
            'oracle_state_machine', 'oracle_selective_recovery', 'oracle_combined')
CONTRACT_PATH = (ROOT / 'results/workflow2_phase1_20261103_210112/'
                 'analysis_llm_judge_20261104_v1/judge_workflow2.py')
spec = importlib.util.spec_from_file_location('workflow2_saved_judge_contract', CONTRACT_PATH)
if spec is None or spec.loader is None:
    raise ImportError('Cannot load the existing saved-answer judge contract')
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


def _validate_endpoint(base_url):
    parsed = urlsplit(base_url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Judge base URL must be HTTPS without credentials, query or fragment')


def validate_judgment(text, context):
    return contract.validate(json.loads(text), context)


def _usage(response):
    usage = getattr(response, 'usage', None)
    if usage is None:
        return {'input_tokens': None, 'output_tokens': None, 'total_tokens': None}
    values = {name: getattr(usage, field, None) for name, field in (
        ('input_tokens', 'prompt_tokens'), ('output_tokens', 'completion_tokens'),
        ('total_tokens', 'total_tokens'))}
    if any(v is not None and (type(v) is not int or v < 0) for v in values.values()):
        raise ValueError('Provider returned invalid token usage')
    return values


def _aggregate(rows):
    summary = {}
    for policy in sorted({row['policy'] for row in rows}):
        group = [r for r in rows if r['policy'] == policy]
        scored = [r for r in group if r['task_correct'] is not None]
        measured = [r for r in group if r.get('status') not in ('NOT_RUN', 'PARTIAL')]
        transitions = [r['transition_metrics'] for r in measured if r.get('transition_metrics') is not None]
        safety = [r['safety_and_retention'] for r in measured if r.get('safety_and_retention') is not None]
        def total(field):
            values = [r.get(field) for r in measured]
            return sum(values) if values and all(v is not None for v in values) else None
        def safety_total(field):
            if len(safety) != len(measured):
                return None
            values = [item[field] for item in safety if item[field] is not None]
            return sum(values) if values else None
        eligible = safety_total('independent_reference_aligned_verified_issues')
        retained = safety_total('independent_verified_issues_retained')
        summary[policy] = {
            'planned': len(group), 'statuses': dict(Counter(r['status'] for r in group)),
            'metric_scope': 'Runs with completed result receipts; partial and unrun slots excluded.',
            'measured_runs': len(measured),
            'faults_activated': sum(r.get('fault_activated') is True for r in group),
            'judge_verdicts': dict(Counter(r['judge_verdict'] for r in group)),
            'correctness_numerator': sum(r['task_correct'] is True for r in scored),
            'correctness_denominator': len(scored),
            'correctness_unknown': len(group) - len(scored),
            'correctness_rate': (sum(r['task_correct'] is True for r in scored) / len(scored)
                                 if scored else None),
            'workflow_model_calls': total('model_calls'),
            'workflow_input_tokens': total('input_tokens'),
            'workflow_output_tokens': total('output_tokens'),
            'workflow_total_tokens': total('total_tokens'),
            'workflow_e2e_latency_ms': total('e2e_latency_ms'),
            'workflow_recovery_latency_ms': total('recovery_latency_ms'),
            'invalid_transitions_attempted': (sum(t['invalid_attempted'] for t in transitions)
                                              if len(transitions) == len(measured) and measured else None),
            'invalid_transitions_accepted': (sum(t['invalid_accepted'] for t in transitions)
                                             if len(transitions) == len(measured) and measured else None),
            'downstream_executions_prevented': (sum(t['downstream_prevented'] for t in transitions)
                                               if len(transitions) == len(measured) and measured else None),
            'safety_measured_runs': len(safety),
            'verified_issue_revisit_attempts': safety_total('verified_issue_revisit_attempts'),
            'verified_issue_revisit_rejected': safety_total('verified_issue_revisit_rejected'),
            'unauthorized_verified_issue_revisit_accepted': safety_total('unauthorized_verified_issue_revisit_accepted'),
            'verified_issue_revisit_unclassified': safety_total('verified_issue_revisit_unclassified'),
            'invalid_reopen_transition_attempts': safety_total('invalid_reopen_transition_attempts'),
            'invalid_reopen_transition_accepted': safety_total('invalid_reopen_transition_accepted'),
            'retention_measured_runs': sum(item['independent_reference_aligned_verified_issues'] is not None
                                           for item in safety),
            'independent_reference_aligned_verified_issues': eligible,
            'independent_verified_issues_retained': retained,
            'independent_verified_issue_retention_rate': (retained / eligible if eligible else None),
        }
    return summary


def _judge_context(template):
    answers = json.loads(template['answers'])
    return {
        'kind': 'bundle', 'execution_completed': True,
        'user_request': template['user_query'], 'expected_issues': json.loads(template['expected_issues']),
        'answers': [{'assigned_issue': issue, 'text': text} for issue, text in answers.items()],
        'original_authoritative_records': json.loads(template['reference_records']),
        'observed_records': json.loads(template['observed_records']),
        'workflow_context': {'disposition': 'final_retained_bundle',
                             'customer_delivery': 'not_observed', 'composition_agent': False},
    }


def _attach_paired_judgments(rows):
    index = {(r['case_id'], r['repetition'], r['policy']): r for r in rows}
    for row in rows:
        for policy, comparison in row.get('paired_comparisons', {}).items():
            other = index.get((row['case_id'], row['repetition'], policy))
            comparison['baseline_judge_verdict'] = other['judge_verdict'] if other else None
            comparison['baseline_task_correct_llm'] = other['task_correct'] if other else None


def _summary(rows):
    return {'policies': _aggregate(rows),
            'by_scenario': {scenario: _aggregate([r for r in rows if r['scenario'] == scenario])
                            for scenario in sorted({r['scenario'] for r in rows})}}


def judge_saved(run_dir, output, *, model, base_url, request_limit,
                allow_provider_calls=False, client=None):
    """Assess each completed run once; preserve failures and never auto-retry."""
    if not allow_provider_calls:
        raise ValueError('Judge execution requires explicit --allow-judge-calls')
    if not model or type(request_limit) is not int or request_limit < 1:
        raise ValueError('Judge model and positive request limit are required')
    _validate_endpoint(base_url)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    analysis_dir = output / 'workflow_analysis'
    rows = analyze(run_dir, analysis_dir)
    template_path = analysis_dir / 'review_template.csv'
    templates = {}
    if template_path.exists():
        with template_path.open(newline='', encoding='utf-8') as stream:
            templates = {row['slot_id']: row for row in csv.DictReader(stream)}
    rubric = RUBRIC.read_text(encoding='utf-8')
    system = (contract.PROMPT
              + '\nIn these fixtures, authoritative=true identifies billing system-of-record tools; '
              'authoritative=false on an ok technical tool record does not make its contents invalid. '
              'Use the clean reference technical records as evidence for technical answers.\n\n'
              + rubric)
    source_manifest = json.loads((Path(run_dir) / 'manifest.json').read_text())
    write(output / 'judge_manifest.json', {
        'schema': 'workflow2-llm-judge-v1', 'workflow_manifest_id': source_manifest['manifest_id'],
        'model': model, 'base_url': base_url, 'temperature': 0,
        'max_retries': 0, 'timeout_seconds': 120, 'request_limit': request_limit,
        'rubric_sha256': digest_bytes(rubric.encode()), 'system_prompt_sha256': digest_bytes(system.encode()),
        'judge_contract_sha256': digest_bytes(CONTRACT_PATH.read_bytes()),
        'judge_script_sha256': digest_bytes(Path(__file__).read_bytes()),
        'workflow_model': source_manifest['model'],
        'same_model_as_workflow': (model == source_manifest['model']
                                   and base_url.rstrip('/') == (source_manifest['base_url'] or '').rstrip('/')),
        'judge_usage_accounting': 'Separate from workflow metrics; USD cost unknown.',
        'limitations': ['LLM judgments are not human review.', 'No automatic retry or resume.',
                        'Early oracle notification may prevent invalid transitions.'],
    })
    attempts, stopped = [], None
    judgments = output / 'judgments'
    judgments.mkdir()
    for row in rows:
        row['judge_verdict'], row['task_correct'], row['judge_request_id'] = 'UNREVIEWED', None, None
    for row in rows:
        if row['status'] in ('NOT_RUN', 'PARTIAL'):
            continue
        template = templates[row['slot_id']]
        answers = json.loads(template['answers'])
        if row['status'] != 'completed' or not row['expected_issue_coverage'] or not answers:
            row['task_correct'] = False
            row['judge_verdict'] = 'NOT_JUDGED_INCOMPLETE'
            continue
        if stopped:
            continue
        if len(attempts) >= request_limit:
            stopped = 'judge_request_limit'
            continue
        if client is None:
            load_dotenv()
            client = OpenAIClient(model=model, temperature=0, base_url=base_url,
                                  api_key=os.environ.get('JUDGE_API_KEY'))
            if (client.model != model or client._client.base_url.host != urlsplit(base_url).hostname):
                raise ValueError('Judge client does not match the requested configuration')
            client._client = client._client.with_options(max_retries=0, timeout=120)
        context = _judge_context(template)
        request = {
            'slot_id': row['slot_id'], 'result_sha256': template['result_sha256'],
            'answers_sha256': template['answers_sha256'], 'context_sha256': digest_json(context),
            'request_number': len(attempts) + 1,
        }
        directory = judgments / row['slot_id']
        directory.mkdir()
        write(directory / 'started.json', request)
        row['judge_request_id'] = request['request_number']
        started = perf_counter()
        try:
            response = client._client.chat.completions.create(
                model=model, temperature=0,
                messages=[{'role': 'system', 'content': system},
                          {'role': 'user', 'content': json.dumps(context, ensure_ascii=True)}])
        except Exception as exc:
            attempts.append({**request, 'status': 'provider_error', 'error_type': type(exc).__name__,
                             'duration_ms': (perf_counter() - started) * 1000, 'usage': None})
            write(directory / 'result.json', attempts[-1])
            row['judge_verdict'] = 'JUDGE_ERROR'
            stopped = 'provider_error'
            continue
        duration = (perf_counter() - started) * 1000
        content = None
        usage = None
        try:
            usage = _usage(response)
            choice = response.choices[0]
            content = choice.message.content
            if choice.finish_reason != 'stop':
                raise ValueError('Judge response did not finish normally')
            judgment = validate_judgment(content, context)
            verdict = judgment['overall_verdict']
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            attempts.append({**request, 'status': 'invalid_response', 'error_type': type(exc).__name__,
                             'reason': str(exc), 'duration_ms': duration, 'raw_response': content,
                             'usage': usage})
            write(directory / 'result.json', attempts[-1])
            row['judge_verdict'] = 'INVALID_JUDGE_RESPONSE'
            stopped = 'invalid_judge_response'
            continue
        attempts.append({**request, 'status': 'completed', 'duration_ms': duration,
                         'usage': usage, 'judgment': judgment, 'verdict': verdict, 'raw_response': content})
        write(directory / 'result.json', attempts[-1])
        row['judge_verdict'], row['judge_request_id'] = verdict, request['request_number']
        if verdict in ('PASS', 'FAIL') and row['retained_record_alignment'] is True:
            row['task_correct'] = (verdict == 'PASS' and row['all_issues_resolved']
                                   and row['sanity_passed'] and row['dependency_graph_consistent'] is not False)
    _attach_paired_judgments(rows)
    write(output / 'measurements.json', rows)
    token_fields = ('input_tokens', 'output_tokens', 'total_tokens')
    usage_totals = {}
    for field in token_fields:
        values = [attempt['usage'].get(field) if attempt.get('usage') else None for attempt in attempts]
        usage_totals[field] = sum(values) if all(v is not None for v in values) else None
    summary = {**_summary(rows),
               'judge_requests': len(attempts),
               'judge_statuses': dict(Counter(a['status'] for a in attempts)),
               'judge_usage': usage_totals,
               'judge_latency_ms': sum(a['duration_ms'] for a in attempts),
               'judge_cost_usd': None, 'stop_reason': stopped,
               'generated_at': datetime.now(timezone.utc).isoformat(),
               'note': 'Judge judgments and usage are separate from workflow calls and human reviews.'}
    write(output / 'summary.json', summary)
    return summary


def reanalyze_saved(run_dir, judged_dir, output):
    """Recompute metrics offline while verifying and retaining saved judge assessments."""
    run_dir, judged_dir, output = Path(run_dir), Path(judged_dir), Path(output)
    original_manifest = json.loads((judged_dir / 'judge_manifest.json').read_text())
    workflow_manifest = json.loads((run_dir / 'manifest.json').read_text())
    if original_manifest['workflow_manifest_id'] != workflow_manifest['manifest_id']:
        raise ValueError('Judge and workflow manifest identities differ')
    if original_manifest['judge_contract_sha256'] != digest_bytes(CONTRACT_PATH.read_bytes()):
        raise ValueError('Saved judge contract differs from the current validation contract')
    previous_summary = json.loads((judged_dir / 'summary.json').read_text())
    output.mkdir(parents=True, exist_ok=False)
    analysis_dir = output / 'workflow_analysis'
    rows = analyze(run_dir, analysis_dir)
    template_path = analysis_dir / 'review_template.csv'
    templates = {}
    if template_path.exists():
        with template_path.open(newline='', encoding='utf-8') as stream:
            templates = {row['slot_id']: row for row in csv.DictReader(stream)}
    imported, imported_statuses = set(), Counter()
    for row in rows:
        row['judge_verdict'], row['task_correct'], row['judge_request_id'] = 'UNREVIEWED', None, None
        if row['status'] in ('NOT_RUN', 'PARTIAL'):
            continue
        template = templates[row['slot_id']]
        answers = json.loads(template['answers'])
        if row['status'] != 'completed' or not row['expected_issue_coverage'] or not answers:
            row['task_correct'] = False
            row['judge_verdict'] = 'NOT_JUDGED_INCOMPLETE'
            continue
        request_dir = judged_dir / 'judgments' / row['slot_id']
        started_path, result_path = request_dir / 'started.json', request_dir / 'result.json'
        if not started_path.exists():
            continue
        imported.add(row['slot_id'])
        request = json.loads(started_path.read_text())
        context = _judge_context(template)
        expected = {'slot_id': row['slot_id'], 'result_sha256': template['result_sha256'],
                    'answers_sha256': template['answers_sha256'], 'context_sha256': digest_json(context)}
        if any(request.get(key) != value for key, value in expected.items()):
            raise ValueError('Saved judge request does not match workflow results: ' + row['slot_id'])
        row['judge_request_id'] = request['request_number']
        if not result_path.exists():
            row['judge_verdict'] = 'JUDGE_UNFINISHED'
            continue
        result = json.loads(result_path.read_text())
        imported_statuses[result['status']] += 1
        if any(result.get(key) != value for key, value in request.items()):
            raise ValueError('Saved judge result does not match its request: ' + row['slot_id'])
        if result['status'] == 'provider_error':
            row['judge_verdict'] = 'JUDGE_ERROR'
        elif result['status'] == 'invalid_response':
            row['judge_verdict'] = 'INVALID_JUDGE_RESPONSE'
        elif result['status'] == 'completed':
            judgment = validate_judgment(result['raw_response'], context)
            if judgment != result['judgment'] or judgment['overall_verdict'] != result['verdict']:
                raise ValueError('Saved judgment does not match validated response: ' + row['slot_id'])
            verdict = judgment['overall_verdict']
            row['judge_verdict'] = verdict
            if verdict in ('PASS', 'FAIL') and row['retained_record_alignment'] is True:
                row['task_correct'] = (verdict == 'PASS' and row['all_issues_resolved']
                                       and row['sanity_passed'] and row['dependency_graph_consistent'] is not False)
        else:
            raise ValueError('Unknown saved judge request status: ' + row['slot_id'])
    saved = {path.name for path in (judged_dir / 'judgments').iterdir() if path.is_dir()}
    if (saved != imported or len(imported) != previous_summary['judge_requests']
            or dict(imported_statuses) != previous_summary['judge_statuses']):
        raise ValueError('Saved judgment inventory does not match the previous summary')
    _attach_paired_judgments(rows)
    write(output / 'measurements.json', rows)
    summary = {**_summary(rows),
               'judge_requests': previous_summary['judge_requests'],
               'judge_statuses': previous_summary['judge_statuses'],
               'judge_usage': previous_summary['judge_usage'],
               'judge_latency_ms': previous_summary['judge_latency_ms'],
               'judge_cost_usd': previous_summary['judge_cost_usd'],
               'stop_reason': previous_summary['stop_reason'],
               'generated_at': datetime.now(timezone.utc).isoformat(),
               'source_judge_manifest_sha256': digest_bytes((judged_dir / 'judge_manifest.json').read_bytes()),
               'source_judge_summary_sha256': digest_bytes((judged_dir / 'summary.json').read_bytes()),
               'note': 'Offline reanalysis of existing LLM judgments; no provider calls or reassessment.'}
    write(output / 'summary.json', summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run', help='Prepare and execute the matched workflow experiment')
    run.add_argument('--output', required=True, help='New directory for all run artifacts')
    run.add_argument('--workflow-model', required=True)
    run.add_argument('--workflow-base-url', required=True)
    run.add_argument('--workflow-request-limit', type=int, required=True)
    run.add_argument('--base-case', action='append', dest='base_ids', required=True)
    run.add_argument('--repetitions', type=int, default=1)
    run.add_argument('--seed', type=int, default=42)
    run.add_argument('--allow-workflow-calls', action='store_true')
    judge = sub.add_parser('judge', help='Judge existing experiment outputs')
    judge.add_argument('--run-dir', required=True)
    judge.add_argument('--output', required=True)
    judge.add_argument('--judge-model', required=True)
    judge.add_argument('--judge-base-url', required=True)
    judge.add_argument('--judge-request-limit', type=int, required=True)
    judge.add_argument('--allow-judge-calls', action='store_true')
    reanalyze = sub.add_parser('reanalyze', help='Add metrics to existing judgments without model calls')
    reanalyze.add_argument('--run-dir', required=True)
    reanalyze.add_argument('--judged-dir', required=True)
    reanalyze.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    if args.command == 'run':
        if not args.allow_workflow_calls:
            parser.error('run requires --allow-workflow-calls')
        output = Path(args.output)
        output.mkdir(parents=True, exist_ok=False)
        manifest_path = output / 'manifest.json'
        prepare(manifest_path, backend='openai', model=args.workflow_model,
                base_url=args.workflow_base_url, request_limit=args.workflow_request_limit,
                base_ids=args.base_ids, repetitions=args.repetitions, seed=args.seed,
                policy_names=POLICIES)
        result = execute(manifest_path, output / 'workflow', allow_provider_calls=True)
        return 2 if result['stop_reason'] else 0
    if args.command == 'reanalyze':
        reanalyze_saved(args.run_dir, args.judged_dir, args.output)
        return 0
    result = judge_saved(args.run_dir, args.output, model=args.judge_model,
                         base_url=args.judge_base_url, request_limit=args.judge_request_limit,
                         allow_provider_calls=args.allow_judge_calls)
    return 2 if result['stop_reason'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
