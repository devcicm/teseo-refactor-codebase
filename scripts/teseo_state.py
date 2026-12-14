#!/usr/bin/env python3
"""Teseo v2.5: validated state, trace, inventory and contract manager.

Companion writer to the read-only validator scripts/process_trace.py.
Every mutation validates the resulting record against process_trace before
touching disk, chains TRACE-LEDGER.jsonl with the canonical row_digest, and
uses real UTC timestamps. Separation of duties is preserved: generic event
recording rejects role='evaluator' and EVAL_VERDICT; verdicts must go through
record-verdict referencing an external evaluator file outside stateDir and
the worktree.

Not an OS sandbox: trust still depends on keeping stateDir and evaluatorDir
controlled by separate principals outside the editable worktree. On non-POSIX
hosts (Windows), POSIX flock/chmod confinement is unavailable and declared in
every output under 'confinement'.
"""
from __future__ import annotations
import argparse
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from git_guard import identity as git_identity, TRUSTED_GIT, Blocked as GuardBlocked  # noqa: E402
from path_policy import is_link_or_junction, CONFINEMENT  # noqa: E402
import process_trace as pt  # noqa: E402
from teseo_runner import (row_digest, read_ledger, acquire_lock, utc, Blocked)  # noqa: E402

try:
    import fcntl
except ImportError:
    fcntl = None

COMMIT_HEX = re.compile(r'^[a-f0-9]{40,64}$')
WIN_DRIVE = re.compile(r'^[A-Za-z]:[\\/]')
WSL_MOUNT = re.compile(r'^/mnt/[a-zA-Z]/')
MODES = {'brownfield', 'greenfield'}
WRITABLE_EVENTS = ('SPAN_START', 'SPAN_END', 'GATE_RESULT', 'REHYDRATE', 'INCIDENT', 'OPER')
WRITABLE_ROLES = ('coordinator', 'executor')
DEFAULT_CATALOG = Path(__file__).resolve().parents[1] / 'references' / 'cataloga-problemas.json'
MIRROR_FIXED = (
    'RUN-CONTRACT.json',
    'RUN-STATE.json',
    'TRACE-LEDGER.jsonl',
    'INVENTARIO-PIEZAS.jsonl',
    'ledger.jsonl',
    'DISCOVER.json',
    'ENVIRONMENT.json',
)
STATE_CONFINEMENT = 'POSIX_LOCK_DIRFD' if (os.name == 'posix' and fcntl is not None) else CONFINEMENT
DEFAULT_BRIEF_MAX_BYTES = 8192
MIN_BRIEF_BYTES = 512
MAX_BRIEF_BYTES = 65536
DEFAULT_CHECKPOINT_EVENTS = 100
MAX_MEMORY_SUMMARY_CHARS = 240
DOMAIN_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,47}$')


class StateError(ValueError):
    pass


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _encode_jsonl_row(row: dict) -> bytes:
    return (json.dumps(row, sort_keys=True, separators=(',', ':'),
                       ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _check_host_path(raw: str, label: str) -> Path:
    """Validate that a path belongs to the active OS and is absolute (no cross-OS spoofing)."""
    if not isinstance(raw, str) or not raw.strip():
        raise StateError(f'INVALID_{label}')
    if os.name == 'nt' and (WSL_MOUNT.match(raw) or raw.startswith('/')):
        raise StateError(f'CROSS_OS_PATH_{label}')
    if os.name == 'posix' and (WIN_DRIVE.match(raw) or '\\' in raw):
        raise StateError(f'CROSS_OS_PATH_{label}')
    p = Path(raw)
    if not p.is_absolute():
        raise StateError(f'NON_ABSOLUTE_{label}')
    return p.resolve()


def _check_dir(path: Path, label: str = 'STATE_DIR') -> Path:
    if is_link_or_junction(path):
        raise StateError(f'{label}_SYMLINK')
    if not path.is_dir():
        raise StateError(f'{label}_MISSING')
    resolved = path.resolve()
    if os.name == 'posix' and (resolved.stat().st_mode & 0o022):
        raise StateError(f'{label}_UNSAFE_PERMISSIONS')
    return resolved


def _write_bytes_atomic(target: Path, data: bytes, mode: int = 0o600) -> None:
    if is_link_or_junction(target):
        raise StateError(f'TARGET_SYMLINK:{target.name}')
    parent = target.parent
    tmp = parent / ('.teseo-state-' + secrets.token_hex(12))
    try:
        if os.name == 'posix':
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
            with os.fdopen(fd, 'wb', closefd=True) as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
                os.fchmod(handle.fileno(), mode)
        else:
            with open(tmp, 'wb') as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _append_bytes(target: Path, data: bytes, mode: int = 0o600) -> None:
    if is_link_or_junction(target):
        raise StateError(f'TARGET_SYMLINK:{target.name}')
    if os.name == 'posix':
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, mode)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
    else:
        with open(target, 'ab') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())


@contextmanager
def _state_lock(state_dir: Path):
    if os.name != 'posix' or fcntl is None:
        yield
        return
    lock_path = state_dir / 'state.lock'
    if is_link_or_junction(lock_path):
        raise StateError('STATE_LOCK_SYMLINK')
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _next_timestamp(existing_rows: list[dict]) -> str:
    now = _utc_now()
    if existing_rows:
        last_ts = pt._timestamp(existing_rows[-1]['ts'])
        if now < last_ts:
            now = last_ts
    return now.isoformat()


def _load_existing_trace(state_dir: Path) -> tuple[Path, list[dict], str, str | None]:
    trace_path = state_dir / 'TRACE-LEDGER.jsonl'
    if is_link_or_junction(trace_path) or not trace_path.is_file():
        raise StateError('TRACE_MISSING')
    rows, warnings = pt.read_events(trace_path)
    if warnings:
        raise StateError('TRACE_HAS_WARNINGS:' + ','.join(warnings))
    if not rows:
        raise StateError('TRACE_EMPTY')
    existing = pt.validate_trace(rows)
    if existing['status'] == 'BLOCKED':
        raise StateError('EXISTING_TRACE_BLOCKED:' + ';'.join(existing['problems']))
    trace_id = rows[0].get('traceId')
    head = rows[-1].get('hash')
    if not isinstance(trace_id, str) or not trace_id or not isinstance(head, str):
        raise StateError('TRACE_ROOT_INVALID')
    return trace_path, rows, trace_id, head


def _known_worktree(state_dir: Path) -> Path | None:
    rs_path = state_dir / 'RUN-STATE.json'
    if rs_path.is_file() and not is_link_or_junction(rs_path):
        try:
            rs = pt.load_run_state(rs_path)
            wt = rs.get('worktree')
            if isinstance(wt, str) and wt.strip():
                return _check_host_path(wt, 'WORKTREE')
        except (StateError, ValueError, OSError):
            raise
    c_path = state_dir / 'RUN-CONTRACT.json'
    if c_path.is_file() and not is_link_or_junction(c_path):
        try:
            c = json.loads(c_path.read_text(encoding='utf-8'))
            wt = c.get('repository', {}).get('refactorWorktree') if isinstance(c, dict) else None
            if isinstance(wt, str) and wt.strip():
                return _check_host_path(wt, 'WORKTREE')
        except (StateError, ValueError, OSError):
            raise
    return None


