#!/usr/bin/env python3
"""Teseo v2.5: passive secrets, lockfile/SBOM, CI/CD hygiene and SLO budget auditor.

Zero network access, zero execution of repository binaries, and zero secret
values ever printed (only file:line + pattern class).
  - Secret scan: detects hardcoded cloud/API keys, private keys, and literal tokens.
  - Lockfile & SBOM inventory: checks that dependency manifests have pinned lockfiles
    or CycloneDX/SPDX SBOM documents for reproducible cross-project handoff.
  - CI/CD & Feature Flags: flags risky GitHub Actions patterns (write-all permissions,
    unpinned @main/@master actions, pull_request_target) and inventories feature flag usage.
  - SLO/SLI budget verification (--slo-spec): checks observed operational metrics
    against declared budgets (maxLatencyMs, maxErrorRate, maxMemoryMb, minAvailability).
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from path_policy import is_link_or_junction  # noqa: E402
from teseo_vocab import validate_optional_schema_version  # noqa: E402

SKIP_DIRS = frozenset({'.git', 'node_modules', '.venv', 'venv', '__pycache__', 'dist', 'build', '.tox', '.mypy_cache'})
MAX_SCAN_FILES = 1500
MAX_FILE_BYTES = 256 * 1024
TEXT_EXTS = frozenset({
    '.py', '.js', '.ts', '.tsx', '.jsx', '.json', '.yml', '.yaml', '.toml', '.ini',
    '.cfg', '.env', '.sh', '.ps1', '.sql', '.go', '.rs', '.java', '.cs', '.rb', '.php',
})

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ('AWS_ACCESS_KEY', re.compile(r'\bAKIA[0-9A-Z]{16}\b')),
    ('GITHUB_TOKEN', re.compile(r'\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b')),
    ('STRIPE_LIVE_KEY', re.compile(r'\bsk_live_[A-Za-z0-9]{16,}\b')),
    ('PRIVATE_KEY_BLOCK', re.compile(r'-----BEGIN\s+(?:RSA|EC|OPENSSH|DSA|PGP)?\s*PRIVATE KEY-----')),
    ('LITERAL_SECRET_ASSIGN', re.compile(
        r'''(?i)\b(?:api_key|secret_key|private_key|auth_token|access_token|db_password)\s*[:=]\s*['"](?!<|\$\{|env\.|process\.env|os\.environ|changeme|example|placeholder|test|dummy|xxx)[A-Za-z0-9_\-/.+=]{16,}['"]'''
    )),
]

FEATURE_FLAG_RE = re.compile(r'\b(?:feature_flag|featureFlag|FEATURE_[A-Z0-9_]+|FF_[A-Z0-9_]+|isFeatureEnabled|killSwitch)\b')
UNPINNED_ACTION_RE = re.compile(r'uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@(main|master|HEAD)\b')
WRITE_ALL_PERM_RE = re.compile(r'permissions:\s*write-all\b')
PR_TARGET_RE = re.compile(r'\bpull_request_target\b')

MANIFEST_TO_LOCKFILES: dict[str, tuple[str, ...]] = {
    'package.json': ('package-lock.json', 'pnpm-lock.yaml', 'yarn.lock', 'bun.lockb', 'bun.lock'),
    'pyproject.toml': ('poetry.lock', 'uv.lock', 'pdm.lock', 'Pipfile.lock', 'requirements.lock', 'requirements.txt'),
    'Cargo.toml': ('Cargo.lock',),
    'go.mod': ('go.sum',),
}


def _scan_secrets_and_hygiene(root_p: Path) -> dict[str, Any]:
    problems: list[str] = []
    warnings: list[str] = []
    secret_hits: list[dict[str, Any]] = []
    ci_findings: list[str] = []
    feature_flags: set[str] = set()
    manifests_found: list[str] = []
    lockfiles_found: list[str] = []
    sbom_files: list[str] = []
    files_scanned = 0

    for p in sorted(root_p.rglob('*')):
        if files_scanned >= MAX_SCAN_FILES:
            warnings.append('SECURITY_SCAN_TRUNCATED')
            break
        if is_link_or_junction(p) or not p.is_file():
            continue
        rel = p.relative_to(root_p).as_posix()
        parts = rel.split('/')
        if any(seg in SKIP_DIRS for seg in parts):
            continue

        name = p.name
        low_name = name.lower()
        if name in MANIFEST_TO_LOCKFILES:
            manifests_found.append(rel)
        if any(name in locks for locks in MANIFEST_TO_LOCKFILES.values()):
            lockfiles_found.append(rel)
        if ('sbom' in low_name or 'cyclonedx' in low_name or 'spdx' in low_name) and p.suffix.lower() in ('.json', '.xml'):
            sbom_files.append(rel)

        if p.suffix.lower() not in TEXT_EXTS and not name.startswith('.env'):
            continue
        if p.stat().st_size > MAX_FILE_BYTES:
            continue
        try:
            text = p.read_text(encoding='utf-8-sig', errors='strict')
        except (OSError, UnicodeDecodeError):
            continue

        files_scanned += 1
        is_ci = rel.startswith('.github/workflows/') and p.suffix.lower() in ('.yml', '.yaml')

        for lineno, line in enumerate(text.splitlines(), start=1):
            for pat_name, pat in SECRET_PATTERNS:
                if pat.search(line):
                    # NEVER log the secret value — only location & class
                    secret_hits.append({'file': rel, 'line': lineno, 'kind': pat_name})
                    problems.append(f'HARDCODED_SECRET_DETECTED:{pat_name}:{rel}:{lineno}')
            for m in FEATURE_FLAG_RE.finditer(line):
                feature_flags.add(m.group(0))
            if is_ci:
                if WRITE_ALL_PERM_RE.search(line):
                    ci_findings.append(f'CI_WRITE_ALL_PERMISSIONS:{rel}:{lineno}')
                    problems.append(f'CI_WRITE_ALL_PERMISSIONS:{rel}:{lineno}')
                if UNPINNED_ACTION_RE.search(line):
                    ci_findings.append(f'CI_UNPINNED_ACTION:{rel}:{lineno}')
                    warnings.append(f'CI_UNPINNED_ACTION:{rel}:{lineno}')
                if PR_TARGET_RE.search(line):
                    ci_findings.append(f'CI_PULL_REQUEST_TARGET:{rel}:{lineno}')
                    warnings.append(f'CI_PULL_REQUEST_TARGET:{rel}:{lineno}')

    # Check lockfile pairing per manifest directory
    lock_set = set(lockfiles_found)
    for m_rel in manifests_found:
        m_dir = str(Path(m_rel).parent).replace('\\', '/')
        m_name = Path(m_rel).name
        expected = MANIFEST_TO_LOCKFILES[m_name]
        has_lock = any(
            (lk if m_dir == '.' else f'{m_dir}/{lk}') in lock_set
            for lk in expected
        )
        if not has_lock:
            warnings.append(f'MISSING_LOCKFILE_FOR_MANIFEST:{m_rel}')

    return {
        'filesScanned': files_scanned,
        'secretHits': secret_hits,
        'manifests': manifests_found,
        'lockfiles': lockfiles_found,
        'sbomFiles': sbom_files,
        'ciFindings': sorted(set(ci_findings)),
        'featureFlags': sorted(feature_flags)[:50],
        'problems': sorted(set(problems)),
        'warnings': sorted(set(warnings)),
    }


def evaluate_slo_budgets(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate observed operational metrics against SLO/SLI budgets (Q(P) non-regression)."""
    if not isinstance(spec, dict):
        return {'status': 'BLOCKED', 'problems': ['SLO_SPEC_NOT_OBJECT'], 'checked': 0}
    ver_err = validate_optional_schema_version(spec, 'slo_spec')
    if ver_err:
        return {'status': 'BLOCKED', 'problems': [ver_err], 'checked': 0}
    budgets = spec.get('budgets')
    observed = spec.get('observed')
    if not isinstance(budgets, dict) or not isinstance(observed, dict):
        return {'status': 'BLOCKED', 'problems': ['SLO_MISSING_BUDGETS_OR_OBSERVED'], 'checked': 0}

    problems: list[str] = []
    checked = 0
    max_rules = ('maxLatencyMs', 'maxErrorRate', 'maxMemoryMb')
    min_rules = ('minAvailability',)

    for key in max_rules:
        if key in budgets:
            b = budgets[key]
            o = observed.get(key)
            if isinstance(b, bool) or not isinstance(b, (int, float)) or isinstance(o, bool) or not isinstance(o, (int, float)):
                problems.append(f'SLO_INVALID_METRIC:{key}')
            else:
                checked += 1
                if o > b:
                    problems.append(f'SLO_BUDGET_BREACHED:{key}:observed={o}>budget={b}')

    for key in min_rules:
        if key in budgets:
            b = budgets[key]
            o = observed.get(key)
            if isinstance(b, bool) or not isinstance(b, (int, float)) or isinstance(o, bool) or not isinstance(o, (int, float)):
                problems.append(f'SLO_INVALID_METRIC:{key}')
            else:
                checked += 1
                if o < b:
                    problems.append(f'SLO_BUDGET_BREACHED:{key}:observed={o}<budget={b}')

    if checked == 0 and not problems:
        return {'status': 'UNVERIFIED', 'problems': ['ZERO_SLO_METRICS_CHECKED'], 'checked': 0}
    return {'status': 'BLOCKED' if problems else 'VERIFIED', 'problems': problems, 'checked': checked}


