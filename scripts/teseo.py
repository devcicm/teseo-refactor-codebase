#!/usr/bin/env python3
"""Teseo v2.5: unified CLI facade, risk-proportional profiles and 2-axis doctor.

Single entry point over all Teseo scripts so agents and developers do not have
to memorize 29 individual script filenames or divergent flags:
  - `teseo.py profile --profile lightweight|standard|strict`
  - `teseo.py doctor --repo <dir> [--slo-spec <json>]` (separates technicalParity vs custodyLevel)
  - `teseo.py <subcommand> [args...]` (dispatches directly to the underlying script)
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import environment_probe as ep  # noqa: E402
import git_guard as gg  # noqa: E402
import impact_graph as ig  # noqa: E402
import migration_audit as ma  # noqa: E402
import security_slo_audit as ssa  # noqa: E402
import teseo_vocab as vocab  # noqa: E402

SUBCOMMAND_SCRIPTS: dict[str, str] = {
    'discover': 'discover.py',
    'env': 'environment_probe.py',
    'guard': 'git_guard.py',
    'runner': 'teseo_runner.py',
    'gate': 'gate_runner.py',
    'state': 'teseo_state.py',
    'trace': 'process_trace.py',
    'impact': 'impact_graph.py',
    'correlate': 'correlation_graph.py',
    'tests': 'test_map.py',
    'order': 'integration_order.py',
    'contracts': 'contract_check.py',
    'extract': 'contract_extract.py',
    'workflows': 'workflow_check.py',
    'invariants': 'verify_invariants.py',
    'browser': 'browser_capture.py',
    'snapshot': 'state_snapshot.py',
    'saga': 'saga_runner.py',
    'migrate': 'migration_audit.py',
    'security': 'security_slo_audit.py',
    'branches': 'branch_lifecycle.py',
    'worktrees': 'worktree_guard.py',
    'sandbox': 'sandbox_check.py',
    'sdlc': 'sdlc_audit.py',
    'evidence': 'evidence_graph.py',
    'telemetry': 'telemetry.py',
    'version': 'version_audit.py',
}

RIGOR_PROFILES: dict[str, dict[str, Any]] = {
    'lightweight': {
        'profile': 'lightweight',
        'useWhen': 'Small localized PURE_REFACTOR (1-3 files, no DB schema or public contract changes)',
        'requiredGates': ['guard', 'impact (cycles SCC)', 'tests (targeted)', 'branches check-ports'],
        'optionalGates': ['state', 'contracts', 'browser', 'sdlc'],
    },
    'standard': {
        'profile': 'standard',
        'useWhen': 'Multi-file/module refactor or cross-layer change with contracts/migrations',
        'requiredGates': [
            'guard', 'env --check-safe-env', 'state (init-run/brief/checkpoint)',
            'impact (cycles SCC)', 'correlate', 'tests (targeted)',
            'extract + contracts', 'migrate', 'security', 'branches',
        ],
        'optionalGates': ['browser', 'saga', 'sdlc'],
    },
    'strict': {
        'profile': 'strict',
        'useWhen': 'Critical/parallel multi-worktree refactor or release promotion to main',
        'requiredGates': [
            'guard + worktrees + sandbox', 'env --check-safe-env',
            'state (full trace + inventory + memory + brief)', 'impact + correlate + order',
            'tests (full suite on close)', 'extract + contracts + workflows + invariants --strict-critical',
            'browser', 'snapshot + saga', 'migrate', 'security (with --slo-spec)',
            'sdlc', 'trace --state-dir --evaluator-dir (external read-only evaluator)',
            'Key 10 adversarial synergy refutation', 'branches (audit-workspace + check-ports + plan-promote)',
        ],
        'optionalGates': [],
    },
}


def get_profile(name: str) -> dict[str, Any]:
    if name not in RIGOR_PROFILES:
        return {'status': 'BLOCKED', 'reason': f'UNKNOWN_PROFILE:{name}', 'validProfiles': sorted(RIGOR_PROFILES)}
    return {'status': 'VERIFIED', **RIGOR_PROFILES[name]}


def run_doctor(repo_root: Path, *, slo_spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """Passive unified health sweep separating technicalParity from custodyLevel."""
    root = Path(repo_root)
    if not root.is_dir():
        return {'status': 'BLOCKED', 'reason': 'INVALID_REPO_ROOT'}

    env_res = ep.probe(root)
    sec_res = ssa.audit_project(root, slo_spec=slo_spec)
    mig_res = ma.audit_migrations(root)

    try:
        g = ig.Graph(ig.load_tree(root))
        ig_sum = ig.summary(g)
        cycles = ig_sum.get('cycles', [])
    except Exception as exc:
        ig_sum = {'status': 'UNVERIFIED', 'reason': str(exc)}
        cycles = []

    # Custody axis (single canonical resolver shared with sdlc_audit.py)
    custody_level, custody_detail = vocab.resolve_custody_level(root, gg)

    tech_problems: list[str] = []
    tech_warnings: list[str] = []

    safety = env_res.get('env_and_database', {}).get('safety_status')
    if safety in ('PRODUCTION_OR_REMOTE_DETECTED', 'UNSAFE'):
        tech_problems.append(f'UNSAFE_ENVIRONMENT:{safety}')
    if sec_res['status'] == 'BLOCKED':
        tech_problems.extend(sec_res['problems'])
    elif sec_res['warnings']:
        tech_warnings.extend(sec_res['warnings'])
    if mig_res['status'] == 'BLOCKED':
        tech_problems.extend(mig_res['problems'])
    elif mig_res['status'] == 'PARTIAL':
        tech_warnings.extend(mig_res['warnings'])
    if cycles:
        tech_warnings.append(f'IMPORT_CYCLES_DETECTED:{len(cycles)}')

    technical_parity = 'BLOCKED' if tech_problems else ('PARTIAL' if tech_warnings else 'VERIFIED')
    return {
        'status': technical_parity,
        'technicalParity': technical_parity,
        'custodyLevel': custody_level,
        'custodyDetail': custody_detail,
        'summary': {
            'encodingUtf8Safe': env_res.get('encoding_and_os', {}).get('utf8_safe_by_default'),
            'environmentSafety': safety,
            'modulesScanned': ig_sum.get('modules', 0),
            'importCyclesCount': len(cycles),
            'importCycles': cycles[:10],
            'migrationsStatus': mig_res['status'],
            'securityStatus': sec_res['status'],
        },
        'problems': sorted(set(tech_problems)),
        'warnings': sorted(set(tech_warnings)),
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ('-h', '--help'):
        print(json.dumps({
            'usage': 'teseo.py <command> [args...]',
            'builtinCommands': ['profile', 'doctor', 'list', 'schemas'],
            'delegatedCommands': sorted(SUBCOMMAND_SCRIPTS.keys()),
        }, ensure_ascii=False, indent=2))
        return 0

    cmd, rest = args[0], args[1:]
    if cmd == 'list':
        print(json.dumps({'status': 'VERIFIED', 'commands': SUBCOMMAND_SCRIPTS}, ensure_ascii=False, indent=2))
        return 0
    if cmd == 'schemas':
        print(json.dumps({
            'status': 'VERIFIED',
            'schemas': vocab.SCHEMA_REGISTRY,
            'verdicts': sorted(vocab.VERDICTS),
            'custodyLevels': sorted(vocab.CUSTODY_LEVELS),
            'confinementLevels': sorted(vocab.CONFINEMENT_LEVELS),
            'exitCodes': {'ok': vocab.EXIT_OK, 'degraded': vocab.EXIT_DEGRADED, 'blocked': vocab.EXIT_BLOCKED},
        }, ensure_ascii=False, indent=2))
        return 0
    if cmd == 'profile':
        ap = argparse.ArgumentParser(prog='teseo.py profile')
        ap.add_argument('--profile', required=True, choices=sorted(RIGOR_PROFILES))
        a = ap.parse_args(rest)
        res = get_profile(a.profile)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res['status'] == 'VERIFIED' else 2
    if cmd == 'doctor':
        ap = argparse.ArgumentParser(prog='teseo.py doctor')
        ap.add_argument('--repo', required=True, type=Path)
        ap.add_argument('--slo-spec', type=Path)
        a = ap.parse_args(rest)
        slo_doc = None
        if a.slo_spec is not None:
            try:
                slo_doc = json.loads(a.slo_spec.read_text(encoding='utf-8-sig'))
            except (OSError, ValueError) as exc:
                print(json.dumps({'status': 'BLOCKED', 'reason': f'SLO_SPEC_LOAD_ERROR:{exc}'}, ensure_ascii=False))
                return 2
        res = run_doctor(a.repo, slo_spec=slo_doc)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res['technicalParity'] in ('VERIFIED', 'PARTIAL') else 2

    if cmd not in SUBCOMMAND_SCRIPTS:
        print(json.dumps({'status': 'BLOCKED', 'reason': f'UNKNOWN_COMMAND:{cmd}'}, ensure_ascii=False), file=sys.stderr)
        return 2

    target_script = SCRIPTS_DIR / SUBCOMMAND_SCRIPTS[cmd]
    proc = subprocess.run([sys.executable, str(target_script)] + rest, check=False)
    return proc.returncode


if __name__ == '__main__':
    sys.exit(main())