def init_run(state_dir: Path, run_id: str, worktree: str, baseline: str,
             phase: str = '0G', mode: str = 'brownfield',
             last_verified: str | None = None, status: str = 'PLANNING') -> dict:
    if not isinstance(run_id, str) or not run_id.strip():
        raise StateError('INVALID_RUN_ID')
    if mode not in MODES:
        raise StateError('INVALID_MODE')
    wt_resolved = _check_host_path(worktree, 'WORKTREE')
    if not wt_resolved.is_dir():
        raise StateError('WORKTREE_MISSING')
    if not isinstance(baseline, str) or not COMMIT_HEX.fullmatch(baseline):
        raise StateError('INVALID_BASELINE_COMMIT')
    verified = last_verified or baseline
    if not isinstance(verified, str) or not COMMIT_HEX.fullmatch(verified):
        raise StateError('INVALID_LAST_VERIFIED_COMMIT')
    state = _check_dir(state_dir)
    if _overlaps(state, wt_resolved):
        raise StateError('STATE_OVERLAPS_WORKTREE')
    with _state_lock(state):
        trace_path = state / 'TRACE-LEDGER.jsonl'
        if trace_path.exists() and trace_path.stat().st_size > 0:
            raise StateError('RUN_ALREADY_INITIALIZED')
        ts = _utc_now().isoformat()
        root_row = {
            'ts': ts,
            'traceId': run_id,
            'spanId': run_id,
            'event': 'RUN_START',
            'span': 'RUN',
            'role': 'coordinator',
            'prev': None,
        }
        root_row['hash'] = row_digest(root_row)
        check_trace = pt.validate_trace([root_row])
        if check_trace['status'] == 'BLOCKED':
            raise StateError('INVALID_ROOT_EVENT:' + ';'.join(check_trace['problems']))
        run_state = {
            'version': pt.RUN_STATE_VERSION,
            'runId': run_id,
            'mode': mode,
            'phase': phase,
            'status': status,
            'baselineCommit': baseline,
            'lastVerifiedCommit': verified,
            'worktree': str(wt_resolved),
            'updatedAt': ts,
            'pending': [],
        }
        check_state = pt.validate_run_state(run_state, inventory_rows=[], trace_rows=[root_row])
        if check_state['status'] == 'BLOCKED':
            raise StateError('INVALID_RUN_STATE:' + ';'.join(check_state['problems']))
        _write_bytes_atomic(trace_path, _encode_jsonl_row(root_row))
        inv_path = state / 'INVENTARIO-PIEZAS.jsonl'
        if not inv_path.exists():
            _write_bytes_atomic(inv_path, b'')
        _write_bytes_atomic(
            state / 'RUN-STATE.json',
            (json.dumps(run_state, ensure_ascii=False, indent=2) + '\n').encode('utf-8'),
        )
        return {
            'status': 'INITIALIZED',
            'runId': run_id,
            'mode': mode,
            'stateDir': str(state),
            'traceHead': root_row['hash'],
            'confinement': STATE_CONFINEMENT,
        }


def record_event(state_dir: Path, event: str, span_id: str, role: str,
                 span: str | None = None, parent: str | None = None,
                 refs: dict | None = None, metrics: dict | None = None,
                 evidence: list[str] | None = None,
                 catalog_path: Path | None = None) -> dict:
    if event == 'EVAL_VERDICT' or role == 'evaluator':
        raise StateError('USE_RECORD_VERDICT_FOR_EVALUATOR')
    if event not in WRITABLE_EVENTS:
        raise StateError(f'UNSUPPORTED_EVENT:{event}')
    if role not in WRITABLE_ROLES:
        raise StateError(f'UNSUPPORTED_ROLE:{role}')
    if not isinstance(span_id, str) or not span_id.strip():
        raise StateError('MISSING_SPAN_ID')
    if catalog_path is None and event == 'INCIDENT' and DEFAULT_CATALOG.is_file():
        catalog_path = DEFAULT_CATALOG
    catalog = pt.load_catalog(catalog_path) if catalog_path else None
    state = _check_dir(state_dir)
    with _state_lock(state):
        trace_path, rows, trace_id, head = _load_existing_trace(state)
        row = {
            'ts': _next_timestamp(rows),
            'traceId': trace_id,
            'spanId': span_id,
            'event': event,
            'role': role,
            'prev': head,
        }
        if span is not None:
            row['span'] = span
        if parent is not None:
            row['parent'] = parent
        if refs is not None:
            row['refs'] = refs
        if metrics is not None:
            row['metrics'] = metrics
        if evidence:
            row['evidence'] = evidence
        row['hash'] = row_digest(row)
        validation = pt.validate_trace(rows + [row], catalog=catalog)
        if validation['status'] == 'BLOCKED':
            raise StateError('INVALID_TRACE_EVENT:' + ';'.join(validation['problems']))
        _append_bytes(trace_path, _encode_jsonl_row(row))
        return {
            'status': 'RECORDED',
            'event': event,
            'spanId': span_id,
            'traceHead': row['hash'],
            'events': len(rows) + 1,
            'warnings': validation['warnings'],
            'confinement': STATE_CONFINEMENT,
        }


def record_verdict(state_dir: Path, span_id: str, verdict: str, verdict_file: Path,
                   phase: str | None = None, parent: str | None = None,
                   worktree: str | None = None, evaluator_dir: Path | None = None,
                   evidence: list[str] | None = None) -> dict:
    if verdict not in pt.VERDICTS:
        raise StateError(f'BAD_VERDICT:{verdict}')
    if not isinstance(span_id, str) or not span_id.strip():
        raise StateError('MISSING_SPAN_ID')
    state = _check_dir(state_dir)
    # Always resolve the run's authoritative worktree from RUN-STATE.json so
    # omitting --worktree cannot allow forging a verdict file inside the repo.
    rs_wt = _known_worktree(state)
    if worktree is not None:
        wt_resolved = _check_host_path(worktree, 'WORKTREE')
        if rs_wt is not None and wt_resolved != rs_wt:
            raise StateError('WORKTREE_MISMATCH')
    else:
        if rs_wt is None:
            raise StateError('WORKTREE_REQUIRED')
        wt_resolved = rs_wt
    vf = Path(verdict_file)
    if is_link_or_junction(vf) or not vf.is_file():
        raise StateError('VERDICT_FILE_INVALID')
    vf_resolved = vf.resolve()
    if evaluator_dir is not None:
        eval_dir = _check_dir(Path(evaluator_dir), label='EVALUATOR_DIR')
        if not vf_resolved.is_relative_to(eval_dir):
            raise StateError('VERDICT_FILE_OUTSIDE_EVALUATOR_DIR')
        verdict_rel = vf_resolved.relative_to(eval_dir).as_posix()
    else:
        eval_dir = _check_dir(vf_resolved.parent, label='EVALUATOR_DIR')
        verdict_rel = vf_resolved.name
    if _overlaps(eval_dir, state) or vf_resolved.is_relative_to(state):
        raise StateError('VERDICT_FILE_OVERLAPS_STATE_DIR')
    if _overlaps(eval_dir, wt_resolved) or vf_resolved.is_relative_to(wt_resolved):
        raise StateError('VERDICT_FILE_OVERLAPS_WORKTREE')
    raw_verdict = vf_resolved.read_bytes()
    declared = pt._declared_verdict_in_file(raw_verdict)
    if declared is not None and declared != verdict:
        raise StateError('EVAL_VERDICT_CONTENT_MISMATCH')
    digest = hashlib.sha256(raw_verdict).hexdigest()
    refs: dict = {
        'verdict': verdict,
        'verdictFile': verdict_rel,
        'verdictSha256': digest,
    }
    if phase is not None:
        if not pt.PHASE.fullmatch(phase):
            raise StateError('BAD_PHASE')
        refs['phase'] = phase
    with _state_lock(state):
        trace_path, rows, trace_id, head = _load_existing_trace(state)
        row = {
            'ts': _next_timestamp(rows),
            'traceId': trace_id,
            'spanId': span_id,
            'event': 'EVAL_VERDICT',
            'role': 'evaluator',
            'refs': refs,
            'prev': head,
        }
        if parent is not None:
            row['parent'] = parent
        if evidence:
            row['evidence'] = evidence
        row['hash'] = row_digest(row)
        validation = pt.validate_trace(
            rows + [row],
            evaluator_dir=eval_dir,
            root=wt_resolved,
            trace_path=trace_path,
        )
        if validation['status'] == 'BLOCKED':
            raise StateError('INVALID_VERDICT:' + ';'.join(validation['problems']))
        _append_bytes(trace_path, _encode_jsonl_row(row))
        return {
            'status': 'VERDICT_RECORDED',
            'spanId': span_id,
            'verdict': verdict,
            'verdictFile': verdict_rel,
            'verdictSha256': digest,
            'evaluator_provenance': validation['evaluator_provenance'],
            'traceHead': row['hash'],
            'confinement': STATE_CONFINEMENT,
        }


