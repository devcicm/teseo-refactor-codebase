#!/usr/bin/env python3
"""Teseo v2.5: passive database migration & expand-contract safety auditor.

Inspects SQL, Alembic, Prisma, Flyway and Django migration files statically
(zero DB connections, zero code execution) to detect:
  - Destructive DDL without expand-contract marker (DROP TABLE/COLUMN, TRUNCATE, ALTER TYPE).
  - Blocking NOT NULL additions without DEFAULT.
  - Missing or empty Alembic downgrade() rollback hooks.
  - Non-idempotent CREATE TABLE / CREATE INDEX warnings.
"""
from __future__ import annotations
import argparse
import ast
import json
from pathlib import Path
import re
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from path_policy import is_link_or_junction  # noqa: E402

SKIP_DIRS = frozenset({'.git', 'node_modules', '.venv', 'venv', '__pycache__', 'dist', 'build', '.tox'})
MAX_MIGRATION_FILES = 500
MAX_FILE_BYTES = 512 * 1024

EXPAND_CONTRACT_MARKER = re.compile(r'teseo:expand-contract-approved', re.I)
DROP_TABLE_RE = re.compile(r'\bDROP\s+TABLE\b', re.I)
DROP_COL_RE = re.compile(r'\bDROP\s+COLUMN\b|\bop\.drop_column\s*\(|\bop\.drop_table\s*\(', re.I)
TRUNCATE_RE = re.compile(r'\bTRUNCATE\s+TABLE\b|\bTRUNCATE\s+[A-Za-z_"]', re.I)
ALTER_TYPE_RE = re.compile(r'\bALTER\s+COLUMN\b[^;\n]*\bTYPE\b', re.I)
ADD_NOT_NULL_RE = re.compile(r'\bADD\s+COLUMN\b[^;\n]*\bNOT\s+NULL\b', re.I)
HAS_DEFAULT_RE = re.compile(r'\bDEFAULT\b', re.I)
CREATE_TABLE_RE = re.compile(r'\bCREATE\s+TABLE\s+(?!IF\s+NOT\s+EXISTS\b)', re.I)
CREATE_INDEX_RE = re.compile(r'\bCREATE\s+(?:UNIQUE\s+)?INDEX\s+(?!CONCURRENTLY\b)(?!IF\s+NOT\s+EXISTS\b)', re.I)


def _is_migration_file(rel_posix: str) -> bool:
    low = rel_posix.lower()
    parts = low.split('/')
    in_mig_dir = any(p in ('migrations', 'alembic', 'prisma', 'flyway', 'db', 'sql') for p in parts[:-1])
    name = parts[-1]
    if name.endswith('.sql') and (in_mig_dir or re.match(r'^v\d+__.*\.sql$', name)):
        return True
    if name.endswith('.py') and any(p in ('migrations', 'versions') for p in parts[:-1]) and name != '__init__.py':
        return True
    return False


def _audit_alembic_py(rel: str, text: str, problems: list[str], warnings: list[str]) -> None:
    if 'op.' not in text and 'def upgrade' not in text:
        return
    try:
        tree = ast.parse(text)
    except SyntaxError:
        problems.append(f'{rel}:MIGRATION_SYNTAX_ERROR')
        return
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    if 'upgrade' in funcs:
        if 'downgrade' not in funcs:
            problems.append(f'{rel}:MISSING_ROLLBACK_DOWNGRADE')
        else:
            body = funcs['downgrade'].body
            # Check if downgrade is just pass / docstring / Ellipsis
            meaningful = [
                stmt for stmt in body
                if not isinstance(stmt, ast.Pass)
                and not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant))
            ]
            if not meaningful:
                warnings.append(f'{rel}:EMPTY_ROLLBACK_DOWNGRADE')


def audit_migrations(root: Path) -> dict[str, Any]:
    root_p = Path(root)
    if is_link_or_junction(root_p) or not root_p.is_dir():
        return {'status': 'BLOCKED', 'reason': 'INVALID_ROOT_DIR', 'filesScanned': 0, 'problems': ['INVALID_ROOT_DIR'], 'warnings': []}

    problems: list[str] = []
    warnings: list[str] = []
    scanned: list[str] = []

    for p in sorted(root_p.rglob('*')):
        if len(scanned) >= MAX_MIGRATION_FILES:
            warnings.append('MIGRATION_SCAN_TRUNCATED')
            break
        if is_link_or_junction(p) or not p.is_file():
            continue
        rel = p.relative_to(root_p).as_posix()
        if any(seg in SKIP_DIRS for seg in rel.split('/')):
            continue
        if not _is_migration_file(rel):
            continue
        if p.stat().st_size > MAX_FILE_BYTES:
            warnings.append(f'{rel}:MIGRATION_FILE_TOO_LARGE')
            continue
        try:
            text = p.read_text(encoding='utf-8-sig', errors='strict')
        except (OSError, UnicodeDecodeError):
            problems.append(f'{rel}:MIGRATION_UNREADABLE_OR_BINARY')
            continue

        scanned.append(rel)
        approved = bool(EXPAND_CONTRACT_MARKER.search(text))

        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith('--') or stripped.startswith('#'):
                continue
            if not approved:
                if DROP_TABLE_RE.search(line) or DROP_COL_RE.search(line):
                    problems.append(f'{rel}:{lineno}:DESTRUCTIVE_DDL_WITHOUT_EXPAND_CONTRACT')
                if TRUNCATE_RE.search(line):
                    problems.append(f'{rel}:{lineno}:TRUNCATE_WITHOUT_EXPAND_CONTRACT')
                if ALTER_TYPE_RE.search(line):
                    problems.append(f'{rel}:{lineno}:BLOCKING_ALTER_TYPE_WITHOUT_EXPAND_CONTRACT')
                if ADD_NOT_NULL_RE.search(line) and not HAS_DEFAULT_RE.search(line):
                    problems.append(f'{rel}:{lineno}:BLOCKING_NOT_NULL_WITHOUT_DEFAULT')
            if CREATE_TABLE_RE.search(line):
                warnings.append(f'{rel}:{lineno}:NON_IDEMPOTENT_CREATE_TABLE')
            if CREATE_INDEX_RE.search(line):
                warnings.append(f'{rel}:{lineno}:NON_IDEMPOTENT_OR_LOCKING_CREATE_INDEX')

        if rel.endswith('.py'):
            _audit_alembic_py(rel, text, problems, warnings)

    if not scanned:
        return {
            'status': 'UNVERIFIED',
            'filesScanned': 0,
            'migrations': [],
            'problems': [],
            'warnings': ['NO_MIGRATION_FILES_FOUND'],
        }

    status = 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED'
    return {
        'status': status,
        'filesScanned': len(scanned),
        'migrations': scanned,
        'problems': sorted(set(problems)),
        'warnings': sorted(set(warnings)),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', '--repo', dest='root', required=True, type=Path, help='project directory to audit passively')
    a = ap.parse_args(argv)
    res = audit_migrations(a.root)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res['status'] in ('VERIFIED', 'PARTIAL') else 2


if __name__ == '__main__':
    sys.exit(main())
