# Workflow 2 — final submission

Run commands from `workflow2-customer-service/` using Python 3.11 or newer.
The offline workflow and report builders use the Python standard library.

```sh
cd workflow2-customer-service
python3.11 -m venv .venv
.venv/bin/python -m unittest discover -v
.venv/bin/python workflow2_comparison.py prepare --backend rule --base-case BASE-0011 --output /tmp/workflow2-manifest.json
.venv/bin/python workflow2_comparison.py execute --manifest /tmp/workflow2-manifest.json --output /tmp/workflow2-run
.venv/bin/python workflow2_comparison.py analyze --run-dir /tmp/workflow2-run --output /tmp/workflow2-analysis
```

Use fresh output paths. No provider credentials are needed for these commands.

## Submission evidence

- [Phase 2 submission](phase2_submission/SUBMISSION.md): the reviewed 18-run study, fixed Codex assessments, metrics, failures and limitations.
- `results/comparison18_live_20261205_162120/`: immutable raw evidence for that report; `comparison18_v1/` contains its frozen plan.
- `results/comparison24_combined_20261208/` and its manifest/analysis: subsequent 24-run extension. Judge outputs are separate evidence, not replacements for the 18-run report. Claude v2 stopped with a provider error and does not establish correctness; retain the failed attempt for provenance. DeepSeek results and safety metrics remain separately labeled.
- `results/phase2_dev_20261203_final/`: historical delayed-notification experiment cited by the shared-state restoration demonstration; it uses a different protocol from the matched live study.
- `results/workflow2_phase1_20261103_210112/`: retained Phase 1 evidence.

The 18-run builder currently rejects upstream main with `Source or dataset drift`; the frozen source and current implementation differ. Saved reports remain available. Do not rewrite manifest hashes to bypass this check. The command below requires the matching historical source:

```sh
.venv/bin/python phase2_submission/build_delivery.py /tmp/workflow2-report
```

The builder verifies original receipts and hash-bound judgments; it does not judge new answers.
`phase2_submission/extend_submission.py` regenerates supplemental metrics in the submission directory.

## Implementation

Keep `csa_workflow/`, `support_cases_unique40.jsonl`, the comparison/Phase 2 runners,
and their imported support modules together. In particular, `run_recovery_smoke_pilot.py`
provides budget/provider utilities imported by the comparison runner.
Tests and legacy runners remain available to preserve regression coverage.

[Earlier usage and methodology](USAGE_HISTORY.md) records historical commands and milestones;
its old status statements are not current submission status. [Cleanup inventory](CLEANUP.md)
records removed development outputs and their recovery source.