def upsert_piece(state_dir: Path, piece_id: str, kind: str, piece_state: str, phase: str,
                 location_kind: str | None = None, location_ref: str | None = None,
                 evidence: list[str] | None = None, disposition: dict | None = None,
                 ledger: Path | None = None, root: Path | None = None) -> dict:
    state = _check_dir(state_dir)
    piece: dict = {
        'pieceId': piece_id,
        'kind': kind,
        'state': piece_state,
        'phase': phase,
    }
    if location_kind is not None or location_ref is not None:
        if not location_kind or location_ref is None:
            raise StateError('INCOMPLETE_LOCATION')
        ref_val: object = location_ref
        if location_kind == 'ledger':
            try:
                ref_val = int(location_ref)
            except ValueError as exc:
                raise StateError('BAD_LEDGER_REF') from exc
        piece['location'] = {'kind': location_kind, 'ref': ref_val}
    if evidence:
        piece['evidence'] = evidence
    if disposition is not None:
        piece['disposition'] = disposition
    with _state_lock(state):
        inv_path = state / 'INVENTARIO-PIEZAS.jsonl'
        rows: list[dict] = []
        if inv_path.exists() or is_link_or_junction(inv_path):
            if is_link_or_junction(inv_path):
                raise StateError('INVENTORY_SYMLINK')
            rows, inv_warnings = pt.read_events(inv_path)
            if inv_warnings:
                raise StateError('INVENTORY_HAS_WARNINGS:' + ','.join(inv_warnings))
        replaced = False
        updated = []
        for existing in rows:
            if isinstance(existing, dict) and existing.get('pieceId') == piece_id:
                old_kind = existing.get('kind')
                old_state = existing.get('state')
                if old_kind != kind:
                    raise StateError(f'PIECE_KIND_IMMUTABLE:{old_kind}->{kind}')
                if isinstance(old_state, str) and not pt.allowed_piece_transition(kind, old_state, piece_state):
                    raise StateError(f'INVALID_PIECE_TRANSITION:{kind}:{old_state}->{piece_state}')
                updated.append(piece)
                replaced = True
            else:
                updated.append(existing)
        if not replaced:
            updated.append(piece)
        validation = pt.validate_inventory(updated, ledger=ledger, root=root)
        if validation['status'] == 'BLOCKED':
            raise StateError('INVALID_INVENTORY:' + ';'.join(validation['problems']))
        payload = b''.join(_encode_jsonl_row(r) for r in updated)
        _write_bytes_atomic(inv_path, payload)
        return {
            'status': 'UPDATED' if replaced else 'ADDED',
            'pieceId': piece_id,
            'pieces': len(updated),
            'validation': validation['status'],
            'confinement': STATE_CONFINEMENT,
        }


def update_state(state_dir: Path, phase: str, status: str,
                 last_verified: str | None = None,
                 pending: list[dict] | None = None,
                 verdict: str | None = None,
                 verdict_due_at: str | None = None,
                 next_action: str | None = None,
                 mode: str | None = None) -> dict:
    state = _check_dir(state_dir)
    with _state_lock(state):
        rs_path = state / 'RUN-STATE.json'
        if is_link_or_junction(rs_path) or not rs_path.is_file():
            raise StateError('RUN_STATE_MISSING')
        current = pt.load_run_state(rs_path)
        old_status = current.get('status')
        if isinstance(old_status, str) and not pt.allowed_run_transition(old_status, status):
            raise StateError(f'INVALID_STATE_TRANSITION:{old_status}->{status}')
        updated = dict(current)
        updated['phase'] = phase
        updated['status'] = status
        updated['updatedAt'] = _utc_now().isoformat()
        if last_verified is not None:
            updated['lastVerifiedCommit'] = last_verified
        if pending is not None:
            updated['pending'] = pending
        if verdict is not None:
            if verdict not in pt.VERDICTS:
                raise StateError(f'BAD_VERDICT:{verdict}')
            updated['verdict'] = verdict
        if verdict_due_at is not None:
            updated['verdictDueAt'] = verdict_due_at
        if next_action is not None:
            updated['nextAction'] = next_action
        if mode is not None:
            if mode not in MODES:
                raise StateError('INVALID_MODE')
            updated['mode'] = mode
        inv_rows = None
        inv_path = state / 'INVENTARIO-PIEZAS.jsonl'
        if is_link_or_junction(inv_path):
            raise StateError('INVENTORY_SYMLINK')
        if inv_path.is_file():
            inv_rows, inv_warn = pt.read_events(inv_path)
            if inv_warn:
                raise StateError('INVENTORY_HAS_WARNINGS:' + ','.join(inv_warn))
        trace_rows = None
        trace_path = state / 'TRACE-LEDGER.jsonl'
        if is_link_or_junction(trace_path):
            raise StateError('TRACE_SYMLINK')
        if trace_path.is_file():
            trace_rows, tr_warn = pt.read_events(trace_path)
            if tr_warn:
                raise StateError('TRACE_HAS_WARNINGS:' + ','.join(tr_warn))
        elif status == 'CLOSED':
            raise StateError('TRACE_MISSING')
        validation = pt.validate_run_state(updated, inventory_rows=inv_rows, trace_rows=trace_rows)
        if validation['status'] == 'BLOCKED':
            raise StateError('INVALID_RUN_STATE:' + ';'.join(validation['problems']))
        _write_bytes_atomic(
            rs_path,
            (json.dumps(updated, ensure_ascii=False, indent=2) + '\n').encode('utf-8'),
        )
        return {
            'status': 'STATE_UPDATED',
            'runId': updated['runId'],
            'phase': updated['phase'],
            'runStatus': updated['status'],
            'validation': validation['status'],
            'warnings': validation['warnings'],
            'confinement': STATE_CONFINEMENT,
        }


