"""Prepare, execute, and review a paired Phase 1 / Phase 2 comparison."""
import argparse
from collections import Counter
import csv
from dataclasses import asdict
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import random
from urllib.parse import urlsplit

from csa_workflow import services
from csa_workflow.cost_metrics import summarize
from csa_workflow.dataset import load_cases
from csa_workflow.llm import OpenAIClient, load_dotenv
from csa_workflow.phase2 import Phase2Runner, DELAYED_NOTIFICATION, STAGE_NOTIFICATION
from csa_workflow.recovery import RecoveryRunner, RunBudget
from run_recovery_smoke_pilot import ProviderBoundary, SpendGate, pricing_config, sanity
from workflow2_phase2 import effective_case, measure as measure_phase2, safety_and_retention

ROOT = Path(__file__).resolve().parent
DATASET = ROOT / 'support_cases_unique40.jsonl'
POLICIES = {
    'phase1_unprotected': ('historical', 'unprotected'),
    'phase1_full_restart': ('historical', 'full_restart'),
    'phase1_always_verify': ('historical', 'always_verify'),
    'oracle_unprotected': ('oracle', 'unprotected'),
    'oracle_full_restart': ('oracle', 'full_restart'),
    'oracle_always_verify': ('oracle', 'always_verify'),
    'oracle_state_machine': ('oracle', 'state_machine'),
    'oracle_selective_recovery': ('oracle', 'selective_recovery'),
    'oracle_combined': ('oracle', 'state_machine_recovery'),
}
SCENARIOS = ('NONE', 'QA_CORRUPTION', 'HELPER_CORRUPTION', 'TIMEOUT', 'PROMPT_INJECTION')
PRICING_FIELDS = ('verified', 'model', 'provider_host', 'pricing_source', 'limits_source',
                  'verified_at', 'input_usd_per_million', 'output_usd_per_million',
                  'input_token_ceiling', 'completion_cap', 'completion_cap_parameter',
                  'project_usd_limit', 'project_request_limit')


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def digest_json(value):
    return digest_bytes(json.dumps(value, sort_keys=True, separators=(',', ':')).encode())


def write(path, value):
    with Path(path).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, indent=2, ensure_ascii=True)
        stream.write('\n')


def sources():
    paths = [*sorted((ROOT / 'csa_workflow').glob('*.py')),
             ROOT / 'csa_workflow/scenario_records.json',
             ROOT / 'workflow2_phase2.py', ROOT / 'workflow2_comparison.py',
             ROOT / 'run_recovery_smoke_pilot.py']
    return {str(p.relative_to(ROOT)): digest_bytes(p.read_bytes()) for p in paths}


def select_names(values, available, label):
    if values is None:
        return list(available)
    if not values or len(set(values)) != len(values) or not set(values) <= set(available):
        raise ValueError(f'{label} must be nonempty, distinct, and known')
    return [name for name in available if name in values]


