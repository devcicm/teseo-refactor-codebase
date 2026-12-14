#!/usr/bin/env python3
"""Teseo v2.5: branch & worktree promotion lifecycle manager.

Solves uncontrolled branch/worktree sprawl while preserving 100% audit history
(zero dark data):
  - Groups N iterative branches/worktrees (e.g. branch-1 .. branch-5) under one
    numbered lifecycle (cycleId, promotionId, targetBranch such as 'main').
  - Records every candidate branch's commit SHA, worktree path, summary and
    verification status in an ACID-atomic lifecycle manifest outside the repo.
  - Plans and (only when explicitly authorized with --execute) executes:
      1. Fast-forward or --no-ff merge of the single verified winning branch
         into targetBranch with a structured commit message & annotated tag
         embedding the Promotion ID and full lineage of all N branches.
      2. Deterministic retirement (worktree remove + branch delete) of all
         merged/superseded temporary branches of the closed cycle.
      3. Creation of the next isolated cycle (CYCLE-N+1) from the clean
         targetBranch for subsequent safe work.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_guard  # noqa: E402
from path_policy import is_link_or_junction  # noqa: E402

LIFECYCLE_VERSION = 'teseo-branch-lifecycle-v1'
CYCLE_STATES = frozenset({'ACTIVE', 'PROMOTING', 'PROMOTED', 'ARCHIVED'})
BRANCH_STATES = frozenset({'ACTIVE', 'VERIFIED_CANDIDATE', 'SUPERSEDED', 'PROMOTED', 'RETIRED'})
SLUG_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$')
CYCLE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
COMMIT_RE = re.compile(r'^[a-f0-9]{7,64}$')
PROTECTED_BRANCHES = frozenset({'main', 'master', 'HEAD'})


class LifecycleError(ValueError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _atomic_write_json(path: Path, doc: dict[str, Any]) -> None:
    p = Path(path)
    if is_link_or_junction(p):
        raise LifecycleError(f'MANIFEST_SYMLINK:{p}')
    for parent in p.parents:
        if is_link_or_junction(parent):
            raise LifecycleError(f'MANIFEST_PARENT_SYMLINK:{parent}')
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f'.{p.name}.{secrets.token_hex(8)}.tmp')
    raw = (json.dumps(doc, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    try:
        with tmp.open('wb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except BaseException:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise


def _load_manifest(path: Path) -> dict[str, Any]:
    p = Path(path)
    if is_link_or_junction(p) or not p.is_file():
        raise LifecycleError(f'LIFECYCLE_MANIFEST_MISSING:{p}')
    try:
        doc = json.loads(p.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise LifecycleError(f'LIFECYCLE_MANIFEST_INVALID_JSON:{exc}') from exc
    if not isinstance(doc, dict) or doc.get('version') != LIFECYCLE_VERSION:
        raise LifecycleError('UNSUPPORTED_LIFECYCLE_VERSION')
    if not isinstance(doc.get('branches'), list):
        raise LifecycleError('INVALID_BRANCHES_LIST')
    return doc


def _validate_slug(val: Any, label: str, regex: re.Pattern[str] = SLUG_RE) -> str:
    if not isinstance(val, str) or not regex.fullmatch(val) or '..' in val:
        raise LifecycleError(f'INVALID_{label}')
    return val


def init_cycle(
    manifest_path: Path,
    cycle_id: str,
    promotion_id: str,
    *,
    target_branch: str = 'main',
    description: str = '',
    base_commit: str | None = None,
) -> dict[str, Any]:
    """Initialize a new numbered branch/worktree lifecycle manifest."""
    cid = _validate_slug(cycle_id, 'CYCLE_ID', CYCLE_ID_RE)
    pid = _validate_slug(promotion_id, 'PROMOTION_ID', CYCLE_ID_RE)
    target = _validate_slug(target_branch, 'TARGET_BRANCH')
    if not isinstance(description, str):
        raise LifecycleError('INVALID_DESCRIPTION')
    if base_commit is not None and (not isinstance(base_commit, str) or not COMMIT_RE.fullmatch(base_commit)):
        raise LifecycleError('INVALID_BASE_COMMIT')

    doc = {
        'version': LIFECYCLE_VERSION,
        'cycleId': cid,
        'promotionId': pid,
        'targetBranch': target,
        'status': 'ACTIVE',
        'description': description.strip()[:300],
        'baseCommit': base_commit,
        'createdAt': _utc_now(),
        'updatedAt': _utc_now(),
        'winnerBranch': None,
        'promotionTag': None,
        'promotionCommit': None,
        'branches': [],
    }
    _atomic_write_json(manifest_path, doc)
    return {'status': 'INITIALIZED', 'cycleId': cid, 'promotionId': pid, 'manifest': str(Path(manifest_path).resolve())}


def register_branch(
    manifest_path: Path,
    branch: str,
    commit: str,
    summary: str,
    *,
    order: int | None = None,
    worktree: str | None = None,
    state: str = 'ACTIVE',
) -> dict[str, Any]:
    """Register or update a branch/worktree iteration inside an ACTIVE lifecycle."""
    doc = _load_manifest(manifest_path)
    if doc.get('status') != 'ACTIVE':
        raise LifecycleError(f'CYCLE_NOT_ACTIVE:{doc.get("status")}')
    br = _validate_slug(branch, 'BRANCH_NAME')
    if br == doc['targetBranch'] or br in PROTECTED_BRANCHES:
        raise LifecycleError(f'CANNOT_REGISTER_PROTECTED_BRANCH:{br}')
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        raise LifecycleError('INVALID_BRANCH_COMMIT')
    if not isinstance(summary, str) or not summary.strip():
        raise LifecycleError('MISSING_BRANCH_SUMMARY')
    if not isinstance(state, str) or state not in BRANCH_STATES:
        raise LifecycleError(f'INVALID_BRANCH_STATE:{state}')
    if worktree is not None and (not isinstance(worktree, str) or not worktree.strip()):
        raise LifecycleError('INVALID_WORKTREE_PATH')

    existing = next((b for b in doc['branches'] if isinstance(b, dict) and b.get('branch') == br), None)
    seq = order if (isinstance(order, int) and not isinstance(order, bool) and order >= 1) else (
        existing['order'] if existing else len(doc['branches']) + 1
    )
    entry = {
        'order': seq,
        'branch': br,
        'commit': commit,
        'worktree': worktree.strip() if worktree else None,
        'summary': summary.strip()[:240],
        'state': state,
        'updatedAt': _utc_now(),
    }
    if existing is not None:
        doc['branches'] = [entry if b.get('branch') == br else b for b in doc['branches']]
    else:
        doc['branches'].append(entry)
    doc['branches'].sort(key=lambda b: (b.get('order', 0), b.get('branch', '')))
    doc['updatedAt'] = _utc_now()
    _atomic_write_json(manifest_path, doc)
    return {'status': 'REGISTERED', 'cycleId': doc['cycleId'], 'branch': entry, 'totalBranches': len(doc['branches'])}


def build_promotion_message(doc: dict[str, Any], winner_branch: str) -> str:
    """Build deterministic merge commit / tag message capturing the Promotion ID & N-branch lineage."""
    lines = [
        f"promote({doc['promotionId']}): close {doc['cycleId']} via {winner_branch} -> {doc['targetBranch']}",
        '',
        f"Cycle-Id: {doc['cycleId']}",
        f"Promotion-Id: {doc['promotionId']}",
        f"Winner-Branch: {winner_branch}",
        f"Target-Branch: {doc['targetBranch']}",
    ]
    if doc.get('description'):
        lines.append(f"Scope: {doc['description']}")
    lines.append('')
    lines.append('Lineage (branches retired upon promotion):')
    for b in doc['branches']:
        role = 'WINNER' if b['branch'] == winner_branch else 'SUPERSEDED'
        lines.append(f"  - [{b['order']}] {b['branch']} ({b['commit'][:10]}) [{role}]: {b['summary']}")
    return '\n'.join(lines) + '\n'


def plan_promotion(
    manifest_path: Path,
    winner_branch: str,
    *,
    tag_name: str | None = None,
    verdict: str = 'VERIFIED',
) -> dict[str, Any]:
    """Validate promotion preconditions and emit a deterministic dry-run merge + cleanup plan."""
    doc = _load_manifest(manifest_path)
    if doc.get('status') != 'ACTIVE':
        return {'status': 'BLOCKED', 'reason': f'CYCLE_NOT_ACTIVE:{doc.get("status")}'}
    if verdict not in ('VERIFIED', 'PASS'):
        return {'status': 'BLOCKED', 'reason': f'PROMOTION_REQUIRES_VERIFIED_VERDICT:{verdict}'}

    branches = doc['branches']
    winner = next((b for b in branches if isinstance(b, dict) and b.get('branch') == winner_branch), None)
    if winner is None:
        return {'status': 'BLOCKED', 'reason': f'WINNER_BRANCH_NOT_IN_CYCLE:{winner_branch}'}
    if winner.get('state') != 'VERIFIED_CANDIDATE':
        return {'status': 'BLOCKED', 'reason': f'WINNER_NOT_VERIFIED_CANDIDATE:{winner.get("state")}'}

    tag = tag_name or f"promo/{doc['promotionId']}"
    _validate_slug(tag, 'TAG_NAME')

    retire_worktrees = [b['worktree'] for b in branches if b.get('worktree')]
    retire_branches = [b['branch'] for b in branches]
    message = build_promotion_message(doc, winner_branch)
    lineage_sha = hashlib.sha256(message.encode('utf-8')).hexdigest()

    return {
        'status': 'VERIFIED',
        'mode': 'DRY_RUN_PLAN',
        'cycleId': doc['cycleId'],
        'promotionId': doc['promotionId'],
        'targetBranch': doc['targetBranch'],
        'winnerBranch': winner_branch,
        'winnerCommit': winner['commit'],
        'tagName': tag,
        'lineageSha256': lineage_sha,
        'mergeMessage': message,
        'retireWorktrees': retire_worktrees,
        'retireBranches': retire_branches,
        'totalBranchesInCycle': len(branches),
    }


def _resolve_git_binary() -> str:
    if os.name == 'nt':
        cand = git_guard._find_windows_custody_git()
        if cand:
            return cand
    if git_guard.TRUSTED_GIT and Path(git_guard.TRUSTED_GIT).is_file():
        return git_guard.TRUSTED_GIT
    raise LifecycleError('TRUSTED_GIT_NOT_FOUND')


def _git(repo: Path, git_bin: str, *args: str) -> str:
    cmd = [
        git_bin, '-C', str(repo), '--no-optional-locks',
        '-c', 'core.fsmonitor=false',
        '-c', f'core.hooksPath={os.devnull}',
        '--no-pager',
    ] + list(args)
    proc = subprocess.run(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=git_guard.git_environment(), timeout=git_guard.GIT_TIMEOUT, check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode('utf-8', 'replace').strip()[:240]
        raise LifecycleError(f'GIT_CMD_FAILED:{args[0]}:{err}')
    return proc.stdout.decode('utf-8', 'replace').strip()


def _list_git_worktrees(repo: Path, git_bin: str) -> list[dict[str, Any]]:
    """Parse `git worktree list --porcelain` into structured worktree records."""
    raw = _git(repo, git_bin, 'worktree', 'list', '--porcelain')
    entries: list[dict[str, Any]] = []
    cur: dict[str, Any] = {}
    for line in raw.splitlines():
        if not line.strip():
            if cur:
                entries.append(cur)
                cur = {}
            continue
        if line.startswith('worktree '):
            cur['path'] = str(Path(line[len('worktree '):].strip()).resolve())
        elif line.startswith('HEAD '):
            cur['head'] = line[len('HEAD '):].strip()
        elif line.startswith('branch '):
            ref = line[len('branch '):].strip()
            cur['branch'] = ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref
        elif line == 'detached':
            cur['detached'] = True
        elif line.startswith('locked'):
            cur['locked'] = True
    if cur:
        entries.append(cur)
    return entries


def audit_workspace(manifest_path: Path, repo_root: Path) -> dict[str, Any]:
    """Classify every real Git branch and worktree against the lifecycle manifest (zero dark data)."""
    doc = _load_manifest(manifest_path)
    repo = Path(repo_root)
    if is_link_or_junction(repo) or not repo.is_dir():
        raise LifecycleError('INVALID_REPO_ROOT')
    repo = repo.resolve()
    git_bin = _resolve_git_binary()

    target = doc['targetBranch']
    reg_branches = {b['branch'] for b in doc['branches'] if isinstance(b, dict) and b.get('branch')}
    reg_worktrees = {
        str(Path(b['worktree']).resolve())
        for b in doc['branches'] if isinstance(b, dict) and b.get('worktree')
    }

    all_branches = [
        line.strip()
        for line in _git(repo, git_bin, 'branch', '--format=%(refname:short)').splitlines()
        if line.strip()
    ]
    unregistered_branches = sorted(
        b for b in all_branches if b not in reg_branches and b != target and b not in PROTECTED_BRANCHES
    )
    missing_registered_branches = sorted(b for b in reg_branches if b not in set(all_branches))

    worktrees = _list_git_worktrees(repo, git_bin)
    dirty_worktrees: list[dict[str, Any]] = []
    unregistered_worktrees: list[dict[str, Any]] = []
    for wt in worktrees:
        wt_p = Path(wt['path'])
        is_primary = wt_p == repo
        is_dirty = bool(_git(wt_p, git_bin, 'status', '--porcelain=v1', '-uall')) if wt_p.is_dir() else False
        wt['dirty'] = is_dirty
        wt['registered'] = (wt['path'] in reg_worktrees) or is_primary
        if is_dirty:
            dirty_worktrees.append({'path': wt['path'], 'branch': wt.get('branch')})
        if not wt['registered']:
            unregistered_worktrees.append({'path': wt['path'], 'branch': wt.get('branch'), 'dirty': is_dirty})

    warnings: list[str] = []
    if unregistered_branches:
        warnings.append('UNREGISTERED_BRANCHES:' + ','.join(unregistered_branches))
    if unregistered_worktrees:
        warnings.append('UNREGISTERED_WORKTREES:' + str(len(unregistered_worktrees)))
    if missing_registered_branches:
        warnings.append('MISSING_REGISTERED_BRANCHES:' + ','.join(missing_registered_branches))

    return {
        'status': 'BLOCKED' if dirty_worktrees else ('PARTIAL' if warnings else 'VERIFIED'),
        'cycleId': doc['cycleId'],
        'targetBranch': target,
        'registeredBranches': sorted(reg_branches),
        'unregisteredBranches': unregistered_branches,
        'missingRegisteredBranches': missing_registered_branches,
        'worktrees': worktrees,
        'dirtyWorktrees': dirty_worktrees,
        'unregisteredWorktrees': unregistered_worktrees,
        'warnings': warnings,
    }


def _is_pid_alive(pid: int) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise LifecycleError(f'INVALID_PID:{pid}')
    if os.name == 'nt':
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def check_ports_and_pids(
    *,
    ports: list[int] | None = None,
    pids: list[int] | None = None,
    host: str = '127.0.0.1',
) -> dict[str, Any]:
    """Verify loopback ports are free and no zombie PIDs remain alive across worktrees."""
    if host not in ('127.0.0.1', 'localhost', '::1'):
        raise LifecycleError(f'NON_LOOPBACK_PORT_CHECK_REFUSED:{host}')
    problems: list[str] = []
    occupied_ports: list[int] = []
    free_ports: list[int] = []
    alive_pids: list[int] = []

    for port in (ports or []):
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise LifecycleError(f'INVALID_PORT:{port}')
        family = socket.AF_INET6 if ':' in host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(0.15)
        try:
            rc = sock.connect_ex((host, port))
        finally:
            sock.close()
        if rc == 0:
            occupied_ports.append(port)
            problems.append(f'ZOMBIE_OR_OCCUPIED_PORT:{host}:{port}')
        else:
            free_ports.append(port)

    for pid in (pids or []):
        if _is_pid_alive(pid):
            alive_pids.append(pid)
            problems.append(f'ZOMBIE_PROCESS_ALIVE:{pid}')

    return {
        'status': 'BLOCKED' if problems else 'VERIFIED',
        'host': host,
        'freePorts': free_ports,
        'occupiedPorts': occupied_ports,
        'alivePids': alive_pids,
        'problems': problems,
    }


def execute_promotion(
    manifest_path: Path,
    repo_root: Path,
    winner_branch: str,
    *,
    tag_name: str | None = None,
    verdict: str = 'VERIFIED',
    delete_branches: bool = True,
    remove_worktrees: bool = True,
    force_dirty_worktrees: bool = False,
    check_ports: list[int] | None = None,
) -> dict[str, Any]:
    """Execute an owner-authorized promotion into targetBranch, tag lineage, and retire cycle branches."""
    plan = plan_promotion(manifest_path, winner_branch, tag_name=tag_name, verdict=verdict)
    if plan['status'] != 'VERIFIED':
        return plan

    if check_ports:
        port_res = check_ports_and_pids(ports=check_ports)
        if port_res['status'] != 'VERIFIED':
            raise LifecycleError('ZOMBIE_PORT_BLOCK:' + ','.join(port_res['problems']))

    repo = Path(repo_root)
    if is_link_or_junction(repo) or not repo.is_dir():
        raise LifecycleError('INVALID_REPO_ROOT')
    repo = repo.resolve()
    git_bin = _resolve_git_binary()

    # Preflight: target repo and every worktree tied to this cycle must be clean
    ws_audit = audit_workspace(manifest_path, repo)
    dirty = _git(repo, git_bin, 'status', '--porcelain=v1', '-uall')
    if dirty:
        raise LifecycleError('REPO_NOT_CLEAN_FOR_PROMOTION')

    retire_branch_set = set(plan['retireBranches'])
    wt_to_remove: list[str] = []
    seen_wt: set[str] = set()
    for wt in ws_audit['worktrees']:
        wt_path = wt['path']
        if Path(wt_path) == repo:
            continue
        if wt_path in {str(Path(p).resolve()) for p in plan['retireWorktrees']} or wt.get('branch') in retire_branch_set:
            if wt.get('dirty') and not force_dirty_worktrees:
                raise LifecycleError(f'DIRTY_WORKTREE_REFUSED_REMOVAL:{wt_path}')
            if wt.get('locked'):
                raise LifecycleError(f'LOCKED_WORKTREE_REFUSED_REMOVAL:{wt_path}')
            if wt_path not in seen_wt:
                seen_wt.add(wt_path)
                wt_to_remove.append(wt_path)

    target = plan['targetBranch']
    tag = plan['tagName']
    msg = plan['mergeMessage']

    # Checkout targetBranch and merge winner with --no-ff so promotion commit preserves full audit trail
    _git(repo, git_bin, 'checkout', target)
    _git(repo, git_bin, 'merge', '--no-ff', winner_branch, '-m', msg)
    promo_commit = _git(repo, git_bin, 'rev-parse', 'HEAD')
    _git(repo, git_bin, 'tag', '-a', tag, promo_commit, '-m', msg)

    removed_worktrees: list[str] = []
    if remove_worktrees:
        for wt_path in wt_to_remove:
            wt_p = Path(wt_path)
            if wt_p.exists() and wt_p.resolve() != repo:
                remove_args = ['worktree', 'remove'] + (['--force'] if force_dirty_worktrees else []) + [str(wt_p)]
                _git(repo, git_bin, *remove_args)
                removed_worktrees.append(str(wt_p))
        _git(repo, git_bin, 'worktree', 'prune')

    deleted_branches: list[str] = []
    if delete_branches:
        for br in plan['retireBranches']:
            if br == target or br in PROTECTED_BRANCHES:
                continue
            # Winner is merged (-d); superseded branches were already captured by SHA in tag & manifest (-D)
            flag = '-d' if br == winner_branch else '-D'
            _git(repo, git_bin, 'branch', flag, br)
            deleted_branches.append(br)

    # Atomically close lifecycle manifest with full audit record
    doc = _load_manifest(manifest_path)
    doc['status'] = 'PROMOTED'
    doc['winnerBranch'] = winner_branch
    doc['promotionTag'] = tag
    doc['promotionCommit'] = promo_commit
    doc['lineageSha256'] = plan['lineageSha256']
    doc['unregisteredBranchesPreserved'] = ws_audit['unregisteredBranches']
    doc['updatedAt'] = _utc_now()
    for b in doc['branches']:
        b['state'] = 'PROMOTED' if b['branch'] == winner_branch else 'RETIRED'
        b['retiredAt'] = doc['updatedAt']
    _atomic_write_json(manifest_path, doc)

    return {
        'status': 'PROMOTED',
        'cycleId': doc['cycleId'],
        'promotionId': doc['promotionId'],
        'targetBranch': target,
        'winnerBranch': winner_branch,
        'promotionCommit': promo_commit,
        'promotionTag': tag,
        'lineageSha256': plan['lineageSha256'],
        'removedWorktrees': removed_worktrees,
        'deletedBranches': deleted_branches,
        'unregisteredBranchesPreserved': ws_audit['unregisteredBranches'],
    }


def start_next_cycle(
    previous_manifest: Path,
    next_manifest: Path,
    next_cycle_id: str,
    next_promotion_id: str,
    next_branch: str,
    *,
    repo_root: Path | None = None,
    worktree_path: Path | None = None,
    execute_git: bool = False,
    description: str = '',
) -> dict[str, Any]:
    """Open the next clean isolated cycle from the promoted targetBranch."""
    prev = _load_manifest(previous_manifest)
    if prev.get('status') != 'PROMOTED':
        return {'status': 'BLOCKED', 'reason': f'PREVIOUS_CYCLE_NOT_PROMOTED:{prev.get("status")}'}
    target = prev['targetBranch']
    nb = _validate_slug(next_branch, 'NEXT_BRANCH')
    if nb == target or nb in PROTECTED_BRANCHES:
        raise LifecycleError(f'CANNOT_USE_PROTECTED_NEXT_BRANCH:{nb}')

    base_commit = prev.get('promotionCommit')
    created_wt = None
    if execute_git:
        if repo_root is None:
            raise LifecycleError('REPO_ROOT_REQUIRED_FOR_EXECUTE_GIT')
        repo = Path(repo_root).resolve()
        git_bin = _resolve_git_binary()
        base_commit = _git(repo, git_bin, 'rev-parse', target)
        if worktree_path is not None:
            wt_p = Path(worktree_path)
            if is_link_or_junction(wt_p):
                raise LifecycleError('NEXT_WORKTREE_SYMLINK')
            _git(repo, git_bin, 'worktree', 'add', '-b', nb, str(wt_p), target)
            created_wt = str(wt_p.resolve())
        else:
            _git(repo, git_bin, 'branch', nb, target)

    init_cycle(
        next_manifest, next_cycle_id, next_promotion_id,
        target_branch=target, description=description, base_commit=base_commit,
    )
    if base_commit:
        register_branch(
            next_manifest, nb, base_commit,
            f'Initial isolated branch for {next_cycle_id} from {target} ({prev["promotionId"]})',
            order=1, worktree=created_wt, state='ACTIVE',
        )
    return {
        'status': 'NEXT_CYCLE_READY',
        'previousCycleId': prev['cycleId'],
        'nextCycleId': next_cycle_id,
        'nextPromotionId': next_promotion_id,
        'nextBranch': nb,
        'targetBranch': target,
        'baseCommit': base_commit,
        'worktree': created_wt,
        'manifest': str(Path(next_manifest).resolve()),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_init = sub.add_parser('init-cycle', help='initialize a new branch/worktree promotion cycle')
    p_init.add_argument('--manifest', required=True, type=Path)
    p_init.add_argument('--cycle-id', required=True)
    p_init.add_argument('--promotion-id', required=True)
    p_init.add_argument('--target-branch', default='main')
    p_init.add_argument('--description', default='')
    p_init.add_argument('--base-commit')

    p_reg = sub.add_parser('register-branch', help='register a branch/worktree iteration in the active cycle')
    p_reg.add_argument('--manifest', required=True, type=Path)
    p_reg.add_argument('--branch', required=True)
    p_reg.add_argument('--commit', required=True)
    p_reg.add_argument('--summary', required=True)
    p_reg.add_argument('--order', type=int)
    p_reg.add_argument('--worktree')
    p_reg.add_argument('--state', default='ACTIVE', choices=sorted(BRANCH_STATES))

    p_plan = sub.add_parser('plan-promote', help='dry-run promotion & cleanup plan with full lineage')
    p_plan.add_argument('--manifest', required=True, type=Path)
    p_plan.add_argument('--winner', required=True)
    p_plan.add_argument('--tag')
    p_plan.add_argument('--verdict', default='VERIFIED')

    p_aud = sub.add_parser('audit-workspace', help='classify every real Git branch and worktree against the cycle manifest')
    p_aud.add_argument('--manifest', required=True, type=Path)
    p_aud.add_argument('--repo', required=True, type=Path)

    p_cp = sub.add_parser('check-ports', help='verify loopback ports are free and no zombie PIDs remain alive')
    p_cp.add_argument('--port', dest='ports', type=int, action='append', default=[])
    p_cp.add_argument('--pid', dest='pids', type=int, action='append', default=[])
    p_cp.add_argument('--host', default='127.0.0.1')

    p_exec = sub.add_parser('execute-promote', help='execute owner-authorized merge to target, tag lineage & retire branches')
    p_exec.add_argument('--manifest', required=True, type=Path)
    p_exec.add_argument('--repo', required=True, type=Path)
    p_exec.add_argument('--winner', required=True)
    p_exec.add_argument('--tag')
    p_exec.add_argument('--verdict', default='VERIFIED')
    p_exec.add_argument('--keep-branches', action='store_true')
    p_exec.add_argument('--keep-worktrees', action='store_true')
    p_exec.add_argument('--force-dirty-worktrees', action='store_true')

    p_next = sub.add_parser('next-cycle', help='open the next isolated cycle & optional worktree after promotion')
    p_next.add_argument('--previous-manifest', required=True, type=Path)
    p_next.add_argument('--next-manifest', required=True, type=Path)
    p_next.add_argument('--cycle-id', required=True)
    p_next.add_argument('--promotion-id', required=True)
    p_next.add_argument('--branch', required=True)
    p_next.add_argument('--repo', type=Path)
    p_next.add_argument('--worktree', type=Path)
    p_next.add_argument('--execute-git', action='store_true')
    p_next.add_argument('--description', default='')

    a = ap.parse_args(argv)
    try:
        if a.cmd == 'init-cycle':
            res = init_cycle(a.manifest, a.cycle_id, a.promotion_id,
                             target_branch=a.target_branch, description=a.description, base_commit=a.base_commit)
        elif a.cmd == 'register-branch':
            res = register_branch(a.manifest, a.branch, a.commit, a.summary,
                                  order=a.order, worktree=a.worktree, state=a.state)
        elif a.cmd == 'plan-promote':
            res = plan_promotion(a.manifest, a.winner, tag_name=a.tag, verdict=a.verdict)
        elif a.cmd == 'audit-workspace':
            res = audit_workspace(a.manifest, a.repo)
        elif a.cmd == 'check-ports':
            res = check_ports_and_pids(ports=a.ports, pids=a.pids, host=a.host)
        elif a.cmd == 'execute-promote':
            res = execute_promotion(
                a.manifest, a.repo, a.winner, tag_name=a.tag, verdict=a.verdict,
                delete_branches=not a.keep_branches, remove_worktrees=not a.keep_worktrees,
                force_dirty_worktrees=a.force_dirty_worktrees,
            )
        elif a.cmd == 'next-cycle':
            res = start_next_cycle(
                a.previous_manifest, a.next_manifest, a.cycle_id, a.promotion_id, a.branch,
                repo_root=a.repo, worktree_path=a.worktree, execute_git=a.execute_git,
                description=a.description,
            )
        else:
            raise LifecycleError(f'UNKNOWN_CMD:{a.cmd}')
    except (LifecycleError, ValueError, OSError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('status') in ('INITIALIZED', 'REGISTERED', 'VERIFIED', 'PROMOTED', 'NEXT_CYCLE_READY') else 2


if __name__ == '__main__':
    sys.exit(main())
