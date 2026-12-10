"""Public fulfillment policies, in stable experiment/display order."""
BASELINE_MODES = ('unprotected', 'full_restart', 'always_verify')
SELECTIVE_MODES = frozenset({'selective_recovery', 'state_machine_selective_recovery'})
ENFORCEMENT_MODES = frozenset({'state_machine', 'state_machine_selective_recovery'})
PHASE2_MODES = SELECTIVE_MODES | ENFORCEMENT_MODES
MODES = BASELINE_MODES + ('state_machine', 'selective_recovery', 'state_machine_selective_recovery')

LEGACY_NOTIFICATION = 'legacy_policy_boundaries'
STAGE_NOTIFICATION = 'stage_boundary_v1'
NOTIFICATION_PROTOCOLS = (STAGE_NOTIFICATION, LEGACY_NOTIFICATION)