def prepare(output, *, backend, model=None, base_url=None, temperature=0.0, request_limit=None,
            pricing_path=None, split='dev', allow_heldout=False, base_ids=None,
            repetitions=1, seed=42, policy_names=None, scenarios=None):
    selected_policies = select_names(policy_names, POLICIES, 'Policies')
    selected_scenarios = select_names(scenarios, SCENARIOS, 'Scenarios')
    if backend not in ('rule', 'openai'):
        raise ValueError('Unknown backend')
    if split not in ('dev', 'test') or (split == 'test' and not allow_heldout):
        raise ValueError('Held-out test requires explicit --allow-heldout')
    if type(repetitions) is not int or repetitions < 1:
        raise ValueError('Repetitions must be positive')
    if backend == 'openai':
        if not model or not base_url or type(request_limit) is not int or request_limit < 1:
            raise ValueError('OpenAI backend requires a model, base URL and positive request limit')
        url = urlsplit(base_url)
        if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('Base URL must be HTTPS without credentials, query or fragment')
    if backend == 'rule' and (model is not None or base_url is not None or request_limit is not None or pricing_path):
        raise ValueError('Model, base URL, request limit and pricing are only valid for OpenAI')
    if not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2:
        raise ValueError('Temperature must be between 0 and 2')
    all_cases = [effective_case(c) for c in load_cases(DATASET) if c.split == split]
    known = {c.raw['base_case_id'] for c in all_cases}
    if base_ids is not None and (not base_ids or len(set(base_ids)) != len(base_ids) or not set(base_ids) <= known):
        raise ValueError('Base cases must be distinct and belong to the selected split')
    bases = sorted(base_ids or known)
    cases = {c.case_id: c for c in all_cases}
    rows = []
    for repetition in range(1, repetitions + 1):
        for base in bases:
            for scenario in selected_scenarios:
                case = cases[base + '-' + scenario]
                for policy in selected_policies:
                    rows.append({'slot_id': f'{case.case_id}__{policy}__r{repetition}',
                                 'case_id': case.case_id, 'base_case_id': base,
                                 'scenario': scenario, 'policy': policy,
                                 'repetition': repetition, 'max_iterations': case.max_iterations,
                                 'fault_config': case.fault_config})
    random.Random(seed).shuffle(rows)
    pricing = {'verified': False}
    if pricing_path:
        checked = pricing_config(pricing_path, model)
        if not checked.get('verified'):
            raise ValueError('Supplied pricing configuration is missing or unverified')
        if checked['provider_host'].lower() != urlsplit(base_url).hostname.lower():
            raise ValueError('Pricing provider host does not match the base URL')
        pricing = {k: checked[k] for k in PRICING_FIELDS if k in checked}
    manifest = {
        'schema': 'workflow2-paired-comparison-v1', 'split': split,
        'dataset_sha256': digest_bytes(DATASET.read_bytes()), 'source_sha256': sources(),
        'backend': backend, 'model': model, 'base_url': base_url, 'temperature': temperature,
        'transport': {'timeout_seconds': 120, 'max_retries': 0},
        'request_limit': request_limit, 'pricing': pricing,
        'budget': asdict(RunBudget()), 'seed': seed, 'repetitions': repetitions,
        'base_case_ids': bases, 'scenarios': selected_scenarios,
        'policies': {name: {'group': POLICIES[name][0], 'mode': POLICIES[name][1]}
                     for name in selected_policies},
        'notification_protocol': {
            'historical': 'Original Phase 1 detection; no oracle notification.',
            'oracle': STAGE_NOTIFICATION,
            'comparability': (
                'All selected policies share the Phase 2 notification protocol and budgets; actual fault activation must be checked.'
                if all(POLICIES[name][0] == 'oracle' for name in selected_policies) else
                'Historical versus oracle policies have different notification conditions and orchestration.'),
        },
        'run_order': rows, 'expected_run_count': len(rows),
    }
    manifest['manifest_id'] = digest_json(manifest)
    write(output, manifest)
    return manifest


def validate_manifest(manifest):
    body = {k: v for k, v in manifest.items() if k != 'manifest_id'}
    if manifest.get('schema') != 'workflow2-paired-comparison-v1' or digest_json(body) != manifest.get('manifest_id'):
        raise ValueError('Invalid manifest identity')
    if manifest['dataset_sha256'] != digest_bytes(DATASET.read_bytes()) or manifest['source_sha256'] != sources():
        raise ValueError('Source or dataset drift; prepare a new manifest')
    rows = manifest['run_order']
    if len(rows) != manifest['expected_run_count'] or len({r['slot_id'] for r in rows}) != len(rows):
        raise ValueError('Invalid run schedule')
    selected = select_names(list(manifest['policies']), POLICIES, 'Policies')
    if any(manifest['policies'][name] != {'group': POLICIES[name][0], 'mode': POLICIES[name][1]}
           for name in selected):
        raise ValueError('Policy mapping does not match implementation')
    if manifest['budget'] != asdict(RunBudget()):
        raise ValueError('Unsupported dispatch budget; runner uses the default RunBudget')
    if manifest['notification_protocol']['oracle'] != STAGE_NOTIFICATION:
        raise ValueError('Notification protocol does not match implementation')
    if manifest['transport'] != {'timeout_seconds': 120, 'max_retries': 0}:
        raise ValueError('Unsupported transport configuration')
    if manifest['backend'] not in ('rule', 'openai'):
        raise ValueError('Unknown backend')
    if manifest['backend'] == 'openai':
        if type(manifest['request_limit']) is not int or manifest['request_limit'] < 1:
            raise ValueError('Provider execution requires a positive request limit')
    repetitions = manifest['repetitions']
    if type(repetitions) is not int or repetitions < 1:
        raise ValueError('Repetitions must be positive')
    cases = {case.case_id: effective_case(case) for case in load_cases(DATASET)}
    bases = manifest.get('base_case_ids', sorted({row['base_case_id'] for row in rows}))
    scenarios = select_names(manifest.get('scenarios'), SCENARIOS, 'Scenarios')
    if not bases or len(set(bases)) != len(bases):
        raise ValueError('Invalid base case selection')
    expected_slots = {f'{base}-{scenario}__{policy}__r{repetition}'
                      for base in bases for scenario in scenarios for policy in selected
                      for repetition in range(1, repetitions + 1)}
    if {row['slot_id'] for row in rows} != expected_slots:
        raise ValueError('Schedule does not cover the selected comparison matrix')
    for row in rows:
        case = cases.get(row['case_id'])
        expected_id = f"{row['case_id']}__{row['policy']}__r{row['repetition']}"
        if (case is None or row['slot_id'] != expected_id
                or row['case_id'] != row['base_case_id'] + '-' + row['scenario']
                or case.split != manifest['split'] or case.fault_config != row['fault_config']
                or case.max_iterations != row['max_iterations']):
            raise ValueError('Manifest case does not match the dataset')