def audit_project(root: Path, *, slo_spec: dict[str, Any] | None = None) -> dict[str, Any]:
    root_p = Path(root)
    if is_link_or_junction(root_p) or not root_p.is_dir():
        return {'status': 'BLOCKED', 'reason': 'INVALID_ROOT_DIR', 'problems': ['INVALID_ROOT_DIR'], 'warnings': []}
    scan = _scan_secrets_and_hygiene(root_p)
    problems = list(scan['problems'])
    warnings = list(scan['warnings'])

    slo_res = None
    if slo_spec is not None:
        slo_res = evaluate_slo_budgets(slo_spec)
        if slo_res['status'] != 'VERIFIED':
            problems.extend(slo_res['problems'])

    status = 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED'
    out: dict[str, Any] = {
        'status': status,
        'filesScanned': scan['filesScanned'],
        'secretHits': scan['secretHits'],
        'manifests': scan['manifests'],
        'lockfiles': scan['lockfiles'],
        'sbomFiles': scan['sbomFiles'],
        'ciFindings': scan['ciFindings'],
        'featureFlags': scan['featureFlags'],
        'problems': sorted(set(problems)),
        'warnings': sorted(set(warnings)),
    }
    if slo_res is not None:
        out['slo'] = slo_res
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', '--repo', dest='root', required=True, type=Path, help='project directory to audit passively')
    ap.add_argument('--slo-spec', type=Path, help='optional JSON file with {budgets: {...}, observed: {...}}')
    a = ap.parse_args(argv)
    slo_doc = None
    if a.slo_spec is not None:
        try:
            slo_doc = json.loads(a.slo_spec.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as exc:
            print(json.dumps({'status': 'BLOCKED', 'reason': f'SLO_SPEC_LOAD_ERROR:{exc}'}, ensure_ascii=False))
            return 2
    res = audit_project(a.root, slo_spec=slo_doc)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res['status'] in ('VERIFIED', 'PARTIAL') else 2


if __name__ == '__main__':
    sys.exit(main())