def advance_contract(contract_path: Path, commit: str) -> dict:
    if not isinstance(commit, str) or not COMMIT_HEX.fullmatch(commit):
        raise StateError('INVALID_COMMIT')
    cp = Path(contract_path).absolute()
    if is_link_or_junction(cp) or not cp.is_file():
        raise StateError('CONTRACT_INVALID')
    if os.name == 'posix' and (cp.stat().st_mode & 0o022):
        raise StateError('UNSAFE_CONTRACT_PERMISSIONS')
    try:
        contract = json.loads(cp.read_text(encoding='utf-8'))
    except ValueError as exc:
        raise StateError('INVALID_CONTRACT_JSON') from exc
    if not isinstance(contract, dict) or contract.get('protocol') != 'teseo-v2.5':
        raise StateError('WRONG_CONTRACT_PROTOCOL')
    run_id = contract.get('runId')
    if not isinstance(run_id, str) or not run_id or contract.get('approved') is not True:
        raise StateError('UNAPPROVED_RUN')
    try:
        if utc(contract.get('expiresAt')) <= datetime.now(timezone.utc):
            raise StateError('EXPIRED_APPROVAL')
    except Blocked as exc:
        raise StateError(str(exc)) from exc
    repo = contract.get('repository')
    if not isinstance(repo, dict) or not isinstance(repo.get('refactorWorktree'), str):
        raise StateError('INVALID_REPOSITORY_IDENTITY')
    wt = _check_host_path(repo['refactorWorktree'], 'WORKTREE')
    state_raw = contract.get('stateDir')
    if not isinstance(state_raw, str) or not state_raw:
        raise StateError('MISSING_STATE_DIR')
    state = _check_dir(_check_host_path(state_raw, 'STATE_DIR'))
    if _overlaps(state, wt):
        raise StateError('STATE_OVERLAPS_WORKTREE')
    if cp.resolve().is_relative_to(wt):
        raise StateError('CONTRACT_INSIDE_WORKTREE')
    if os.name == 'posix' and TRUSTED_GIT and (wt / '.git').exists():
        try:
            actual = git_identity(wt)
        except GuardBlocked as exc:
            raise StateError(f'GIT_IDENTITY_FAILED:{exc}') from exc
        if actual.get('HEAD') != commit:
            raise StateError(f"HEAD_MISMATCH expected={commit!r} actual={actual.get('HEAD')!r}")
    lock_fd = None
    if os.name == 'posix' and fcntl is not None:
        lock_fd = acquire_lock(state)
    try:
        try:
            rows, warnings, head = read_ledger(state)
        except Blocked as exc:
            raise StateError(f'LEDGER_INVALID:{exc}') from exc
        if warnings:
            raise StateError('LEDGER_HAS_WARNINGS:' + ','.join(warnings))
        baseline = repo.get('baselineCommit')
        gate_indices = [
            i for i, r in enumerate(rows)
            if r.get('op') == 'GATE' and r.get('runId') == run_id
            and (baseline is None or r.get('baselineCommit') == baseline)
        ]
        if not gate_indices:
            raise StateError('GATE_PASS_REQUIRED')
        last_gate_idx = gate_indices[-1]
        last_gate = rows[last_gate_idx]
        if last_gate.get('result') != 'PASS':
            raise StateError('GATE_PASS_REQUIRED')
        # Refuse if any mutation occurred in this run after the passing gate.
        later_mutations = [
            r for r in rows[last_gate_idx + 1:]
            if r.get('runId') == run_id and r.get('op') in ('PREPARED', 'COMMITTED', 'RECOVER')
        ]
        if later_mutations:
            raise StateError('MUTATIONS_AFTER_GATE')
        gate_hash = last_gate.get('hash')
        if gate_hash and contract.get('lastGateHead') == gate_hash:
            raise StateError('GATE_ALREADY_CONSUMED')
        previous = repo.get('lastVerifiedCommit')
        contract['repository'] = {**repo, 'lastVerifiedCommit': commit}
        if gate_hash:
            contract['lastGateHead'] = gate_hash
        _write_bytes_atomic(
            cp,
            (json.dumps(contract, ensure_ascii=False, indent=2) + '\n').encode('utf-8'),
        )
        return {
            'status': 'CONTRACT_ADVANCED',
            'previousCommit': previous,
            'lastVerifiedCommit': commit,
            'gateHead': gate_hash or head,
            'confinement': STATE_CONFINEMENT,
        }
    finally:
        if lock_fd is not None:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)


def sync_mirror(state_dir: Path, mirror_dir: Path) -> dict:
    source = _check_dir(state_dir)
    mirror = Path(mirror_dir)
    if is_link_or_junction(mirror):
        raise StateError('MIRROR_SYMLINK')
    mirror_resolved = mirror.resolve()
    if _overlaps(mirror_resolved, source):
        raise StateError('MIRROR_OVERLAPS_STATE_DIR')
    wt = _known_worktree(source)
    if wt is not None and _overlaps(mirror_resolved, wt):
        raise StateError('MIRROR_OVERLAPS_WORKTREE')
    with _state_lock(source):
        candidates: list[Path] = []
        for name in MIRROR_FIXED:
            p = source / name
            if is_link_or_junction(p):
                raise StateError(f'SOURCE_FILE_SYMLINK:{name}')
            if p.is_file():
                candidates.append(p)
        for p in sorted(source.glob('gate-*.log')):
            if is_link_or_junction(p):
                raise StateError(f'SOURCE_FILE_SYMLINK:{p.name}')
            if p.is_file():
                candidates.append(p)
        mem_root = source / 'memory'
        if mem_root.exists():
            if is_link_or_junction(mem_root):
                raise StateError('MEMORY_SYMLINK:memory')
            if mem_root.is_dir():
                for p in sorted(mem_root.rglob('*')):
                    if is_link_or_junction(p):
                        raise StateError(f'SOURCE_FILE_SYMLINK:{p.relative_to(source).as_posix()}')
                    if p.is_file() and (p.name == 'NOTES.jsonl' or p.suffix == '.json'):
                        candidates.append(p)
        mirror.mkdir(parents=True, exist_ok=True)
        mirror_resolved = mirror.resolve()
        if is_link_or_junction(mirror_resolved):
            raise StateError('MIRROR_SYMLINK')
        copied = []
        active_rels = {p.relative_to(source).as_posix() for p in candidates}
        for src in candidates:
            rel_posix = src.relative_to(source).as_posix()
            data = src.read_bytes()
            expected = hashlib.sha256(data).hexdigest()
            dst = mirror_resolved / Path(rel_posix)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if is_link_or_junction(dst):
                raise StateError(f'MIRROR_TARGET_SYMLINK:{rel_posix}')
            _write_bytes_atomic(dst, data, mode=0o600)
            actual = hashlib.sha256(dst.read_bytes()).hexdigest()
            if actual != expected:
                raise StateError(f'MIRROR_HASH_MISMATCH:{rel_posix}')
            copied.append({'name': rel_posix, 'sha256': actual, 'bytes': len(data)})
        removed = []
        for stale_name in MIRROR_FIXED:
            if stale_name not in active_rels:
                stale = mirror_resolved / stale_name
                if stale.is_file() and not is_link_or_junction(stale):
                    stale.unlink()
                    removed.append(stale_name)
        for stale in sorted(mirror_resolved.glob('gate-*.log')):
            if stale.name not in active_rels and stale.is_file() and not is_link_or_junction(stale):
                stale.unlink()
                removed.append(stale.name)
        return {
            'status': 'SYNCED',
            'authoritative': False,
            'source': str(source),
            'mirror': str(mirror_resolved),
            'files': copied,
            'removed': removed,
            'confinement': STATE_CONFINEMENT,
        }


def _validate_domain(domain: str) -> str:
    if not isinstance(domain, str) or not DOMAIN_RE.fullmatch(domain):
        raise StateError('INVALID_DOMAIN_NAME')
    return domain