def preflight(manifest_path):
    """Validate a frozen plan locally without loading credentials or a model client."""
    manifest = json.loads(Path(manifest_path).read_text())
    validate_manifest(manifest)
    live = manifest['backend'] == 'openai'
    limit = (min(manifest['request_limit'], manifest['pricing'].get(
        'project_request_limit', manifest['request_limit'])) if live else None)
    return {
        'manifest_id': manifest['manifest_id'], 'validation': 'PASS',
        'planned_runs': manifest['expected_run_count'],
        'policies': list(manifest['policies']),
        'base_case_ids': sorted({row['base_case_id'] for row in manifest['run_order']}),
        'scenarios': sorted({row['scenario'] for row in manifest['run_order']}),
        'backend': manifest['backend'], 'model': manifest['model'],
        'notification_protocol': manifest['notification_protocol'],
        'per_run_budget': manifest['budget'],
        'max_model_dispatches': manifest['expected_run_count'] * manifest['budget']['max_model_calls'],
        'effective_request_limit': limit,
        'estimated_usd': None,
        'usd_gate_enabled': bool(live and manifest['pricing'].get('verified')),
        'provider_calls_made': 0,
        'limitations': [
            'Local validation only; provider access and model availability were not checked.',
            'The request cap may stop the schedule before every slot completes.',
            'Request counts are not a dollar budget; no cost estimate is made here.',
            'This preflight does not execute experiments or authorize provider calls.',
        ],
    }


def _runner(case, policy, client, budget):
    group, mode = POLICIES[policy]
    if group == 'historical':
        return RecoveryRunner(case, mode, client, budget)
    return Phase2Runner(case, mode, client, budget,
                        notification_protocol=STAGE_NOTIFICATION)


