#!/usr/bin/env python3
"""Teseo v2.5: restricted single-file writer with identity checks and restore drill.

This is a controlled mutation primitive, NOT an OS sandbox. Its contract must
be issued outside the agent's editable directory by a trusted coordinator.
Reject if the agent can edit the contract, ledger or backups, or if multiple
uncoordinated processes can modify the worktree. No arbitrary shell execution.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time
sys.path.insert(0, str(Path(__file__).resolve().parent))
from git_guard import check_contract, Blocked
from path_policy import (authorized, open_parent_confined, open_or_create_parent_confined,
                         rmdir_empty_confined, Denied)

try:
    import fcntl
except ImportError:
    # Windows and other non-POSIX hosts: load_contract refuses explicitly
    # instead of letting the import fail.
    fcntl = None

MAX_CONTENT = 2_000_000                 # bytes per file, target and payload alike
MAX_CONTENT_CEILING = 64 * 1024 * 1024  # a contract may move the limit up to here, no further
DEFAULT_CREATE_MODE = 0o644             # default permission bits for an explicit CREATE step
LOCK_TIMEOUT = 30  # seconds; a stuck holder must surface, not hang the caller
BACKUP_NAME = re.compile(r'before-[0-9a-f]{32}')
DEPENDENCY = re.compile(r'[^/\s]+/[^/\s]+')   # runId/stepId, as recorded in the ledger


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utc(s):
    if not isinstance(s, str):
        raise Blocked('MISSING_EXPIRY')
    try:
        d = datetime.fromisoformat(s.replace('Z', '+00:00'))
        if d.tzinfo is None:
            raise ValueError('naive date')
        return d.astimezone(timezone.utc)
    except ValueError as e:
        raise Blocked('INVALID_EXPIRY') from e


def now():
    return datetime.now(timezone.utc).isoformat()


def load_contract(p):
    if os.name != 'posix' or fcntl is None or not hasattr(os, 'O_NOFOLLOW'):
        raise Blocked('UNSUPPORTED_PLATFORM: the runner needs a POSIX host')
    p = Path(p).absolute()
    if p.is_symlink():
        raise Blocked('CONTRACT_SYMLINK')
    try:
        c = json.loads(p.read_text(encoding='utf-8'))
    except ValueError as e:
        raise Blocked('INVALID_CONTRACT_JSON') from e
    # Every shape is validated before use: a malformed contract must be BLOCKED,
    # never a traceback ("contrato malformado -> BLOCKED").
    if not isinstance(c, dict):
        raise Blocked('INVALID_CONTRACT')
    if c.get('protocol') != 'teseo-v2.5':
        raise Blocked('WRONG_RUNNER_PROTOCOL')
    run_id = c.get('runId')
    if not isinstance(run_id, str) or not run_id or c.get('approved') is not True:
        raise Blocked('UNAPPROVED_RUN')
    if utc(c.get('expiresAt')) <= datetime.now(timezone.utc):
        raise Blocked('EXPIRED_APPROVAL')
    repo = c.get('repository')
    if not isinstance(repo, dict) or not isinstance(repo.get('refactorWorktree'), str) or not repo['refactorWorktree']:
        raise Blocked('INVALID_REPOSITORY_IDENTITY')
    scope = c.get('scope')
    if not isinstance(scope, dict) or not isinstance(scope.get('allowedPaths'), list):
        raise Blocked('INVALID_SCOPE')
    if not isinstance(c.get('authorizedOperations'), list):
        raise Blocked('OPERATION_NOT_AUTHORIZED')
    # Only the coordinator may approve a step; anything else is a wrong setting.
    if 'stepApproval' in c and c['stepApproval'] != 'coordinator':
        raise Blocked('INVALID_STEP_APPROVAL')
    if not isinstance(c.get('stateDir'), str) or not c['stateDir']:
        raise Blocked('MISSING_TRUSTED_STATE_DIR')
    # The coordinator sizes the limit to its project; the ceiling keeps a malformed
    # contract from turning the runner into an unbounded reader.
    limit = c.get('maxContentBytes', MAX_CONTENT)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CONTENT_CEILING:
        raise Blocked('INVALID_MAX_CONTENT')
    root = Path(repo['refactorWorktree']).resolve()
    state = Path(c['stateDir']).resolve()
    if state == root or state.is_relative_to(root):
        raise Blocked('STATE_INSIDE_MUTABLE_WORKTREE')
    if p == root or p.is_relative_to(root):
        raise Blocked('CONTRACT_INSIDE_MUTABLE_WORKTREE')
    if state == p.parent and p.name in ('ledger.jsonl', 'lock'):
        raise Blocked('STATE_CONFLICT')
    if not state.is_dir() or state.is_symlink():
        raise Blocked('MISSING_TRUSTED_STATE_DIR')
    # The tool cannot certify who controls these files; restrict ordinary
    # group/world writes, but real separation requires OS principals.
    for path in (p, state):
        if path.stat().st_mode & 0o022:
            raise Blocked('UNSAFE_CONTRACT_OR_STATE_PERMISSIONS')
    return c


def load_intent(path, run_id):
    try:
        intent = json.loads(Path(path).read_text(encoding='utf-8'))
    except ValueError as e:
        raise Blocked('INVALID_INTENT_JSON') from e
    if not isinstance(intent, dict):
        raise Blocked('INVALID_INTENT')
    step = intent.get('stepId')
    if intent.get('runId') != run_id or not isinstance(step, str) or not step:
        raise Blocked('INTENT_IDENTITY_MISMATCH')
    required = intent.get('dependsOn', [])
    if not isinstance(required, list) or any(not isinstance(x, str) or not DEPENDENCY.fullmatch(x) for x in required):
        raise Blocked('INVALID_DEPENDS_ON')
    return intent


def unmet_dependencies(ledger, required):
    """Predecessors the intent declares that this ledger does not show as active COMMITTED.

    A step that was later recovered (RECOVER) is no longer in effect and does
    not satisfy dependsOn.
    """
    committed = {(r.get('runId'), r.get('stepId')) for r in ledger if r.get('op') == 'COMMITTED'}
    recovered = {(r.get('runId'), r.get('stepId')) for r in ledger if r.get('op') == 'RECOVER'}
    active = committed - recovered
    return [item for item in required if tuple(item.split('/', 1)) not in active]


def read_regular(fd, name, limit=MAX_CONTENT):
    """Return (content, permission bits, uid, gid); content is None when absent."""
    try:
        f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return None, None, None, None
    try:
        s = os.fstat(f)
        if not stat.S_ISREG(s.st_mode) or s.st_size > limit:
            raise Blocked('INVALID_TARGET_FILE')
        chunks = []
        total = 0
        while True:
            data = os.read(f, 65536)
            if not data:
                break
            total += len(data)
            if total > limit:
                raise Blocked('OVERSIZED_TARGET')
            chunks.append(data)
        return b''.join(chunks), stat.S_IMODE(s.st_mode), s.st_uid, s.st_gid
    finally:
        os.close(f)


def write_atomic(fd, name, data, mode=None, owner=None):
    """Replace the leaf through a fsynced temporary inside the pinned directory.

    mode/owner come from the replaced file: a refactor must not turn an
    executable into a private 0600 file, and RECOVER must give the original
    metadata back. Extended attributes and ACLs are NOT carried over.
    """
    tmp = '.teseo-' + secrets.token_hex(16)
    f = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(f, 'wb', closefd=True) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if owner is not None:
                try:
                    # Before fchmod: chown may drop set-id bits.
                    os.fchown(stream.fileno(), owner[0], owner[1])
                except OSError:
                    pass  # Not our group, or unprivileged: keep our own ids.
            if mode is not None:
                os.fchmod(stream.fileno(), mode)
        # Leaf symlink replacement is not followed; parent's fd is pinned.
        os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=fd)
        except OSError:
            pass
        raise


def check_fs_mode_support(fd, mode):
    """Probe whether this filesystem honors POSIX permission bits before writing PREPARED.

    On filesystems without POSIX metadata (such as WSL drvfs without 'metadata'
    or FAT/CIFS), fchmod either errors or is a silent no-op (leaving 0o777).
    Failing here prevents leaving an orphan created file and a stuck PREPARED row.
    """
    probe = '.teseo-probe-' + secrets.token_hex(12)
    pfd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        try:
            os.fchmod(pfd, mode)
            actual = stat.S_IMODE(os.fstat(pfd).st_mode)
        except OSError as exc:
            raise Blocked('FS_MODE_UNSUPPORTED') from exc
        if actual != mode:
            raise Blocked(f'FS_MODE_UNSUPPORTED expected={oct(mode)} actual={oct(actual)}')
    finally:
        os.close(pfd)
        try:
            os.unlink(probe, dir_fd=fd)
        except OSError:
            pass


def create_atomic(fd, name, data, mode=DEFAULT_CREATE_MODE):
    """Create a brand-new regular file inside the pinned directory without overwriting.

    Uses a fsynced temp file + os.link(O_EXCL semantics) where supported, and
    falls back to O_CREAT|O_EXCL|O_NOFOLLOW on filesystems without hard links.
    Never overwrites an existing file, never follows symlinks, and cleans up
    any partial leaf or temp file on failure.
    """
    try:
        os.lstat(name, dir_fd=fd)
    except FileNotFoundError:
        pass
    else:
        raise Blocked('TARGET_ALREADY_EXISTS')
    tmp = '.teseo-' + secrets.token_hex(16)
    f = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    created_direct = False
    try:
        with os.fdopen(f, 'wb', closefd=True) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.fchmod(stream.fileno(), mode)
                actual_mode = stat.S_IMODE(os.fstat(stream.fileno()).st_mode)
            except OSError as exc:
                raise Blocked('FS_MODE_UNSUPPORTED') from exc
            if actual_mode != mode:
                raise Blocked(f'FS_MODE_UNSUPPORTED expected={oct(mode)} actual={oct(actual_mode)}')
        try:
            os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
        except FileExistsError as exc:
            raise Blocked('TARGET_ALREADY_EXISTS') from exc
        except OSError as exc:
            unsupported = {errno.EPERM, errno.ENOTSUP, errno.EXDEV, errno.ENOSYS}
            if hasattr(errno, 'EOPNOTSUPP'):
                unsupported.add(errno.EOPNOTSUPP)
            if exc.errno not in unsupported:
                raise
            # Filesystems without hard links (e.g., drvfs/FAT/FUSE): O_CREAT|O_EXCL|O_NOFOLLOW
            # still refuses any pre-existing file or symlink atomically.
            try:
                direct = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 mode, dir_fd=fd)
            except FileExistsError as exists_exc:
                raise Blocked('TARGET_ALREADY_EXISTS') from exists_exc
            created_direct = True
            with os.fdopen(direct, 'wb', closefd=True) as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
                try:
                    os.fchmod(out.fileno(), mode)
                except OSError as mode_exc:
                    raise Blocked('FS_MODE_UNSUPPORTED') from mode_exc
            created_direct = False  # completed cleanly
        os.fsync(fd)
    except BaseException:
        if created_direct:
            try:
                os.unlink(name, dir_fd=fd)
            except OSError:
                pass
        raise
    finally:
        try:
            os.unlink(tmp, dir_fd=fd)
        except OSError:
            pass


def parse_create_mode(intent):
    """Validate optional permission bits for CREATE: owner-readable, no group/other write, no special bits."""
    if 'mode' not in intent or intent['mode'] is None:
        return DEFAULT_CREATE_MODE
    mode = intent['mode']
    if isinstance(mode, bool) or not isinstance(mode, int):
        raise Blocked('INVALID_CREATE_MODE')
    if mode & ~0o755 or not (mode & 0o400):
        raise Blocked('INVALID_CREATE_MODE')
    return mode


def row_digest(row):
    """SHA-256 of a row without its own hash: what the next row's prev points at.

    allow_nan=False: a NaN metric must fail here, at the write, instead of
    poisoning the chain with a float that no other JSON reader accepts."""
    body = {k: v for k, v in row.items() if k != 'hash'}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()


def encode_row(row):
    return (json.dumps(row, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')


def read_ledger(state):
    """Return (rows, warnings, head) after verifying the hash chain.

    Only the last line of a file that does not end in a newline can be torn
    (crash mid-append); it is trimmed and reported. Every row this runner writes
    carries the digest of the row before it, so a rewritten, removed or reordered
    line in the middle is LEDGER_TAMPERED or LEDGER_CHAIN_BROKEN. A truncated
    tail is NOT detectable here: checkpoint the returned head outside the ledger.
    """
    p = state / 'ledger.jsonl'
    if not p.exists():
        return [], [], None
    if p.is_symlink():
        raise Blocked('LEDGER_SYMLINK')
    raw = p.read_bytes()
    lines = raw.split(b'\n')
    rows = []
    warnings = []
    torn_at = None
    head = None
    unchained = 0
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            row = json.loads(line.decode('utf-8'))
        except ValueError as e:
            if index == len(lines) - 1 and not raw.endswith(b'\n'):
                torn_at = raw.rfind(b'\n') + 1
                warnings.append('LEDGER_TORN_TAIL_IGNORED')
                break
            raise Blocked('LEDGER_CORRUPT') from e
        if not isinstance(row, dict):
            raise Blocked('LEDGER_CORRUPT')
        if 'hash' not in row:
            # A row written before chaining existed; accepted only as a prefix.
            if head is not None:
                raise Blocked(f'LEDGER_CHAIN_BROKEN:{index}')
            unchained += 1
        else:
            if line + b'\n' != encode_row(row) or row.get('hash') != row_digest(row):
                raise Blocked(f'LEDGER_TAMPERED:{index}')
            if row.get('prev') != head:
                raise Blocked(f'LEDGER_CHAIN_BROKEN:{index}')
            head = row['hash']
        rows.append(row)
    if unchained:
        warnings.append(f'LEDGER_UNCHAINED_ROWS:{unchained}')
    if torn_at is not None:
        # Must be dropped now, under the caller's lock: a later append would
        # otherwise glue a valid row onto the broken line.
        fd = os.open(p, os.O_WRONLY | os.O_NOFOLLOW)
        try:
            os.ftruncate(fd, torn_at)
            os.fsync(fd)
        finally:
            os.close(fd)
    return rows, warnings, head


def append_ledger(state, row, prev=None):
    """Append one row chained to prev; return the new head of the ledger."""
    if prev is not None:
        row = {**row, 'prev': prev}
    row = {**row, 'hash': row_digest(row)}
    p = state / 'ledger.jsonl'
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, encode_row(row))
        os.fsync(fd)
    finally:
        os.close(fd)
    return row['hash']


def load_approvals(state, limit):
    """Rows of approvals.jsonl, issued by the coordinator. Empty when the file is absent.

    The file lives in stateDir, which the agent must not be able to write: that
    separation is what makes an approval mean anything.
    """
    p = state / 'approvals.jsonl'
    if not p.exists():
        return []
    if p.is_symlink():
        raise Blocked('APPROVALS_SYMLINK')
    st = p.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
        raise Blocked('INVALID_APPROVALS_FILE')
    if st.st_mode & 0o022:
        raise Blocked('UNSAFE_APPROVALS_PERMISSIONS')
    rows = []
    for line in p.read_bytes().split(b'\n'):
        if not line.strip():
            continue
        try:
            row = json.loads(line.decode('utf-8'))
        except ValueError as e:
            raise Blocked('APPROVALS_CORRUPT') from e
        if not isinstance(row, dict):
            raise Blocked('APPROVALS_CORRUPT')
        rows.append(row)
    return rows


def step_approved(approvals, run_id, step, target, after_hash, op='WRITE', mode=None):
    """True when the coordinator approved exactly this step: path, content hash, op and create mode."""
    for row in approvals:
        issued = (row.get('runId'), row.get('stepId'), row.get('target'), row.get('expectedAfterSha256'))
        if issued != (run_id, step, target, after_hash):
            continue
        if row.get('op') is not None and row.get('op') != op:
            continue
        if op == 'CREATE' and row.get('mode', DEFAULT_CREATE_MODE) != mode:
            continue
        expires = row.get('expiresAt')
        if expires is not None and utc(expires) <= datetime.now(timezone.utc):
            continue
        return True
    return False


def acquire_lock(state):
    """Take the ledger lock or fail with LOCK_TIMEOUT; never wait forever."""
    lock_fd = os.open(state / 'lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        lock_or_timeout(lock_fd, 'LOCK_TIMEOUT: another runner holds the ledger')
    except BaseException:
        os.close(lock_fd)
        raise
    return lock_fd


def acquire_worktree_lock(git_dir):
    """Bind the critical section to the worktree, not only to the ledger.

    The ledger lock lives in stateDir, so two coordinators with different
    stateDirs would not exclude each other: the later write silently replaced
    the earlier one and both ledgers said COMMITTED. An advisory lock on the
    worktree's own git directory is shared by every coordinator that targets
    this worktree, and leaves no file behind. The path comes from the contract:
    opening a directory read-only is harmless even when it is wrong; the
    preflight that follows is what rejects a mismatching git directory.
    """
    fd = os.open(git_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        lock_or_timeout(fd, 'WORKTREE_LOCK_TIMEOUT: another coordinator holds this worktree')
    except BaseException:
        os.close(fd)
        raise
    return fd


def lock_or_timeout(fd, message):
    deadline = time.monotonic() + LOCK_TIMEOUT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as e:
            # EACCES is what some network filesystems report for a held flock.
            if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                raise
            if time.monotonic() >= deadline:
                raise Blocked(message) from e
            time.sleep(0.1)


def recover_row(run_id, step, old, target, baseline, after, noop=False, removed=False):
    row = {'runId': run_id, 'stepId': step, 'op': 'RECOVER', 'target': target,
           'baselineCommit': baseline, 'expectedBefore': old['expectedBefore'],
           'expectedAfter': after, 'timestamp': now()}
    if old.get('created'):
        row['created'] = True
    if removed:
        row['removed'] = True
    if noop:
        row['noop'] = True
    return row


def run(contract_path, intent_path, content_path=None, recover=False, create=False):
    if recover and create:
        raise Blocked('CONFLICTING_OPERATIONS')
    c = load_contract(contract_path)
    intent = load_intent(intent_path, c['runId'])
    op = 'RECOVER' if recover else 'CREATE' if create else 'WRITE'
    if op not in c['authorizedOperations']:
        raise Blocked('OPERATION_NOT_AUTHORIZED')
    target = intent.get('target')
    try:
        authorized(target, c['scope']['allowedPaths'])
    except Denied as e:
        raise Blocked(str(e)) from e
    state = Path(c['stateDir']).resolve()
    baseline = c['repository'].get('baselineCommit')
    lock_fd = acquire_lock(state)
    worktree_fd = None
    try:
        # Two locks, two scopes: the ledger (stateDir) and the worktree itself, so
        # that coordinators with separate ledgers still exclude each other. Opening
        # a directory read-only is harmless even if the contract names a wrong one:
        # the preflight below rejects it.
        git_dir = c['repository'].get('gitDir')
        if not isinstance(git_dir, str) or not git_dir:
            raise Blocked('INVALID_REPOSITORY_IDENTITY')
        worktree_fd = acquire_worktree_lock(git_dir)
        # Identity and allowed paths are checked under both locks.
        # El guard valida explicitamente compatibilidad v2.4/v2.5.
        check_contract(c, 'preflight', target)
        ledger, warnings, head = read_ledger(state)
        run_id = c['runId']
        step = intent['stepId']
        required = intent.get('dependsOn', [])
        if not recover:
            # Order between agents that share a ledger: a step names the steps,
            # of any run, that must be COMMITTED before it may be written.
            pending = unmet_dependencies(ledger, required)
            if pending:
                raise Blocked('DEPENDENCY_NOT_MET:' + ','.join(pending))
        create_mode = None
        if create:
            if intent.get('expectedBeforeSha256') is not None:
                raise Blocked('CREATE_EXPECTS_NO_BEFORE')
            create_mode = parse_create_mode(intent)
        mine = [r for r in ledger if r.get('runId') == run_id and r.get('stepId') == step]
        previous = [r for r in mine if r.get('op') == 'PREPARED']
        committed = [r for r in mine if r.get('op') == 'COMMITTED']
        recovered = [r for r in mine if r.get('op') == 'RECOVER']
        if (committed or recovered) and not previous:
            raise Blocked('STEP_LEDGER_STATE_CORRUPT')
        old = {}
        owner = None
        if recover:
            if len(previous) != 1:
                raise Blocked('RECOVERY_STEP_NOT_FOUND_OR_AMBIGUOUS')
            old = previous[0]
            if not all(k in old for k in ('target', 'expectedBefore', 'expectedAfter', 'backupName')):
                raise Blocked('LEDGER_ROW_INCOMPLETE')
            if old['target'] != target:
                raise Blocked('RECOVERY_TARGET_MISMATCH')
            if recovered:
                return {'status': 'ALREADY_RECOVERED', 'stepId': step, 'ledgerHead': head}
        elif previous:
            # A recovered step is closed: the ledger says COMMITTED, but the file
            # is back at its before-image, so it must never report ALREADY_APPLIED.
            if recovered:
                raise Blocked('STEP_ALREADY_RECOVERED_NEW_STEP_REQUIRED')
            if not committed:
                raise Blocked('INTERRUPTED_STEP_REQUIRES_RECOVERY')
            if (len(previous) == 1 and len(committed) == 1
                    and bool(previous[0].get('created')) == bool(create)
                    and (not create or previous[0].get('mode') == create_mode)
                    and previous[0].get('expectedAfter') == intent.get('expectedAfterSha256')
                    and previous[0]['target'] == target):
                return {'status': 'ALREADY_APPLIED', 'stepId': step, 'ledgerHead': head}
            raise Blocked('DUPLICATE_STEP_DIFFERENT_INTENT')
        limit = c.get('maxContentBytes', MAX_CONTENT)
        approval = None
        if not recover and c.get('stepApproval') == 'coordinator':
            # The contract authorizes a scope and an expiry. This additionally binds
            # the coordinator to one step, one path, one content hash and create mode.
            if not step_approved(load_approvals(state, limit), run_id, step, target,
                                 intent.get('expectedAfterSha256'), op=op, mode=create_mode):
                raise Blocked('STEP_NOT_APPROVED')
            approval = 'coordinator'
        if create:
            if not content_path:
                raise Blocked('CONTENT_REQUIRED')
            payload = Path(content_path)
            if payload.is_symlink() or not payload.is_file() or payload.stat().st_size > limit:
                raise Blocked('INVALID_PAYLOAD')
            data = payload.read_bytes()
            if len(data) > limit or sha(data) != intent.get('expectedAfterSha256'):
                raise Blocked('PAYLOAD_HASH_MISMATCH')
        was_created = bool(old.get('created')) if recover else False
        worktree_root = Path(c['repository']['refactorWorktree'])
        created_dirs: list[str] = []
        try:
            if create:
                fd, name, created_dirs = open_or_create_parent_confined(worktree_root, target)
            else:
                fd, name = open_parent_confined(worktree_root, target)
        except FileNotFoundError as exc:
            if recover and was_created:
                # Parent directory was already gone: the created file does not exist.
                head = append_ledger(state, recover_row(run_id, step, old, target, baseline,
                                                        None, noop=True), head)
                result = {'status': 'ALREADY_AT_BASELINE', 'stepId': step, 'ledgerHead': head}
                if warnings:
                    result['warnings'] = warnings
                return result
            # Only reachable when the target and its directory are both gone.
            raise Blocked('TARGET_DIRECTORY_MISSING') from exc
        except Denied as exc:
            raise Blocked(str(exc)) from exc
        except OSError as exc:
            raise Blocked(f'PARENT_OPEN_FAILED: {exc}') from exc
        recreating = False
        removed = False
        create_prepared = False
        try:
            if create:
                try:
                    os.lstat(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
                else:
                    raise Blocked('TARGET_ALREADY_EXISTS')
                check_fs_mode_support(fd, create_mode)
                mode = create_mode
                expected = None
                backup_name = None
                prep_row = {'runId': run_id, 'stepId': step, 'op': 'PREPARED',
                            'created': True, 'target': target,
                            'expectedBefore': None,
                            'expectedAfter': sha(data), 'backupName': None,
                            'segment': c['scope'].get('segment'),
                            'dependsOn': required,
                            'mode': mode,
                            'baselineCommit': baseline, 'timestamp': now()}
                if created_dirs:
                    prep_row['createdDirs'] = created_dirs
                head = append_ledger(state, prep_row, head)
                create_prepared = True
                create_atomic(fd, name, data, mode)
                written, written_mode, _, _ = read_regular(fd, name, limit)
                if sha(written) != sha(data):
                    raise Blocked('POST_WRITE_MISMATCH')
                if mode is not None and written_mode != mode:
                    raise Blocked('POST_WRITE_MODE_MISMATCH')
            else:
                before, mode, uid, gid = read_regular(fd, name, limit)
                expected = old['expectedAfter'] if recover else intent.get('expectedBeforeSha256')
                actual = sha(before) if before is not None else None
                if recover and was_created:
                    if before is None:
                        # Crash between PREPARED and creation: file never appeared.
                        head = append_ledger(state, recover_row(run_id, step, old, target, baseline,
                                                                None, noop=True), head)
                        result = {'status': 'ALREADY_AT_BASELINE', 'stepId': step, 'ledgerHead': head}
                        if warnings:
                            result['warnings'] = warnings
                        return result
                    if actual != old['expectedAfter']:
                        raise Blocked('SOURCE_CONTENT_DRIFT')
                    os.unlink(name, dir_fd=fd)
                    os.fsync(fd)
                    removed = True
                    data = None
                    mode = old.get('mode')
                else:
                    if recover and actual == old['expectedBefore']:
                        # Crash between PREPARED and the replacement: the file was never
                        # changed. Close the step instead of leaving it interrupted forever.
                        head = append_ledger(state, recover_row(run_id, step, old, target, baseline,
                                                                old['expectedBefore'], noop=True), head)
                        result = {'status': 'ALREADY_AT_BASELINE', 'stepId': step, 'ledgerHead': head}
                        if warnings:
                            result['warnings'] = warnings
                        return result
                    # A deleted target is still a recovery case: this step replaced a file
                    # that existed. Its metadata comes from the ledger and is never guessed.
                    recreating = recover and before is None
                    if not recreating and expected != actual:
                        raise Blocked('SOURCE_CONTENT_DRIFT')
                    if recover:
                        if not BACKUP_NAME.fullmatch(str(old['backupName'])):
                            raise Blocked('INVALID_BACKUP_NAME')
                        back = state / old['backupName']
                        if back.is_symlink():
                            raise Blocked('BACKUP_SYMLINK')
                        data = back.read_bytes()
                        if sha(data) != old['expectedBefore']:
                            raise Blocked('CORRUPT_BACKUP')
                        mode = old.get('mode')
                        owner = (old.get('uid'), old.get('gid')) if 'uid' in old else None
                        if recreating and mode is None:
                            raise Blocked('RECOVERY_MODE_UNKNOWN')
                    else:
                        if not content_path:
                            raise Blocked('CONTENT_REQUIRED')
                        payload = Path(content_path)
                        if payload.is_symlink() or not payload.is_file() or payload.stat().st_size > limit:
                            raise Blocked('INVALID_PAYLOAD')
                        data = payload.read_bytes()
                        if len(data) > limit or sha(data) != intent.get('expectedAfterSha256'):
                            raise Blocked('PAYLOAD_HASH_MISMATCH')
                        if before is None:
                            raise Blocked('NEW_FILES_NOT_SUPPORTED')
                        owner = (uid, gid)
                        backup_name = 'before-' + secrets.token_hex(16)
                        bfd = os.open(state / backup_name,
                                      os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                        try:
                            with os.fdopen(bfd, 'wb') as stream:
                                stream.write(before)
                                stream.flush()
                                os.fsync(stream.fileno())
                        except BaseException:
                            # No PREPARED row points at this backup yet: do not leave an orphan.
                            try:
                                os.unlink(state / backup_name)
                            except OSError:
                                pass
                            raise
                        head = append_ledger(state, {'runId': run_id, 'stepId': step, 'op': 'PREPARED',
                                                     'target': target, 'expectedBefore': expected,
                                                     'expectedAfter': sha(data), 'backupName': backup_name,
                                                     'segment': c['scope'].get('segment'),
                                                     'dependsOn': required,
                                                     'mode': mode, 'uid': uid, 'gid': gid,
                                                     'baselineCommit': baseline, 'timestamp': now()}, head)
                    write_atomic(fd, name, data, mode, owner)
                    written, written_mode, _, _ = read_regular(fd, name, limit)
                    if sha(written) != sha(data):
                        raise Blocked('POST_WRITE_MISMATCH')
                    if mode is not None and written_mode != mode:
                        raise Blocked('POST_WRITE_MODE_MISMATCH')
        except BaseException:
            os.close(fd)
            if create and not create_prepared and created_dirs:
                rmdir_empty_confined(worktree_root, created_dirs)
            raise
        else:
            os.close(fd)
        if removed and old.get('createdDirs'):
            rmdir_empty_confined(worktree_root, old['createdDirs'])
        check_contract(c, 'postflight', target)
        if removed:
            row = recover_row(run_id, step, old, target, baseline, None, removed=True)
            row['segment'] = c['scope'].get('segment')
            row['mode'] = mode
        else:
            row = {'runId': run_id, 'stepId': step, 'op': 'RECOVER' if recover else 'COMMITTED',
                   'target': target, 'segment': c['scope'].get('segment'),
                   'baselineCommit': baseline, 'expectedBefore': expected, 'expectedAfter': sha(data),
                   'mode': mode, 'timestamp': now()}
            if create:
                row['created'] = True
                row['backupName'] = None
            elif not recover:
                row['backupName'] = backup_name
        head = append_ledger(state, row, head)
        result = {'status': 'RECOVERED' if recover else 'APPLIED', 'stepId': step,
                  'target': target, 'sha256': None if removed else sha(data), 'ledgerHead': head}
        if create:
            result['created'] = True
        if recreating:
            result['recreated'] = True
        if removed:
            result['removed'] = True
        if approval:
            result['approval'] = approval
        if warnings:
            result['warnings'] = warnings
        return result
    finally:
        if worktree_fd is not None:
            os.close(worktree_fd)  # releases the advisory lock on the git directory
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('operation', choices=['write', 'create', 'recover'])
    ap.add_argument('--contract', required=True)
    ap.add_argument('--intent', required=True)
    ap.add_argument('--content-file')
    args = ap.parse_args()
    try:
        result = run(args.contract, args.intent, args.content_file,
                     recover=(args.operation == 'recover'),
                     create=(args.operation == 'create'))
    except (Blocked, Denied, KeyError, ValueError, TypeError, AttributeError, OSError,
            subprocess.SubprocessError, RecursionError) as e:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(e)}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    sys.exit(main())
