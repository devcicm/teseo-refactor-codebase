#!/usr/bin/env python3
"""Teseo v2.5: run the integration gate under contract.

Executes ONLY the commands the coordinator declared in RUN-CONTRACT.json —
literal argv, never discovered from the repository — inside the authorized
worktree, with a mandatory timeout per command, while holding the ledger and
worktree locks (no one writes during the gate). Every result is recorded in the
mutation ledger, hash-chained: exit codes and output hashes are evidence, not a
claim. On any failure the verified baseline does not move; advancing it is the
coordinator's decision after PASS, never this tool's.

NOT an OS sandbox: a build does what a build does. This guarantees which
commands run, where, with which timeout — and the evidence chain. Commands run
with the caller's environment; isolation must come from the coordinator's own
setup (for example a container named in the argv).
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
sys.path.insert(0, str(Path(__file__).resolve().parent))
from git_guard import check_contract, Blocked
from path_policy import components, is_link_or_junction, Denied
import sandbox_check
from teseo_runner import (acquire_lock, acquire_worktree_lock, append_ledger, load_contract,
                          now, read_ledger)

MAX_LOG = 1_000_000  # bytes kept per command output; the full output is hashed
COMMAND_TIMEOUT = (1, 3600)
GATE_NAME = re.compile(r'^[A-Za-z0-9._-]+$')


def load_gate(c):
    """Validate the gate section of the contract: literal argv, unique names, bounded timeouts."""
    gate = c.get('gate')
    if not isinstance(gate, dict):
        raise Blocked('MISSING_GATE_SECTION')
    commands = gate.get('commands')
    if not isinstance(commands, list) or not commands:
        raise Blocked('EMPTY_GATE')
    require_sandbox = gate.get('requireSandbox', False)
    if not isinstance(require_sandbox, bool):
        raise Blocked('BAD_REQUIRE_SANDBOX')
    names = set()
    validated = []
    for command in commands:
        if not isinstance(command, dict):
            raise Blocked('BAD_GATE_COMMAND')
        name = command.get('name')
        argv = command.get('argv')
        timeout = command.get('timeout')
        cwd = command.get('cwd', '.')
        if not isinstance(name, str) or not GATE_NAME.fullmatch(name) or name in names:
            raise Blocked('BAD_GATE_NAME')
        names.add(name)
        if (not isinstance(argv, list) or not argv
                or any(not isinstance(arg, str) or not arg for arg in argv)):
            raise Blocked('BAD_GATE_ARGV')
        if require_sandbox:
            sb = sandbox_check.verify_argv(argv)
            if sb['status'] != 'VERIFIED':
                raise Blocked('GATE_SANDBOX_REQUIRED:' + name + ':' + ','.join(sb['problems']))
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not COMMAND_TIMEOUT[0] <= timeout <= COMMAND_TIMEOUT[1]:
            raise Blocked('BAD_GATE_TIMEOUT')
        if cwd != '.':
            try:
                components(cwd)  # canonical relative path: no '..', no '.git', no backslashes
            except Denied as exc:
                raise Blocked(f'BAD_GATE_CWD: {exc}') from exc
        validated.append({'name': name, 'argv': argv, 'timeout': timeout, 'cwd': cwd})
    return validated


def gate_path(worktree, cwd):
    """The directory a command runs in: the worktree itself or a confined canonical subpath.

    Refuses symlinks/junctions on any component and verifies the resolved path
    stays inside worktree so a committed symlink cannot escape the repo.
    """
    wt_resolved = Path(worktree).resolve()
    if is_link_or_junction(Path(worktree)):
        raise Blocked('GATE_WORKTREE_SYMLINK')
    if cwd == '.':
        return wt_resolved
    current = wt_resolved
    for part in components(cwd):
        current = current / part
        if is_link_or_junction(current):
            raise Blocked(f'GATE_CWD_SYMLINK: {cwd}')
    resolved = current.resolve()
    if resolved != wt_resolved and not resolved.is_relative_to(wt_resolved):
        raise Blocked(f'GATE_CWD_OUTSIDE_WORKTREE: {cwd}')
    return resolved


def run(contract_path, plan_only=False):
    c = load_contract(contract_path)
    if 'GATE' not in c.get('authorizedOperations', []):
        raise Blocked('OPERATION_NOT_AUTHORIZED')
    commands = load_gate(c)
    worktree = Path(c['repository']['refactorWorktree'])
    if plan_only:
        # Parity with run: verify preflight identity and confined cwds without executing.
        check_contract(c, 'preflight')
        for command in commands:
            directory = gate_path(worktree, command['cwd'])
            if not directory.is_dir():
                raise Blocked(f"GATE_CWD_MISSING: {command['cwd']}")
        return {'status': 'PLAN', 'worktree': c['repository']['refactorWorktree'], 'commands': commands}
    state = Path(c['stateDir']).resolve()
    lock_fd = acquire_lock(state)
    gate_fd = None
    try:
        # The gate is the integration moment: exclusive. Writers wait up to
        # LOCK_TIMEOUT and then get BLOCKED; nobody compiles over a moving tree.
        gate_fd = acquire_worktree_lock(c['repository']['gitDir'])
        check_contract(c, 'preflight')
        ledger_rows, _, head = read_ledger(state)
        gate_seq = sum(1 for r in ledger_rows if r.get('op') == 'GATE') + 1
        results = []
        for number, command in enumerate(commands, 1):
            started = time.monotonic()
            entry = {'name': command['name'], 'argv': command['argv']}
            try:
                directory = gate_path(worktree, command['cwd'])
            except Blocked as exc:
                entry.update(result='BLOCKED', reason=str(exc))
                results.append(entry)
                continue
            if not directory.is_dir():
                entry.update(result='BLOCKED', reason='GATE_CWD_MISSING')
                results.append(entry)
                continue
            try:
                process = subprocess.run(command['argv'], cwd=str(directory), capture_output=True,
                                         timeout=command['timeout'])
                duration = round(time.monotonic() - started, 3)
                output = (process.stdout or b'') + (process.stderr or b'')
                digest = hashlib.sha256(output).hexdigest()
                log = state / f"gate-r{gate_seq:03d}-{number:02d}-{command['name']}.log"
                descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    os.write(descriptor, output[:MAX_LOG])
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
                entry.update(result='PASS' if process.returncode == 0 else 'FAIL',
                             exit=process.returncode, duration=duration,
                             log=log.name, sha256=digest, bytes=len(output))
            except subprocess.TimeoutExpired:
                entry.update(result='BLOCKED', reason=f'GATE_TIMEOUT after {command["timeout"]}s')
            except OSError as exc:
                entry.update(result='BLOCKED', reason=f'GATE_EXEC_ERROR: {exc}')
            results.append(entry)
        postflight_error = None
        try:
            check_contract(c, 'postflight')
        except Blocked as exc:
            postflight_error = str(exc)
        overall = ('BLOCKED' if postflight_error or any(r['result'] == 'BLOCKED' for r in results)
                   else 'FAIL' if any(r['result'] == 'FAIL' for r in results) else 'PASS')
        ledger_entry = {'runId': c['runId'], 'stepId': 'GATE', 'op': 'GATE',
                        'result': overall,
                        'commands': [{'name': r['name'], 'result': r['result'],
                                      'exit': r.get('exit'), 'duration': r.get('duration'),
                                      'log': r.get('log'), 'sha256': r.get('sha256')}
                                     for r in results],
                        'baselineCommit': c['repository'].get('baselineCommit'),
                        'lastVerifiedCommit': c['repository'].get('lastVerifiedCommit'),
                        'timestamp': now()}
        if postflight_error:
            ledger_entry['postflightError'] = postflight_error
        head = append_ledger(state, ledger_entry, head)
        response = {'status': overall, 'commands': results, 'ledgerHead': head,
                    'baseline': c['repository'].get('baselineCommit'),
                    'note': 'the baseline never moves here: advancing it is the coordinator decision after PASS'}
        if postflight_error:
            response['postflightError'] = postflight_error
        return response
    finally:
        if gate_fd is not None:
            os.close(gate_fd)
        os.close(lock_fd)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('operation', choices=['run', 'plan'], help='plan: print what would run and exit')
    ap.add_argument('--contract', required=True)
    a = ap.parse_args()
    try:
        result = run(a.contract, plan_only=a.operation == 'plan')
    except (Blocked, Denied, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError,
            RecursionError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result['status'] in ('PASS', 'PLAN') else 1


if __name__ == '__main__':
    sys.exit(main())