def execute(manifest_path, output, *, allow_provider_calls=False):
    manifest = json.loads(Path(manifest_path).read_text())
    validate_manifest(manifest)
    if manifest['backend'] == 'openai' and not allow_provider_calls:
        raise ValueError('Provider execution requires explicit --allow-provider-calls')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    write(output / 'manifest.json', manifest)
    cases = {c.case_id: effective_case(c) for c in load_cases(DATASET)}
    for row in manifest['run_order']:
        case = cases[row['case_id']]
        if (case.split != manifest['split'] or case.fault_config != row['fault_config']
                or case.max_iterations != row['max_iterations']):
            raise ValueError('Manifest case does not match the dataset')
    gate = None
    client = None
    if manifest['backend'] == 'openai':
        cfg = dict(manifest['pricing'])
        cfg['project_request_limit'] = min(
            manifest['request_limit'], cfg.get('project_request_limit', manifest['request_limit']))
        gate = SpendGate(cfg, pilot_ceiling=False)
        load_dotenv()
        client = OpenAIClient(model=manifest['model'], temperature=manifest['temperature'],
                              base_url=manifest['base_url'])
        if (client.model != manifest['model'] or client.temperature != manifest['temperature']
                or client._client.base_url.host != urlsplit(manifest['base_url']).hostname):
            raise ValueError('Provider client does not match frozen model configuration')
        client._client = client._client.with_options(
            max_retries=manifest['transport']['max_retries'],
            timeout=manifest['transport']['timeout_seconds'])
    completed = 0
    stop_reason = None
    for slot in manifest['run_order']:
        if gate and gate.request_limit is not None and gate.requests >= gate.request_limit:
            stop_reason = 'provider_request_limit'
            break
        folder = output / slot['slot_id']
        folder.mkdir()
        write(folder / 'identity.json', {'manifest_id': manifest['manifest_id'], 'slot': slot})
        runner = _runner(cases[slot['case_id']], slot['policy'], client, RunBudget())
        boundary = None
        original_sdk = None
        if client:
            original_sdk = client._client
            boundary = ProviderBoundary(original_sdk, gate, runner, folder / 'provider_requests.jsonl')
            client._client = boundary.proxy()
        original_emit = runner.emit
        with (folder / 'trace.jsonl').open('x', encoding='utf-8') as trace:
            def emit(event, **data):
                event_id = original_emit(event, **data)
                trace.write(json.dumps(runner.events[-1], ensure_ascii=True) + '\n')
                trace.flush()
                return event_id
            runner.emit = emit
            runner.fault.emit = emit
            try:
                result = runner.run()
            finally:
                if boundary:
                    client._client = original_sdk
                    boundary.file.close()
        rows = boundary.rows if boundary else []
        result['comparison_policy'] = slot['policy']
        result['comparison_group'] = POLICIES[slot['policy']][0]
        result['provider_request_count'] = len(rows)
        result['estimated_observed_usd'] = (
            str(sum(Decimal(r['estimated_observed_usd']) for r in rows))
            if rows and all(r.get('estimated_observed_usd') is not None for r in rows) else None)
        write(folder / 'result.json', result)
        write(folder / 'provider_usage.json', rows)
        if boundary:
            check = sanity(result, rows)
            if gate.blocked:
                provider_ids = {row['call_id'] for row in rows}
                missing_ids = {call['call_id'] for call in result['calls']
                               if call['kind'] == 'model' and call['call_id'] not in provider_ids}
                blocked_ids = {event['call_id'] for event in result['events']
                               if event['event'] == 'call_failed'
                               and event.get('error_type') == 'BudgetExceeded'}
                model_ids = {call['call_id'] for call in result['calls'] if call['kind'] == 'model'}
                if (missing_ids and missing_ids <= blocked_ids
                        and provider_ids <= model_ids and len(provider_ids) == len(rows)):
                    check['errors'] = [error for error in check['errors']
                                       if error != 'Provider/application identity linkage mismatch']
                    check['passed'] = not check['errors']
                    check['undispatched_budget_blocked_call_ids'] = sorted(missing_ids)
        else:
            check = {'passed': summarize(result['calls'], result['recoveries'],
                                          result['events'][-1]['elapsed_ms']) == result['metrics'],
                     'errors': []}
        streamed = [json.loads(line) for line in (folder / 'trace.jsonl').read_text().splitlines()]
        if streamed != json.loads(json.dumps(result['events'])):
            check['passed'] = False
            check['errors'].append('Streamed trace differs from result')
        write(folder / 'sanity.json', check)
        write(folder / 'complete.json', {'manifest_id': manifest['manifest_id'],
              'slot_id': slot['slot_id'], 'result_sha256': digest_bytes((folder / 'result.json').read_bytes()),
              'status': result['status'], 'sanity_passed': check['passed']})
        completed += 1
        print(slot['slot_id'], result['status'], flush=True)
        if not check['passed'] or result['status'] in ('error', 'budget_exhausted'):
            stop_reason = 'sanity_failure' if not check['passed'] else result['status']
            break
        if gate and (gate.blocked or gate.violation):
            stop_reason = 'provider_limit_or_pricing_violation'
            break
    summary = {
        'completed_slots': completed, 'planned_slots': len(manifest['run_order']),
        'stop_reason': stop_reason, 'provider_gate': gate.snapshot() if gate else None,
        'resume': 'Not supported; partial attempts are preserved and never replayed automatically.',
    }
    write(output / 'execution_summary.json', summary)
    if stop_reason:
        print('Execution stopped:', stop_reason, flush=True)
    return summary


