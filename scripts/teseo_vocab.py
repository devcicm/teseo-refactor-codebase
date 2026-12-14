#!/usr/bin/env python3
"""Teseo v2.5: canonical semantic vocabulary and contract schema registry.

Single source of truth for shared statuses, exit codes, confinement/custody axes,
strict JSON types, loopback hosts, and teseo-*-v* contract versions. Prevents
silent semantic drift across Teseo scripts.
"""
from __future__ import annotations
from typing import Any

# 1. Canonical verdicts (evaluation outcomes) vs action statuses
VERDICTS = frozenset({'VERIFIED', 'PARTIAL', 'UNVERIFIED', 'BLOCKED'})
PASS_STATUSES = frozenset({'VERIFIED', 'PASS', 'OK'})
KNOWN_VALIDATOR_STATUSES = frozenset({
    'VERIFIED', 'PASS', 'OK', 'BLOCKED', 'FAIL', 'PARTIAL', 'UNVERIFIED',
})
ACTION_OK_STATUSES = frozenset({
    'VERIFIED', 'PASS', 'OK', 'INITIALIZED', 'REGISTERED', 'CHECKPOINTED',
    'RECORDED', 'SYNCED', 'PROMOTED', 'NEXT_CYCLE_READY', 'DERIVED',
    'APPLIED', 'CANDIDATES', 'PARTIAL_WINDOWS_CUSTODY',
})

# 2. Canonical CLI exit code contract
EXIT_OK = 0          # VERIFIED or successful state action
EXIT_DEGRADED = 1    # PARTIAL or UNVERIFIED (needs human/further verification)
EXIT_BLOCKED = 2     # BLOCKED or contract/runtime error

# 3. Canonical confinement (mechanism) vs custodyLevel (assurance axis)
CONFINEMENT_LEVELS = frozenset({
    'POSIX_LOCK_DIRFD',
    'POSIX_DIRFD',
    'PATH_CHECKS',
    'WINDOWS_CUSTODIA_GIT_AUTORIZADA',
})
CUSTODY_LEVELS = frozenset({
    'POSIX_FULL',
    'WINDOWS_PARTIAL',
    'UNVERIFIED_CUSTODY',
})

# 4. Canonical verification scope qualifiers (prevents overloading VERIFIED)
VERIFICATION_SCOPES = frozenset({
    'STRUCTURE_ONLY',
    'STATIC_ALIGNMENT',
    'OBSERVED_PARITY',
    'SOURCE_TO_CONTRACT_RECONCILIATION',
    'INSTALLED_PACKAGE',
    'SOURCE_REPO',
})

# 5. Strict JSON typing (boolean != integer, float != integer) & loopback hosts
JSON_TYPES = frozenset({'string', 'integer', 'number', 'boolean', 'array', 'object', 'null'})
CORRELATION_FIELD_TYPES = frozenset(JSON_TYPES | {'any'})
LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
TEST_DOMAINS = frozenset({'frontend', 'backend', 'service', 'e2e', 'integration', 'unit'})

# 6. Canonical contract schema registry
SCHEMA_REGISTRY: dict[str, str] = {
    'run_state': 'teseo-run-state-v1',
    'checkpoint': 'teseo-checkpoint-v1',
    'service_contract': 'teseo-service-contract-v1',
    'workflow_registry': 'teseo-workflow-registry-v1',
    'test_graph': 'teseo-test-graph-v1',
    'correlation_graph': 'teseo-correlation-graph-v1',
    'branch_lifecycle': 'teseo-branch-lifecycle-v1',
    'worktree_claims': 'teseo-worktree-claims-v1',
    'sqlite_snapshot': 'teseo-sqlite-snapshot-v1',
    'evidence_graph': 'teseo-evidence-v2.5',
    'invariants': 'teseo-invariants-v2.5',
    'saga_plan': 'teseo-saga-plan-v1',
    'slo_spec': 'teseo-slo-spec-v1',
}


def validate_optional_schema_version(doc: dict[str, Any], schema_key: str) -> str | None:
    """Return error string if `doc` declares a `version` that mismatches SCHEMA_REGISTRY[schema_key]."""
    expected = SCHEMA_REGISTRY[schema_key]
    declared = doc.get('version')
    if declared is not None and declared != expected:
        return f'UNSUPPORTED_SCHEMA_VERSION:{schema_key}:expected={expected},actual={declared}'
    return None


def resolve_custody_level(repo_root, git_guard_mod) -> tuple[str, str]:
    """Single canonical custodyLevel resolver shared by teseo.py and sdlc_audit.py."""
    import os
    from pathlib import Path
    if os.name == 'posix' and getattr(git_guard_mod, 'TRUSTED_GIT', None):
        return 'POSIX_FULL', 'POSIX + /usr/bin/git available'
    if repo_root is not None and Path(repo_root).is_dir():
        try:
            wc = git_guard_mod.windows_custody_inspect(Path(repo_root), require_clean=False)
            return 'WINDOWS_PARTIAL', f"confinement={wc['confinement']} clean={wc['clean']}"
        except Exception as exc:
            return 'UNVERIFIED_CUSTODY', str(exc)
    return 'UNVERIFIED_CUSTODY', 'no verifiable git repo root'
