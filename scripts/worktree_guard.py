#!/usr/bin/env python3
"""Teseo v2.5: live multi-worktree collision detector & cooperative file claim guard.

1. Live scan (POSIX + /usr/bin/git): inspects all registered worktrees via
   `git worktree list --porcelain` without executing repo hooks/fsmonitor/filters
   and detects any file currently dirty or modified across two or more worktrees
   (LIVE_WORKTREE_FILE_COLLISION).
2. Cooperative claims (POSIX flock): manages exclusive per-file claims stored
   OUTSIDE the worktree (in --claims-dir / stateDir) so claims never dirty the
   working tree. Paths are always processed in canonical sorted order to avoid
   deadlocks.

Honest limitation: local host coordination on a single Git repository; does not
coordinate across separate machines.
"""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
from git_guard import PATCH_SAFETY, TRUSTED_GIT, Blocked, git, status_paths  # noqa: E402
from path_policy import Denied, components  # noqa: E402

CLAIMS_VERSION = 'teseo-worktree-claims-v1'
POSIX = os.name == 'posix'


def _require_posix_git():
    if not POSIX:
        raise Blocked('UNSUPPORTED_PLATFORM')
    if not TRUSTED_GIT:
        raise Blocked('TRUSTED_GIT_UNAVAILABLE')


@contextmanager
def _claims_lock(claims_dir: Path):
    if not POSIX:
        raise Blocked('UNSUPPORTED_PLATFORM')
    import fcntl
    claims_dir.mkdir(parents=True, exist_ok=True)
    lock_path = claims_dir / '.teseo-worktree-claims.lock'
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _canonical_paths(paths: list[str]) -> list[str]:
    out = set()
    for p in paths:
        if not isinstance(p, str) or not p.strip():
            raise Blocked('BAD_CLAIM_PATH')
        try:
            parts = components(p.strip())
        except Denied as exc:
            raise Blocked(f'BAD_CLAIM_PATH:{exc}') from exc
        out.add('/'.join(parts))
    return sorted(out)


def _read_claims(claims_file: Path) -> dict[str, str]:
    if not claims_file.exists():
        return {}
    obj = json.loads(claims_file.read_text(encoding='utf-8'))
    if not isinstance(obj, dict) or obj.get('version') != CLAIMS_VERSION or not isinstance(obj.get('claims'), dict):
        raise Blocked('CLAIMS_FILE_CORRUPT')
    return {str(k): str(v) for k, v in obj['claims'].items()}


def _write_claims(claims_file: Path, claims: dict[str, str]):
    payload = {'version': CLAIMS_VERSION, 'claims': dict(sorted(claims.items()))}
    tmp = claims_file.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, claims_file)


def claim_files(claims_dir: Path, worktree: str, paths: list[str]) -> dict:
    wt = str(Path(worktree).resolve())
    norm_paths = _canonical_paths(paths)
    if not norm_paths:
        raise Blocked('EMPTY_CLAIM_PATHS')
    claims_dir = Path(claims_dir).resolve()
    claims_file = claims_dir / 'worktree-claims.json'
    with _claims_lock(claims_dir):
        claims = _read_claims(claims_file)
        conflicts = []
        for p in norm_paths:
            owner = claims.get(p)
            if owner is not None and owner != wt:
                conflicts.append(f'WORKTREE_CLAIM_CONFLICT:{p}:held_by={owner}')
        if conflicts:
            return {'status': 'BLOCKED', 'action': 'claim', 'worktree': wt, 'conflicts': sorted(conflicts)}
        for p in norm_paths:
            claims[p] = wt
        _write_claims(claims_file, claims)
        return {'status': 'VERIFIED', 'action': 'claim', 'worktree': wt, 'claimed': norm_paths}


def release_files(claims_dir: Path, worktree: str, paths: list[str] | None = None) -> dict:
    wt = str(Path(worktree).resolve())
    target_paths = set(_canonical_paths(paths)) if paths else None
    claims_dir = Path(claims_dir).resolve()
    claims_file = claims_dir / 'worktree-claims.json'
    with _claims_lock(claims_dir):
        claims = _read_claims(claims_file)
        released = []
        for p in sorted(list(claims)):
            if claims[p] == wt and (target_paths is None or p in target_paths):
                del claims[p]
                released.append(p)
        _write_claims(claims_file, claims)
        return {'status': 'VERIFIED', 'action': 'release', 'worktree': wt, 'released': released}


def list_worktrees(repo: Path) -> list[dict]:
    _require_posix_git()
    raw = git(repo, 'worktree', 'list', '--porcelain')
    entries = []
    cur: dict = {}
    for line in raw.splitlines():
        if not line.strip():
            if cur:
                entries.append(cur)
                cur = {}
            continue
        key, _, val = line.partition(' ')
        cur[key] = val.strip()
    if cur:
        entries.append(cur)
    return entries


def scan_live_collisions(repo: Path, baseline: str | None = None) -> dict:
    _require_posix_git()
    repo = Path(repo).resolve()
    wts = list_worktrees(repo)
    per_wt: dict[str, list[str]] = {}
    file_owners: dict[str, list[str]] = {}

    for entry in wts:
        wt_path_str = entry.get('worktree')
        if not wt_path_str:
            continue
        wt_path = Path(wt_path_str)
        if not wt_path.is_dir():
            continue
        touched = set(status_paths(wt_path))
        if baseline:
            try:
                diff_out = git(wt_path, 'diff', *PATCH_SAFETY, '--name-only', f'{baseline}...HEAD')
                touched.update(line.strip() for line in diff_out.splitlines() if line.strip())
            except Blocked as exc:
                raise Blocked(f'INVALID_BASELINE_REF:{baseline}:{exc}') from exc
        sorted_touched = sorted(touched)
        per_wt[wt_path_str] = sorted_touched
        for rel in sorted_touched:
            file_owners.setdefault(rel, []).append(wt_path_str)

    collisions = []
    for rel, owners in sorted(file_owners.items()):
        if len(owners) > 1:
            collisions.append({
                'path': rel,
                'worktrees': sorted(owners),
                'code': f'LIVE_WORKTREE_FILE_COLLISION:{rel}',
            })

    return {
        'status': 'BLOCKED' if collisions else 'VERIFIED',
        'action': 'scan',
        'worktreesChecked': len(per_wt),
        'collisions': collisions,
        'perWorktreeTouched': per_wt,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)

    s = sub.add_parser('scan')
    s.add_argument('--repo', required=True, type=Path)
    s.add_argument('--baseline', help='optional baseline commit/branch to include committed branch diffs')

    c = sub.add_parser('claim')
    c.add_argument('--claims-dir', required=True, type=Path)
    c.add_argument('--worktree', required=True)
    c.add_argument('--paths', required=True, help='comma-separated canonical relative paths')

    r = sub.add_parser('release')
    r.add_argument('--claims-dir', required=True, type=Path)
    r.add_argument('--worktree', required=True)
    r.add_argument('--paths', help='optional comma-separated paths; omit to release all claims by worktree')

    a = ap.parse_args(argv)
    try:
        if a.cmd == 'scan':
            report = scan_live_collisions(a.repo, baseline=a.baseline)
        elif a.cmd == 'claim':
            report = claim_files(a.claims_dir, a.worktree, [x for x in a.paths.split(',') if x.strip()])
        else:
            p_list = [x for x in a.paths.split(',') if x.strip()] if a.paths else None
            report = release_files(a.claims_dir, a.worktree, p_list)
    except (Blocked, OSError, ValueError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'VERIFIED' else 2


if __name__ == '__main__':
    sys.exit(main())