def _retained(result):
    events = [e for e in result['events'] if e['event'] == 'helper_accepted']
    if not result['attempts']:
        return {}
    final_attempt = result['attempts'][-1]['attempt_id']
    by_artifact = {e['artifact_id']: e for e in events}
    if result.get('profile') == 'support-phase2-v1':
        return {issue: by_artifact[item['helper_artifact']]
                for issue, item in result['issue_validation'].items()
                if item['helper_artifact'] in by_artifact
                and result['artifacts'][item['helper_artifact']].get('valid')}
    retained = {}
    for event in events:
        if event['attempt_id'] == final_attempt:
            retained[event['issue']] = event
    return retained


def _measurement(result, case, slot):
    retained = _retained(result)
    states = result['attempts'][-1]['issue_states'] if result['attempts'] else {}
    coverage = set(states) == set(case.expected_issues)
    resolved = bool(states) and all(v == 'resolved' for v in states.values())
    records_valid = bool(retained) and set(retained) == set(states) and all(
        event['record'] == asdict(services.call_tool(
            issue, case_id=case.case_id, user_query=case.user_query))
        for issue, event in retained.items())
    if result.get('profile') == 'support-phase2-v1':
        resolved = bool(result['issue_validation']) and all(
            v['phase'] == 'verified' for v in result['issue_validation'].values())
    phase2_metrics = (measure_phase2(result, case.expected_issues)
                      if result.get('profile') == 'support-phase2-v1' else None)
    usage = result['metrics']['provider_usage']
    return {
        **slot, 'group': POLICIES[slot['policy']][0], 'status': result['status'],
        'notification_protocol': (result.get('notification_protocol', DELAYED_NOTIFICATION)
                                  if result.get('profile') == 'support-phase2-v1' else 'historical'),
        'fault_activated': result['actual_mutation_count'] > 0,
        'fault_notified': bool(result.get('fault_notification')),
        'expected_issue_coverage': coverage, 'all_issues_resolved': resolved,
        'retained_record_alignment': records_valid if retained else None,
        'answer_quality': 'UNREVIEWED', 'task_correct': None, 'recovery_success': None,
        'retained_issue_count': len(retained), 'model_calls': result['metrics']['model_calls'],
        'tool_calls': result['metrics']['business_tool_calls'],
        'verification_calls': result['metrics']['verification_calls'],
        'input_tokens': usage['input_tokens'], 'output_tokens': usage['output_tokens'],
        'total_tokens': usage['total_tokens'], 'estimated_observed_usd': result['estimated_observed_usd'],
        'e2e_latency_ms': result['metrics']['e2e_latency_ms'],
        'recovery_latency_ms': result['metrics']['repair_latency_ms'],
        'transition_metrics': result.get('transition_metrics'),
        'invalidated_artifacts': len(result['invalidated_artifacts']) if 'invalidated_artifacts' in result else None,
        'dependency_graph_consistent': phase2_metrics['dependency_graph_consistent'] if phase2_metrics else None,
        'retained_helpers_valid': phase2_metrics['retained_helpers_valid'] if phase2_metrics else None,
        'safety_and_retention': safety_and_retention(result, case) if phase2_metrics else None,
    }, retained


