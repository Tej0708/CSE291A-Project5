"""Offline recovery matrix. Scripted outcomes validate policy behavior, not LLM robustness."""
import argparse
from dataclasses import asdict, replace
from pathlib import Path

from core.budget import RunBudget
from core.execution_modes import (MODES, LEGACY_NOTIFICATION, STAGE_NOTIFICATION,
                                  NOTIFICATION_PROTOCOLS)
from .metrics import summarize_trace
from .recovery_metrics import summarize_recovery, ORACLE_RECOVERY_LATENCY_SCOPE
from .propagation import discarded_calls, propagation
from .records import write_json
from .scripted_model import ScriptedModelClient
from workflows.fulfillment.faults import default_faults
from workflows.fulfillment.workflow import FulfillmentWorkflow


def trial(workflow, task_id, *, mode, fault=None, budget=None,
          notification_protocol=LEGACY_NOTIFICATION):
    result = workflow.run(task_id, mode=mode, fault=fault, budget=budget or RunBudget(),
                          notification_protocol=notification_protocol)
    attempts = result.attempts or (result,)
    measured = [asdict(summarize_trace(item.log_path)) for item in attempts]
    metrics = {key: None if any(item[key] is None for item in measured)
               else sum(item[key] for item in measured) for key in measured[0]}
    return {
        'case_id': task_id, 'fault_id': fault.fault_id if fault else None, 'method': mode,
        'notification_protocol': notification_protocol,
        'checker_passed': result.check.passed, 'task_passed': result.task_check.passed,
        'run_status': result.run_status, 'error_type': result.error_type,
        **summarize_recovery(result, mode),
        'trace_count': len(attempts),
        'metrics': metrics, 'wasted_work': discarded_calls(attempts, mode),
        'attempts': [{'run_id': item.run_id, 'log_path': item.log_path,
                      'recovery_detected': item.recovery_detected,
                      'propagation': propagation(item, workflow.dataset)} for item in attempts],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', required=True)
    parser.add_argument('--mode', action='append', choices=MODES, help='Repeat to select modes; default: all six')
    parser.add_argument('--notification-protocol', choices=NOTIFICATION_PROTOCOLS,
                        default=STAGE_NOTIFICATION)
    args = parser.parse_args()
    if len(set(args.mode or [])) != len(args.mode or []):
        parser.error('Do not repeat --mode')
    modes = [mode for mode in MODES if mode in (args.mode or MODES)]
    destination = Path(args.output_dir)
    destination.mkdir(parents=True, exist_ok=False)
    workflow = FulfillmentWorkflow(model_client=ScriptedModelClient(), log_dir=destination / 'traces')
    faults = [replace(fault, timeout_ms=0) for fault in default_faults()]
    rows = []
    for task_id in sorted({fault.case_id for fault in faults}):
        for mode in modes:
            rows.append(trial(workflow, task_id, mode=mode,
                              notification_protocol=args.notification_protocol))
    for fault in faults:
        for mode in modes:
            rows.append(trial(workflow, fault.case_id, mode=mode, fault=fault,
                              notification_protocol=args.notification_protocol))
    write_json(destination / 'results.json', {
        'model': 'scripted_offline', 'transient_faults': True, 'modes': modes, 'trials': rows,
        'oracle_recovery_latency_scope': ORACLE_RECOVERY_LATENCY_SCOPE,
        'notification_protocol': args.notification_protocol,
    })


if __name__ == '__main__':
    main()