def _safe_subdir(base: Path, *parts: str, create: bool = False) -> Path:
    cur = base
    for part in parts:
        nxt = cur / part
        if is_link_or_junction(nxt):
            raise StateError(f'MEMORY_SYMLINK:{part}')
        if create:
            nxt.mkdir(exist_ok=True)
            if is_link_or_junction(nxt):
                raise StateError(f'MEMORY_SYMLINK:{part}')
        cur = nxt
    return cur


def checkpoint_trace(
    state_dir: Path,
    *,
    max_chain_events: int = DEFAULT_CHECKPOINT_EVENTS,
    affected_files: list[str] | None = None,
    domain: str | None = None,
    summary: str | None = None,
) -> dict:
    """Create a compact atomic cut-point reference for long traces without mutating TRACE-LEDGER.jsonl."""
    if isinstance(max_chain_events, bool) or not isinstance(max_chain_events, int) or max_chain_events < 1:
        raise StateError('INVALID_MAX_CHAIN_EVENTS')
    norm_domain = _validate_domain(domain) if domain is not None else None
    clean_files: list[str] = []
    if affected_files is not None:
        if not isinstance(affected_files, list):
            raise StateError('INVALID_AFFECTED_FILES')
        seen_f: set[str] = set()
        for f in affected_files:
            if not isinstance(f, str) or not f.strip():
                raise StateError('INVALID_AFFECTED_FILE_ENTRY')
            nf = f.strip().replace('\\', '/')
            if nf not in seen_f:
                seen_f.add(nf)
                clean_files.append(nf)
    clean_summary = ''
    if summary is not None:
        if not isinstance(summary, str):
            raise StateError('INVALID_SUMMARY')
        clean_summary = summary.strip()[:MAX_MEMORY_SUMMARY_CHARS]

    state = _check_dir(state_dir)
    with _state_lock(state):
        trace_path, rows, trace_id, head = _load_existing_trace(state)
        parts = ('memory', norm_domain, 'checkpoints') if norm_domain else ('memory', 'checkpoints')
        cp_dir = _safe_subdir(state, *parts, create=True)
        cp_id = f'CP-{len(rows):05d}-{head[:8]}'
        record = {
            'version': 'teseo-checkpoint-v1',
            'checkpointId': cp_id,
            'createdAt': _utc_now().isoformat(),
            'traceId': trace_id,
            'traceFile': trace_path.name,
            'cutIndex': len(rows),
            'cutHash': head,
            'exceededThreshold': len(rows) >= max_chain_events,
            'maxChainEvents': max_chain_events,
            'domain': norm_domain,
            'affectedFiles': clean_files,
            'summary': clean_summary,
        }
        payload = (json.dumps(record, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        cp_file = cp_dir / f'{cp_id}.json'
        latest_file = cp_dir / 'LATEST.json'
        _write_bytes_atomic(cp_file, payload)
        _write_bytes_atomic(latest_file, payload)
        return {
            'status': 'CHECKPOINTED',
            'checkpoint': record,
            'path': cp_file.relative_to(state).as_posix(),
            'confinement': STATE_CONFINEMENT,
        }


def record_domain_memory(
    state_dir: Path,
    domain: str,
    ref_id: str,
    target_file: str,
    summary: str,
    *,
    tags: list[str] | None = None,
    cut_hash: str | None = None,
) -> dict:
    """Append a compact reference note into stateDir/memory/<domain>/NOTES.jsonl."""
    norm_domain = _validate_domain(domain)
    if not isinstance(ref_id, str) or not ref_id.strip():
        raise StateError('INVALID_REF_ID')
    if not isinstance(target_file, str) or not target_file.strip():
        raise StateError('INVALID_TARGET_FILE')
    if not isinstance(summary, str) or not summary.strip():
        raise StateError('INVALID_SUMMARY')
    clean_tags: list[str] = []
    if tags is not None:
        if not isinstance(tags, list):
            raise StateError('INVALID_TAGS')
        for t in tags:
            if not isinstance(t, str) or not t.strip():
                raise StateError('INVALID_TAG_ENTRY')
            clean_tags.append(t.strip()[:48])
    if cut_hash is not None and (not isinstance(cut_hash, str) or not cut_hash.strip()):
        raise StateError('INVALID_CUT_HASH')

    state = _check_dir(state_dir)
    with _state_lock(state):
        dom_dir = _safe_subdir(state, 'memory', norm_domain, create=True)
        notes_path = dom_dir / 'NOTES.jsonl'
        if is_link_or_junction(notes_path):
            raise StateError('MEMORY_NOTES_SYMLINK')
        entry = {
            'ts': _utc_now().isoformat(),
            'domain': norm_domain,
            'refId': ref_id.strip(),
            'file': target_file.strip().replace('\\', '/'),
            'summary': summary.strip()[:MAX_MEMORY_SUMMARY_CHARS],
            'tags': sorted(set(clean_tags)),
            'cutHash': cut_hash.strip() if cut_hash else None,
        }
        entry['sha256'] = row_digest(entry)
        _append_bytes(notes_path, _encode_jsonl_row(entry))
        return {
            'status': 'RECORDED',
            'entry': entry,
            'path': notes_path.relative_to(state).as_posix(),
            'confinement': STATE_CONFINEMENT,
        }


def read_domain_memory(
    state_dir: Path,
    domain: str,
    *,
    max_bytes: int = DEFAULT_BRIEF_MAX_BYTES,
    max_entries: int = 20,
) -> dict:
    """Read strictly byte-bounded modular memory references for a single domain."""
    norm_domain = _validate_domain(domain)
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not MIN_BRIEF_BYTES <= max_bytes <= MAX_BRIEF_BYTES:
        raise StateError('INVALID_MAX_BYTES')
    if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 0:
        raise StateError('INVALID_MAX_ENTRIES')

    state = _check_dir(state_dir)
    with _state_lock(state):
        dom_dir = _safe_subdir(state, 'memory', norm_domain, create=False)
        notes_path = dom_dir / 'NOTES.jsonl'
        if is_link_or_junction(notes_path):
            raise StateError('MEMORY_NOTES_SYMLINK')

        all_entries: list[dict] = []
        problems: list[str] = []
        if notes_path.is_file():
            raw_rows, row_warnings = pt.read_events(notes_path)
            if row_warnings:
                problems.extend(f'NOTES_WARNING:{w}' for w in row_warnings)
            for idx, r in enumerate(raw_rows):
                if not isinstance(r, dict):
                    problems.append(f'NOTES_ROW_NOT_OBJECT:{idx}')
                    continue
                claimed_sha = r.get('sha256')
                body = {k: v for k, v in r.items() if k != 'sha256'}
                if not isinstance(claimed_sha, str) or claimed_sha != row_digest(body):
                    problems.append(f'NOTES_SHA256_MISMATCH:{idx}')
                    continue
                all_entries.append(r)

        latest_cp = None
        cp_dir = _safe_subdir(dom_dir, 'checkpoints', create=False)
        latest_cp_path = cp_dir / 'LATEST.json'
        if is_link_or_junction(latest_cp_path):
            raise StateError('MEMORY_CHECKPOINT_SYMLINK')
        if latest_cp_path.is_file():
            try:
                parsed_cp = json.loads(latest_cp_path.read_text(encoding='utf-8'))
                if isinstance(parsed_cp, dict) and parsed_cp.get('version') == 'teseo-checkpoint-v1':
                    af = parsed_cp.get('affectedFiles')
                    latest_cp = {
                        'checkpointId': parsed_cp.get('checkpointId'),
                        'cutIndex': parsed_cp.get('cutIndex'),
                        'cutHash': parsed_cp.get('cutHash'),
                        'affectedFiles': af[:20] if isinstance(af, list) else [],
                    }
                else:
                    problems.append('LATEST_CHECKPOINT_BAD_VERSION')
            except (ValueError, OSError):
                problems.append('LATEST_CHECKPOINT_CORRUPT')

        selected = deque(all_entries[-max_entries:] if max_entries > 0 else [])
        omitted = max(0, len(all_entries) - len(selected))
        truncated = omitted > 0
        mem_status = 'BLOCKED' if problems else 'VERIFIED'

        def _assemble(used: int, is_trunc: bool) -> dict:
            doc = {
                'status': mem_status,
                'domain': norm_domain,
                'notesFile': notes_path.relative_to(state).as_posix() if notes_path.is_file() else None,
                'totalEntries': len(all_entries),
                'latestCheckpoint': latest_cp,
                'entries': list(selected),
                'budget': {
                    'max_bytes': max_bytes,
                    'used_bytes': used,
                    'truncated': is_trunc,
                    'omitted': omitted,
                },
                'confinement': STATE_CONFINEMENT,
            }
            if problems:
                doc['problems'] = problems[:10]
            return doc

        def _size(doc: dict) -> int:
            return len(json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

        def _converged(is_trunc: bool) -> tuple[dict, int]:
            used = 0
            for _ in range(4):
                cand = _assemble(used, is_trunc)
                sz = _size(cand)
                if sz == used:
                    return cand, sz
                used = sz
            return _assemble(used, is_trunc), used

        while True:
            cand, sz = _converged(truncated)
            if sz <= max_bytes:
                return cand
            truncated = True
            if selected:
                selected.popleft()
                omitted += 1
            elif latest_cp is not None:
                latest_cp = None
            else:
                return cand


def _collect_memory_refs(state: Path, domain: str | None = None) -> dict | None:
    norm_domain = _validate_domain(domain) if domain is not None else None
    mem_root = state / 'memory'
    if is_link_or_junction(mem_root):
        raise StateError('MEMORY_SYMLINK:memory')
    if not mem_root.is_dir():
        return None
    domains: list[str] = []
    for child in sorted(mem_root.iterdir()):
        if child.name == 'checkpoints' or is_link_or_junction(child) or not child.is_dir():
            continue
        if DOMAIN_RE.fullmatch(child.name):
            domains.append(child.name)
    def _load_cp(path: Path) -> tuple[str, dict] | None:
        if is_link_or_junction(path):
            raise StateError('MEMORY_CHECKPOINT_SYMLINK')
        if not path.is_file():
            return None
        try:
            cp_doc = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(cp_doc, dict) and cp_doc.get('version') == 'teseo-checkpoint-v1':
                af = cp_doc.get('affectedFiles')
                return (str(cp_doc.get('createdAt', '')), {
                    'checkpointId': cp_doc.get('checkpointId'),
                    'cutIndex': cp_doc.get('cutIndex'),
                    'cutHash': cp_doc.get('cutHash'),
                    'domain': cp_doc.get('domain'),
                    'affectedFiles': af[:10] if isinstance(af, list) else [],
                })
        except (ValueError, OSError):
            return None
        return None

    latest_cp = None
    if norm_domain:
        cp_dir = _safe_subdir(mem_root, norm_domain, 'checkpoints', create=False)
        loaded = _load_cp(cp_dir / 'LATEST.json')
        if loaded:
            latest_cp = loaded[1]
    else:
        candidates: list[tuple[str, dict]] = []
        root_cp = _load_cp(_safe_subdir(mem_root, 'checkpoints', create=False) / 'LATEST.json')
        if root_cp:
            candidates.append(root_cp)
        for dom in domains:
            dom_cp = _load_cp(_safe_subdir(mem_root, dom, 'checkpoints', create=False) / 'LATEST.json')
            if dom_cp:
                candidates.append(dom_cp)
        if candidates:
            candidates.sort(key=lambda item: item[0])
            latest_cp = candidates[-1][1]
    return {
        'domains': domains,
        'selectedDomain': norm_domain,
        'latestCheckpoint': latest_cp,
    }


def context_brief(state_dir: Path, max_bytes: int = DEFAULT_BRIEF_MAX_BYTES,
                  tail_events: int = 10, max_pieces: int = 20,
                  domain: str | None = None) -> dict:
    """Build a strictly byte-bounded rehydration summary so agents never overflow context budget.

    Reads authoritative artifacts from disk, validates chains/state, and returns only
    high-signal facts (RUN-STATE, counts, open pieces, open incidents, tail events).
    Full logs, closed pieces and raw ledgers stay on disk by reference.
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not MIN_BRIEF_BYTES <= max_bytes <= MAX_BRIEF_BYTES:
        raise StateError('INVALID_MAX_BYTES')
    if isinstance(tail_events, bool) or not isinstance(tail_events, int) or tail_events < 0:
        raise StateError('INVALID_TAIL_EVENTS')
    if isinstance(max_pieces, bool) or not isinstance(max_pieces, int) or max_pieces < 0:
        raise StateError('INVALID_MAX_PIECES')
    state = _check_dir(state_dir)
    rs_path = state / 'RUN-STATE.json'
    if is_link_or_junction(rs_path) or not rs_path.is_file():
        raise StateError('RUN_STATE_MISSING')
    run_state = pt.load_run_state(rs_path)
    trace_rows = None
    trace_head = None
    trace_path = state / 'TRACE-LEDGER.jsonl'
    if is_link_or_junction(trace_path):
        raise StateError('TRACE_SYMLINK')
    if trace_path.is_file():
        trace_rows, _ = pt.read_events(trace_path)
        if trace_rows and isinstance(trace_rows[-1], dict):
            trace_head = trace_rows[-1].get('hash')
    inv_rows = None
    inv_path = state / 'INVENTARIO-PIEZAS.jsonl'
    if is_link_or_junction(inv_path):
        raise StateError('INVENTORY_SYMLINK')
    if inv_path.is_file():
        inv_rows, _ = pt.read_events(inv_path)
    ledger_head = None
    ledger_count = 0
    if (state / 'ledger.jsonl').is_file():
        lrows, _, ledger_head = read_ledger(state)
        ledger_count = len(lrows)
    tr_val = pt.validate_trace(trace_rows) if trace_rows is not None else None
    inv_val = pt.validate_inventory(inv_rows, trace_rows=trace_rows) if inv_rows is not None else None
    rs_val = pt.validate_run_state(run_state, inventory_rows=inv_rows, trace_rows=trace_rows)
    statuses = [v['status'] for v in (tr_val, inv_val, rs_val) if v is not None]
    overall = 'BLOCKED' if 'BLOCKED' in statuses else 'PARTIAL' if 'PARTIAL' in statuses else 'VERIFIED'

    # Keep only non-closed pieces and unresolved incidents in context; closed items stay on disk.
    all_open_pieces = []
    pieces_by_state: dict[str, int] = {}
    for row in (inv_rows or []):
        if not isinstance(row, dict):
            continue
        st = str(row.get('state', 'UNKNOWN'))
        pieces_by_state[st] = pieces_by_state.get(st, 0) + 1
        if st not in pt.CLOSED_PIECE_STATES and not (row.get('kind') == 'BACKUP' and st == 'HELD'):
            all_open_pieces.append({
                'pieceId': row.get('pieceId'),
                'kind': row.get('kind'),
                'state': st,
                'phase': row.get('phase'),
            })
    all_open_incidents = []
    for row in (trace_rows or []):
        if isinstance(row, dict) and row.get('event') == 'INCIDENT' and isinstance(row.get('refs'), dict):
            ist = row['refs'].get('status')
            if ist in ('OPEN', 'MITIGATED'):
                all_open_incidents.append({
                    'spanId': row.get('spanId'),
                    'type': row['refs'].get('type'),
                    'status': ist,
                    'problem': str(row['refs'].get('problem', ''))[:160],
                })
    all_recent = [
        {'ts': r.get('ts'), 'event': r.get('event'), 'spanId': r.get('spanId'), 'role': r.get('role')}
        for r in (trace_rows or [])[-tail_events:] if tail_events > 0 and isinstance(r, dict)
    ]

    omitted = {
        'open_pieces': max(0, len(all_open_pieces) - max_pieces),
        'open_incidents': 0,
        'recent_events': max(0, len(trace_rows or []) - len(all_recent)),
    }
    open_pieces = all_open_pieces[:max_pieces]
    open_incidents = list(all_open_incidents)
    recent_events = deque(all_recent)
    truncated = omitted['open_pieces'] > 0 or omitted['recent_events'] > 0

    problems_list = (
        (tr_val['problems'] if tr_val else [])
        + (inv_val['problems'] if inv_val else [])
        + rs_val['problems']
    )[:10]
    warnings_list = (
        (tr_val['warnings'] if tr_val else [])
        + (inv_val['warnings'] if inv_val else [])
        + rs_val['warnings']
    )[:10]
    next_action = run_state.get('nextAction')
    memory_refs = _collect_memory_refs(state, domain=domain)

    def _assemble(used: int, is_trunc: bool) -> dict:
        doc = {
            'status': overall,
            'run': {
                'runId': run_state.get('runId'),
                'mode': run_state.get('mode'),
                'phase': run_state.get('phase'),
                'status': run_state.get('status'),
                'baselineCommit': run_state.get('baselineCommit'),
                'lastVerifiedCommit': run_state.get('lastVerifiedCommit'),
                'nextAction': next_action,
                'pendingCount': len(run_state.get('pending')) if isinstance(run_state.get('pending'), list) else 0,
            },
            'heads': {'traceHead': trace_head, 'ledgerHead': ledger_head, 'ledgerRows': ledger_count},
            'counts': {
                'traceEvents': len(trace_rows or []),
                'piecesTotal': len(inv_rows or []),
                'piecesByState': dict(sorted(pieces_by_state.items())),
                'openIncidents': len(all_open_incidents),
                'unusedManifest': inv_val.get('unused_manifest') if inv_val else None,
            },
            'open_pieces': open_pieces,
            'open_incidents': open_incidents,
            'recent_events': list(recent_events),
            'problems': problems_list,
            'warnings': warnings_list,
            'budget': {
                'max_bytes': max_bytes,
                'used_bytes': used,
                'truncated': is_trunc,
                'omitted': dict(omitted),
            },
            'confinement': STATE_CONFINEMENT,
        }
        if memory_refs is not None:
            doc['memory_refs'] = memory_refs
        return doc

    def _size(doc: dict) -> int:
        return len(json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

    def _converged(is_trunc: bool) -> tuple[dict, int]:
        used = 0
        for _ in range(4):
            cand = _assemble(used, is_trunc)
            sz = _size(cand)
            if sz == used:
                return cand, sz
            used = sz
        return _assemble(used, is_trunc), used

    # Enforce hard byte budget: shed recent_events -> open_pieces -> open_incidents -> warnings/problems/nextAction.
    while True:
        final_cand, final_sz = _converged(truncated)
        if final_sz <= max_bytes:
            return final_cand
        truncated = True
        if recent_events:
            recent_events.popleft()
            omitted['recent_events'] += 1
        elif open_pieces:
            open_pieces.pop()
            omitted['open_pieces'] += 1
        elif open_incidents:
            open_incidents.pop()
            omitted['open_incidents'] += 1
        elif warnings_list:
            warnings_list.pop()
        elif problems_list:
            problems_list.pop()
        elif next_action is not None:
            next_action = None
        elif memory_refs is not None:
            memory_refs = None
        else:
            # Hard budget fallback: compact skeleton so used_bytes strictly respects max_bytes
            compact = {
                'status': overall,
                'run': {
                    'runId': str(run_state.get('runId', ''))[:64],
                    'phase': run_state.get('phase'),
                    'status': run_state.get('status'),
                },
                'heads': {'traceHead': trace_head[:16] if isinstance(trace_head, str) else None},
                'budget': {
                    'max_bytes': max_bytes,
                    'used_bytes': 0,
                    'truncated': True,
                    'omitted': dict(omitted),
                },
                'confinement': STATE_CONFINEMENT,
            }
            for _ in range(4):
                sz = _size(compact)
                if compact['budget']['used_bytes'] == sz:
                    break
                compact['budget']['used_bytes'] = sz
            return compact


def _parse_json_arg(raw: str | None, expected_type: type, label: str):
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise StateError(f'INVALID_JSON_{label}') from exc
    if not isinstance(parsed, expected_type):
        raise StateError(f'INVALID_TYPE_{label}')
    return parsed


def _load_json_file_arg(path: Path | None, expected_type: type, label: str):
    if path is None:
        return None
    p = Path(path)
    if is_link_or_junction(p) or not p.is_file():
        raise StateError(f'INVALID_FILE_{label}')
    return _parse_json_arg(p.read_text(encoding='utf-8-sig'), expected_type, label)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_init = sub.add_parser('init-run', help='initialize TRACE-LEDGER, INVENTARIO-PIEZAS and RUN-STATE')
    p_init.add_argument('--state-dir', required=True, type=Path)
    p_init.add_argument('--run-id', required=True)
    p_init.add_argument('--worktree', required=True)
    p_init.add_argument('--baseline', required=True)
    p_init.add_argument('--phase', default='0G')
    p_init.add_argument('--mode', default='brownfield', choices=sorted(MODES))
    p_init.add_argument('--last-verified')
    p_init.add_argument('--status', default='PLANNING', choices=sorted(pt.RUN_STATE_TRANSITIONS))

    p_ev = sub.add_parser('event', help='append one validated, hash-chained event to TRACE-LEDGER.jsonl')
    p_ev.add_argument('--state-dir', required=True, type=Path)
    p_ev.add_argument('--event', required=True)
    p_ev.add_argument('--span-id', required=True)
    p_ev.add_argument('--role', required=True)
    p_ev.add_argument('--span')
    p_ev.add_argument('--parent')
    p_ev.add_argument('--refs-json')
    p_ev.add_argument('--refs-file', type=Path, help='UTF-8 JSON file for refs (PowerShell-safe alternative to --refs-json)')
    p_ev.add_argument('--metrics-json')
    p_ev.add_argument('--metrics-file', type=Path, help='UTF-8 JSON file for metrics (PowerShell-safe alternative to --metrics-json)')
    p_ev.add_argument('--evidence', action='append')
    p_ev.add_argument('--catalog', type=Path)

    p_ver = sub.add_parser('record-verdict', help='record EVAL_VERDICT bound to an external evaluator file SHA-256')
    p_ver.add_argument('--state-dir', required=True, type=Path)
    p_ver.add_argument('--span-id', required=True)
    p_ver.add_argument('--verdict', required=True, choices=sorted(pt.VERDICTS))
    p_ver.add_argument('--verdict-file', required=True, type=Path)
    p_ver.add_argument('--evaluator-dir', type=Path)
    p_ver.add_argument('--phase')
    p_ver.add_argument('--parent')
    p_ver.add_argument('--worktree')
    p_ver.add_argument('--evidence', action='append')

    p_piece = sub.add_parser('upsert-piece', help='insert or update one validated piece in INVENTARIO-PIEZAS.jsonl')
    p_piece.add_argument('--state-dir', required=True, type=Path)
    p_piece.add_argument('--piece-id', required=True)
    p_piece.add_argument('--kind', required=True)
    p_piece.add_argument('--state', required=True)
    p_piece.add_argument('--phase', required=True)
    p_piece.add_argument('--location-kind')
    p_piece.add_argument('--location-ref')
    p_piece.add_argument('--evidence', action='append')
    p_piece.add_argument('--disposition-json', help='mandatory for UNUSED pieces: {what, purpose, usedFor, whyObsolete, action}')
    p_piece.add_argument('--ledger', type=Path)
    p_piece.add_argument('--root', type=Path)

    p_st = sub.add_parser('update-state', help='validate and atomically update RUN-STATE.json')
    p_st.add_argument('--state-dir', required=True, type=Path)
    p_st.add_argument('--phase', required=True)
    p_st.add_argument('--status', required=True, choices=sorted(pt.RUN_STATE_TRANSITIONS))
    p_st.add_argument('--last-verified')
    p_st.add_argument('--pending-json')
    p_st.add_argument('--verdict')
    p_st.add_argument('--verdict-due-at')
    p_st.add_argument('--next-action')
    p_st.add_argument('--mode')

    p_adv = sub.add_parser('advance-contract', help='advance lastVerifiedCommit in RUN-CONTRACT.json after GATE PASS')
    p_adv.add_argument('--contract', required=True, type=Path)
    p_adv.add_argument('--commit', required=True)

    p_mir = sub.add_parser('sync-mirror', help='copy canonical evidence files to a read-only mirror and verify SHA-256')
    p_mir.add_argument('--state-dir', required=True, type=Path)
    p_mir.add_argument('--mirror-dir', required=True, type=Path)

    p_br = sub.add_parser('brief', help='emit a strictly byte-bounded rehydration summary for context-budget safety')
    p_br.add_argument('--state-dir', required=True, type=Path)
    p_br.add_argument('--max-bytes', type=int, default=DEFAULT_BRIEF_MAX_BYTES)
    p_br.add_argument('--tail-events', type=int, default=10)
    p_br.add_argument('--max-pieces', type=int, default=20)
    p_br.add_argument('--domain')

    p_cp = sub.add_parser('checkpoint', help='write an atomic cut-point reference for long traces')
    p_cp.add_argument('--state-dir', required=True, type=Path)
    p_cp.add_argument('--max-chain-events', type=int, default=DEFAULT_CHECKPOINT_EVENTS)
    p_cp.add_argument('--domain')
    p_cp.add_argument('--file', dest='files', action='append')
    p_cp.add_argument('--summary')

    p_ma = sub.add_parser('memory-add', help='append a compact domain-scoped reference note')
    p_ma.add_argument('--state-dir', required=True, type=Path)
    p_ma.add_argument('--domain', required=True)
    p_ma.add_argument('--ref-id', required=True)
    p_ma.add_argument('--file', required=True)
    p_ma.add_argument('--summary', required=True)
    p_ma.add_argument('--tag', dest='tags', action='append')
    p_ma.add_argument('--cut-hash')

    p_mr = sub.add_parser('memory-read', help='read byte-bounded modular memory for one domain')
    p_mr.add_argument('--state-dir', required=True, type=Path)
    p_mr.add_argument('--domain', required=True)
    p_mr.add_argument('--max-bytes', type=int, default=DEFAULT_BRIEF_MAX_BYTES)
    p_mr.add_argument('--max-entries', type=int, default=20)

    a = ap.parse_args(argv)
    try:
        if a.cmd == 'init-run':
            res = init_run(a.state_dir, a.run_id, a.worktree, a.baseline,
                           phase=a.phase, mode=a.mode,
                           last_verified=a.last_verified, status=a.status)
        elif a.cmd == 'event':
            if a.refs_json is not None and a.refs_file is not None:
                raise StateError('CONFLICTING_REFS_ARGS')
            if a.metrics_json is not None and a.metrics_file is not None:
                raise StateError('CONFLICTING_METRICS_ARGS')
            refs_val = (
                _load_json_file_arg(a.refs_file, dict, 'REFS')
                if a.refs_file is not None else _parse_json_arg(a.refs_json, dict, 'REFS')
            )
            metrics_val = (
                _load_json_file_arg(a.metrics_file, dict, 'METRICS')
                if a.metrics_file is not None else _parse_json_arg(a.metrics_json, dict, 'METRICS')
            )
            res = record_event(
                a.state_dir, a.event, a.span_id, a.role,
                span=a.span, parent=a.parent,
                refs=refs_val,
                metrics=metrics_val,
                evidence=a.evidence, catalog_path=a.catalog,
            )
        elif a.cmd == 'record-verdict':
            res = record_verdict(
                a.state_dir, a.span_id, a.verdict, a.verdict_file,
                phase=a.phase, parent=a.parent, worktree=a.worktree,
                evaluator_dir=a.evaluator_dir, evidence=a.evidence,
            )
        elif a.cmd == 'upsert-piece':
            res = upsert_piece(
                a.state_dir, a.piece_id, a.kind, a.state, a.phase,
                location_kind=a.location_kind, location_ref=a.location_ref,
                evidence=a.evidence,
                disposition=_parse_json_arg(a.disposition_json, dict, 'DISPOSITION'),
                ledger=a.ledger, root=a.root,
            )
        elif a.cmd == 'update-state':
            res = update_state(
                a.state_dir, a.phase, a.status,
                last_verified=a.last_verified,
                pending=_parse_json_arg(a.pending_json, list, 'PENDING'),
                verdict=a.verdict, verdict_due_at=a.verdict_due_at,
                next_action=a.next_action, mode=a.mode,
            )
        elif a.cmd == 'advance-contract':
            res = advance_contract(a.contract, a.commit)
        elif a.cmd == 'sync-mirror':
            res = sync_mirror(a.state_dir, a.mirror_dir)
        elif a.cmd == 'brief':
            res = context_brief(a.state_dir, max_bytes=a.max_bytes,
                                tail_events=a.tail_events, max_pieces=a.max_pieces,
                                domain=a.domain)
        elif a.cmd == 'checkpoint':
            res = checkpoint_trace(a.state_dir, max_chain_events=a.max_chain_events,
                                   affected_files=a.files, domain=a.domain, summary=a.summary)
        elif a.cmd == 'memory-add':
            res = record_domain_memory(a.state_dir, a.domain, a.ref_id, a.file, a.summary,
                                       tags=a.tags, cut_hash=a.cut_hash)
        elif a.cmd == 'memory-read':
            res = read_domain_memory(a.state_dir, a.domain, max_bytes=a.max_bytes,
                                     max_entries=a.max_entries)
        else:
            raise StateError(f'UNKNOWN_CMD:{a.cmd}')
    except (StateError, pt.ContractError, Blocked, GuardBlocked, ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 2 if isinstance(res, dict) and res.get('status') == 'BLOCKED' else 0


if __name__ == '__main__':
    sys.exit(main())
