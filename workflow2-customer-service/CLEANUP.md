# Cleanup inventory

Pre-cleanup source: https://github.com/Tej0708/CSE291A-Project5/tree/bdb3ec0/workflow2-customer-service

Removed only superseded development outputs; source code, test fixtures, final evidence, all judge attempts, Phase 1 results and the cited restoration experiment remain. Recover historical outputs from the source commit above. No experiment was rerun or selectively filtered.

- `results/clean_audit_20261101_164016_69ac1c9e`
- `results/clean_audit_20261101_164043_d11370f8`
- `results/clean_audit_20261101_165642_abae0f0a`
- `results/clean_audit_20261101_170311_fc19908a`
- `results/clean_audit_20261101_171850_f1fcd91f`
- `results/clean_audit_20261101_172421_55e677e2`
- `results/clean_baseline_20261101_162420.log`
- `results/helper_scope_v3_full`
- `results/helper_scope_v3_targeted`
- `results/phase2_dev_20261203`
- `results/phase2_dev_20261203_v2`
- `results/phase2_dev_20261203_v2_analysis`
- `results/phase2_dev_20261203_verified`
- `results/phase2_dev_20261203_verified_analysis`
- `results/workflow2_comparison_pilot_20261203`
- `results/workflow2_comparison_pilot_20261203_analysis`
- `results/workflow2_comparison_pilot_20261203_continuation`
- `results/workflow2_comparison_pilot_20261203_continuation_analysis`
- `results/workflow2_comparison_pilot_20261203_continuation_manifest.json`
- `results/workflow2_comparison_pilot_20261203_manifest.json`
- `results/workflow2_recovery_smoke_local_20261103_193319`
- `results/workflow2_recovery_smoke_local_20261103_193647`
- `results/workflow2_recovery_smoke_local_20261103_194013`
- `results/workflow2_smoke12_20261103_preflight`

## Validation

Python 3.12: 90 offline tests ran; 89 passed, one historical continuation test rejected pre-existing source drift in recovery.py, run_recovery_smoke_pilot.py and workflow2_phase1.py (all unchanged by this cleanup). The rule-based prepare/execute/analyze pipeline completed; experimental failed policy slots remain represented. The historical 18-run report builder likewise rejects source drift; original manifest hashes are preserved. `git diff --check` passed. No provider calls were made.
