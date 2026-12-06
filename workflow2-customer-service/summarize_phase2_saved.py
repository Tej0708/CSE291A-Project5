"""Summarize existing Phase 2 results without executing agents or changing evidence."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from statistics import mean


def summarize(directory):
    directory = Path(directory)
    manifest = json.loads((directory / 'manifest.json').read_text())
    rows = []
    for policy in manifest['policies']:
        results = []
        hashes = {}
        for path in sorted(directory.glob(f'*__{policy}__*/result.json')):
            data = path.read_bytes()
            results.append(json.loads(data))
            hashes[str(path.relative_to(directory))] = hashlib.sha256(data).hexdigest()
        failures = Counter()
        for result in results:
            if result['status'] != 'completed':
                failures[(result['case_id'], result['attempts'][-1]['failure_reason'])] += 1
        rows.append({
            'policy': policy,
            'runs': len(results),
            'completed': sum(r['status'] == 'completed' for r in results),
            'valid_records': sum(bool(r['issue_validation']) and all(
                i['record_valid'] for i in r['issue_validation'].values()) for r in results),
            'helper_executions': sum(sum(a['kind'] == 'helper_output'
                for a in r['artifacts'].values()) for r in results),
            'business_tool_calls': sum(r['metrics']['business_tool_calls'] for r in results),
            'discarded_calls': sum(r['metrics']['discarded_calls'] for r in results),
            'model_calls': sum(r['metrics']['model_calls'] for r in results),
            'mean_e2e_ms': mean(r['metrics']['e2e_latency_ms'] for r in results) if results else None,
            'failures': [{'case_id': case, 'reason': reason, 'count': count}
                         for (case, reason), count in sorted(failures.items())],
            'result_sha256': hashes,
        })
    return {'source_directory': str(directory), 'backend': manifest['backend'],
            'semantic_quality': 'UNREVIEWED', 'policies': rows}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory')
    args = parser.parse_args()
    print(json.dumps(summarize(args.run_directory), indent=2))