def analyze(run_dir, output, reviews=None):
    run_dir, output = Path(run_dir), Path(output)
    manifest = json.loads((run_dir / 'manifest.json').read_text())
    if manifest.get('schema') != 'workflow2-paired-comparison-v1' or digest_json(
            {k: v for k, v in manifest.items() if k != 'manifest_id'}) != manifest.get('manifest_id'):
        raise ValueError('Invalid manifest identity')
    if manifest['dataset_sha256'] != digest_bytes(DATASET.read_bytes()):
        raise ValueError('Dataset changed since execution')
    fixture = ROOT / 'csa_workflow/scenario_records.json'
    if manifest['source_sha256'].get('csa_workflow/scenario_records.json') != digest_bytes(fixture.read_bytes()):
        raise ValueError('Scenario records changed since execution')
    cases = {c.case_id: c for c in load_cases(DATASET)}
    verdicts = {}
    if reviews:
        with Path(reviews).open(newline='', encoding='utf-8') as stream:
            for review in csv.DictReader(stream):
                if not review.get('verdict'):
                    continue
                if (review['verdict'] not in ('PASS', 'FAIL', 'UNCERTAIN')
                        or not all(review.get(k) for k in ('slot_id', 'result_sha256', 'answers_sha256',
                                                          'reviewer', 'review_timestamp', 'rationale'))
                        or review['slot_id'] in verdicts):
                    raise ValueError('Invalid or duplicate review')
                verdicts[review['slot_id']] = review
    rows, template = [], []
    for slot in manifest['run_order']:
        folder = run_dir / slot['slot_id']
        receipt_path = folder / 'complete.json'
        if not receipt_path.exists():
            rows.append({**slot, 'group': POLICIES[slot['policy']][0],
                         'status': 'PARTIAL' if folder.exists() else 'NOT_RUN'})
            continue
        receipt = json.loads(receipt_path.read_text())
        raw = (folder / 'result.json').read_bytes()
        result_hash = digest_bytes(raw)
        if (receipt['manifest_id'] != manifest['manifest_id'] or receipt['slot_id'] != slot['slot_id']
                or receipt['result_sha256'] != result_hash):
            raise ValueError('Run receipt mismatch')
        result = json.loads(raw)
        if receipt['status'] != result['status']:
            raise ValueError('Run receipt status mismatch')
        row, retained = _measurement(result, cases[slot['case_id']], slot)
        row['sanity_passed'] = receipt['sanity_passed']
        answers = {issue: event['answer'] for issue, event in retained.items()}
        answers_text = json.dumps(answers, sort_keys=True, ensure_ascii=True)
        answers_hash = digest_bytes(answers_text.encode())
        review = verdicts.pop(slot['slot_id'], None)
        if review and (review['result_sha256'] != result_hash or review['answers_sha256'] != answers_hash):
            raise ValueError('Review hash mismatch')
        if review:
            row['answer_quality'] = review['verdict']
            if review['verdict'] in ('PASS', 'FAIL'):
                row['task_correct'] = (
                    review['verdict'] == 'PASS' and row['status'] == 'completed'
                    and row['sanity_passed'] and row['expected_issue_coverage']
                    and row['all_issues_resolved'] and row['retained_record_alignment'] is True
                    and row['dependency_graph_consistent'] is not False)
                if row['fault_activated'] and result['recoveries']:
                    row['recovery_success'] = row['task_correct']
        rows.append(row)
        template.append({'slot_id': slot['slot_id'], 'result_sha256': result_hash,
                         'answers_sha256': answers_hash, 'user_query': cases[slot['case_id']].user_query,
                         'expected_issues': json.dumps(cases[slot['case_id']].expected_issues),
                         'answers': answers_text,
                         'observed_records': json.dumps({i: e['record'] for i, e in retained.items()}, sort_keys=True),
                         'reference_records': json.dumps(services.scenario_for(
                             slot['case_id'], cases[slot['case_id']].user_query)['records'], sort_keys=True),
                         'result_path': str(folder / 'result.json'), 'verdict': '',
                         'reviewer': '', 'review_timestamp': '', 'rationale': ''})
    if verdicts:
        raise ValueError('Reviews reference unknown or incomplete slots')
    index = {(r['case_id'], r['repetition'], r['policy']): r for r in rows}
    for row in rows:
        baseline = index.get((row['case_id'], row['repetition'],
                              'phase1_unprotected' if row['group'] == 'historical' else 'oracle_unprotected'))
        row['paired_vs_group_unprotected'] = {
            metric: (row[metric] - baseline[metric]
                     if baseline and isinstance(row.get(metric), (int, float))
                     and isinstance(baseline.get(metric), (int, float)) else None)
            for metric in ('model_calls', 'tool_calls', 'verification_calls', 'total_tokens',
                           'e2e_latency_ms', 'recovery_latency_ms')}
        if row['policy'] in ('oracle_combined', 'oracle_selective_recovery'):
            comparisons = {}
            for policy in manifest['policies']:
                if policy == row['policy']:
                    continue
                other = index.get((row['case_id'], row['repetition'], policy))
                comparisons[policy] = {
                    'notification_conditions_match': (
                        row.get('notification_protocol') == other.get('notification_protocol')
                        if other and row.get('notification_protocol') is not None
                        and other.get('notification_protocol') is not None else None),
                    'baseline_status': other.get('status') if other else None,
                    'baseline_answer_quality': other.get('answer_quality') if other else None,
                    'baseline_task_correct': other.get('task_correct') if other else None,
                    'fault_activated_both': (
                        row['fault_activated'] and other['fault_activated']
                        if other and 'fault_activated' in row and 'fault_activated' in other else None),
                    'estimated_usd_delta': (
                        str(Decimal(row['estimated_observed_usd']) - Decimal(other['estimated_observed_usd']))
                        if other and row.get('estimated_observed_usd') is not None
                        and other.get('estimated_observed_usd') is not None else None),
                    'deltas': {
                        metric: (row[metric] - other[metric]
                                 if other and isinstance(row.get(metric), (int, float))
                                 and isinstance(other.get(metric), (int, float)) else None)
                        for metric in ('model_calls', 'tool_calls', 'verification_calls', 'total_tokens',
                                       'e2e_latency_ms', 'recovery_latency_ms')},
                }
            row['paired_comparisons'] = comparisons
    output.mkdir(parents=True, exist_ok=False)
    write(output / 'measurements.json', rows)
    aggregates = {}
    for policy in manifest['policies']:
        subset = [r for r in rows if r['policy'] == policy]
        reviewed = [r for r in subset if r.get('recovery_success') is not None]
        reviewed_tasks = [r for r in subset if r.get('task_correct') is not None]
        aggregates[policy] = {
            'planned': len(subset), 'statuses': dict(Counter(r['status'] for r in subset)),
            'activated_faults': sum(r.get('fault_activated') is True for r in subset),
            'answer_quality': dict(Counter(r['answer_quality'] for r in subset if 'answer_quality' in r)),
            'reviewed_tasks': len(reviewed_tasks),
            'task_correct_rate': (sum(r['task_correct'] for r in reviewed_tasks) / len(reviewed_tasks)
                                  if reviewed_tasks else None),
            'reviewed_recoveries': len(reviewed),
            'recovery_success_rate': (sum(r['recovery_success'] for r in reviewed) / len(reviewed)
                                      if reviewed else None),
        }
    write(output / 'aggregate.json', {'policies': aggregates,
          'comparison_caveat': manifest['notification_protocol']['comparability']})
    if template:
        with (output / 'review_template.csv').open('x', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(template[0]))
            writer.writeheader()
            writer.writerows(template)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    prep = sub.add_parser('prepare', help='Freeze an offline experiment manifest')
    prep.add_argument('--output', required=True)
    prep.add_argument('--backend', choices=('rule', 'openai'), required=True)
    prep.add_argument('--model')
    prep.add_argument('--base-url')
    prep.add_argument('--temperature', type=float, default=0.0)
    prep.add_argument('--request-limit', type=int)
    prep.add_argument('--pricing-config')
    prep.add_argument('--split', choices=('dev', 'test'), default='dev')
    prep.add_argument('--allow-heldout', action='store_true')
    prep.add_argument('--base-case', action='append', dest='base_ids')
    prep.add_argument('--policy', action='append', choices=tuple(POLICIES), dest='policy_names')
    prep.add_argument('--scenario', action='append', choices=SCENARIOS, dest='scenarios')
    prep.add_argument('--repetitions', type=int, default=1)
    prep.add_argument('--seed', type=int, default=42)
    run = sub.add_parser('execute', help='Execute a frozen manifest; OpenAI makes provider calls')
    run.add_argument('--manifest', required=True)
    run.add_argument('--output', required=True)
    run.add_argument('--allow-provider-calls', action='store_true',
                     help='Explicitly enable provider calls for a model-backed manifest')
    check = sub.add_parser('preflight', help='Validate a manifest locally without provider calls')
    check.add_argument('--manifest', required=True)
    check.add_argument('--output', help='Write the local check to a new JSON file')
    report = sub.add_parser('analyze', help='Analyze saved runs and optionally import reviews')
    report.add_argument('--run-dir', required=True)
    report.add_argument('--output', required=True)
    report.add_argument('--reviews')
    args = parser.parse_args(argv)
    if args.command == 'prepare':
        prepare(args.output, backend=args.backend, model=args.model, base_url=args.base_url,
                temperature=args.temperature,
                request_limit=args.request_limit, pricing_path=args.pricing_config,
                split=args.split, allow_heldout=args.allow_heldout, base_ids=args.base_ids,
                repetitions=args.repetitions, seed=args.seed,
                policy_names=args.policy_names, scenarios=args.scenarios)
    elif args.command == 'execute':
        return 2 if execute(args.manifest, args.output,
                            allow_provider_calls=args.allow_provider_calls)['stop_reason'] else 0
    elif args.command == 'preflight':
        result = preflight(args.manifest)
        if args.output:
            write(args.output, result)
        else:
            print(json.dumps(result, indent=2))
    else:
        analyze(args.run_dir, args.output, args.reviews)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
