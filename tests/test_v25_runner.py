"""Atomic write, idempotency and restore tests in disposable worktrees."""
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import teseo_runner as runner
from git_guard import Blocked, identity

# The runner needs POSIX primitives and the same fixed git binary as the guard.
POSIX_RUNNER = os.name == 'posix' and Path('/usr/bin/git').is_file()
SH_OLD = b'#!/bin/sh\necho hi\n'
SH_NEW = b'#!/bin/sh\necho bye\n'


def git(root, *args):
    return subprocess.run(['/usr/bin/git', '-C', str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def mode_of(path):
    return stat.S_IMODE(os.stat(path).st_mode)


@unittest.skipUnless(POSIX_RUNNER, 'teseo_runner needs POSIX and /usr/bin/git')
class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.orig = self.base / 'original'
        self.orig.mkdir()
        git(self.orig, 'init', '-q')
        git(self.orig, 'config', 'user.email', 'test@example.invalid')
        git(self.orig, 'config', 'user.name', 'Fixture')
        (self.orig / 'src').mkdir()
        (self.orig / 'src' / 'one.txt').write_text('before')
        (self.orig / 'src' / 'run.sh').write_bytes(SH_OLD)
        os.chmod(self.orig / 'src' / 'run.sh', 0o755)
        (self.orig / 'src' / 'ro.cfg').write_bytes(b'x=1\n')
        os.chmod(self.orig / 'src' / 'ro.cfg', 0o444)
        (self.orig / 'outside.txt').write_text('leave')
        git(self.orig, 'add', '.')
        git(self.orig, 'commit', '-qm', 'baseline')
        self.ref = self.base / 'refactor'
        git(self.orig, 'worktree', 'add', '-q', '-b', 'feat/teseo', str(self.ref))
        i = identity(self.ref)
        self.state = self.base / 'control'
        self.state.mkdir(mode=0o700)
        self.contract = {'protocol': 'teseo-v2.5', 'runId': 'RUN-TEST', 'approved': True,
                         'expiresAt': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                         'stateDir': str(self.state), 'authorizedOperations': ['WRITE', 'RECOVER'],
                         'repository': {'refactorWorktree': i['worktree'], 'gitDir': i['gitDir'],
                                        'gitCommonDir': i['gitCommonDir'], 'expectedBranch': i['branch'],
                                        'lastVerifiedCommit': i['HEAD'], 'baselineCommit': i['HEAD']},
                         'scope': {'segment': 'SEG-1', 'allowedPaths': ['src/*.txt', 'src/*.sh', 'src/*.cfg']}}
        self.contract_path = self.base / 'run.json'
        self.write_contract(self.contract)
        self.intent = self.base / 'intent.json'
        self.content = self.base / 'payload.txt'
        self.make_intent('src/one.txt')

    def write_contract(self, contract):
        self.contract_path.write_text(json.dumps(contract))
        self.contract_path.chmod(0o600)

    def patch_contract(self, **changes):
        self.write_contract({**self.contract, **changes})

    def make_intent(self, target, step='S1', before=b'before', after=b'after', depends=None):
        intent = {'runId': 'RUN-TEST', 'stepId': step, 'target': target,
                  'expectedBeforeSha256': runner.sha(before), 'expectedAfterSha256': runner.sha(after)}
        if depends is not None:
            intent['dependsOn'] = depends
        self.intent.write_text(json.dumps(intent))
        self.content.write_bytes(after)

    def write(self, recover=False):
        return runner.run(self.contract_path, self.intent, self.content, recover=recover)

    def ops(self):
        return [f"{row['stepId']}:{row['op']}" for row in runner.read_ledger(self.state)[0]]

    def assert_cli_blocked(self, operation):
        argv = ['teseo_runner.py', operation, '--contract', str(self.contract_path), '--intent', str(self.intent)]
        if operation == 'write':
            argv += ['--content-file', str(self.content)]
        err = io.StringIO()
        with mock.patch.object(sys, 'argv', argv), redirect_stderr(err):
            code = runner.main()
        self.assertEqual(code, 2, err.getvalue())
        self.assertEqual(json.loads(err.getvalue())['status'], 'BLOCKED', err.getvalue())

    def test_write_repeat_and_recover(self):
        self.assertEqual(self.write()['status'], 'APPLIED')
        self.assertEqual((self.ref / 'src' / 'one.txt').read_text(), 'after')
        self.assertEqual((self.orig / 'src' / 'one.txt').read_text(), 'before')
        self.assertEqual(self.write()['status'], 'ALREADY_APPLIED')
        self.assertEqual(self.write(recover=True)['status'], 'RECOVERED')
        self.assertEqual((self.ref / 'src' / 'one.txt').read_text(), 'before')
        self.assertEqual(self.write(recover=True)['status'], 'ALREADY_RECOVERED')

    def test_write_keeps_file_mode_and_recover_restores_it(self):
        # A refactor must not turn an executable into a private 0600 file, and
        # RECOVER must hand back the original metadata, not only the bytes.
        self.make_intent('src/run.sh', before=SH_OLD, after=SH_NEW)
        self.assertEqual(self.write()['status'], 'APPLIED')
        self.assertEqual((self.ref / 'src' / 'run.sh').read_bytes(), SH_NEW)
        self.assertEqual(mode_of(self.ref / 'src' / 'run.sh'), 0o755)
        self.assertEqual(git(self.ref, 'diff', '--summary'), '')
        self.assertEqual(runner.read_ledger(self.state)[0][0]['mode'], 0o755)
        self.assertEqual(self.write(recover=True)['status'], 'RECOVERED')
        self.assertEqual((self.ref / 'src' / 'run.sh').read_bytes(), SH_OLD)
        self.assertEqual(mode_of(self.ref / 'src' / 'run.sh'), 0o755)
        self.assertEqual(git(self.ref, 'diff', '--summary'), '')
        # Git tracks only the exec bit, so a read-only file reaches the worktree
        # as 0644; the bits the runner must keep are the ones actually on disk.
        os.chmod(self.ref / 'src' / 'ro.cfg', 0o444)
        self.make_intent('src/ro.cfg', step='S2', before=b'x=1\n', after=b'x=2\n')
        self.assertEqual(self.write()['status'], 'APPLIED')
        self.assertEqual(mode_of(self.ref / 'src' / 'ro.cfg'), 0o444)

    def test_reject_nested_path_overmatching_glob(self):
        (self.ref / 'src' / 'secret').mkdir()
        self.make_intent('src/secret/one.txt')
        with self.assertRaises(Blocked):
            self.write()

    def test_reject_modified_target(self):
        (self.ref / 'src' / 'one.txt').write_text('changed by stranger')
        with self.assertRaisesRegex(Blocked, 'SOURCE_CONTENT_DRIFT'):
            self.write()

    def test_reject_expired_approval(self):
        self.patch_contract(expiresAt='2020-01-01T00:00:00Z')
        with self.assertRaisesRegex(Blocked, 'EXPIRED_APPROVAL'):
            self.write()

    def test_reject_unexpected_head(self):
        self.patch_contract(repository={**self.contract['repository'], 'lastVerifiedCommit': '0' * 40})
        with self.assertRaisesRegex(Blocked, 'HEAD_DRIFT'):
            self.write()

    def test_recovery_rejects_unexpected_after_image(self):
        self.write()
        (self.ref / 'src' / 'one.txt').write_text('different')
        with self.assertRaisesRegex(Blocked, 'SOURCE_CONTENT_DRIFT'):
            self.write(recover=True)

    def test_crash_after_prepared_can_recover(self):
        before = b'before'
        after = b'after'
        back = 'before-' + 'f' * 32  # the only shape the runner accepts for a backup name
        (self.state / back).write_bytes(before)
        runner.append_ledger(self.state, {'runId': 'RUN-TEST', 'stepId': 'S1',
                                          'op': 'PREPARED', 'target': 'src/one.txt',
                                          'expectedBefore': runner.sha(before), 'expectedAfter': runner.sha(after),
                                          'backupName': back})
        (self.ref / 'src' / 'one.txt').write_bytes(after)
        with self.assertRaisesRegex(Blocked, 'INTERRUPTED_STEP_REQUIRES_RECOVERY'):
            self.write()
        self.assertEqual(self.write(recover=True)['status'], 'RECOVERED')
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), before)

    def test_reject_shared_control_in_mutable_tree(self):
        (self.ref / 'state').mkdir()
        self.patch_contract(stateDir=str(self.ref / 'state'))
        with self.assertRaisesRegex(Blocked, 'STATE_INSIDE_MUTABLE_WORKTREE'):
            self.write()

    def test_write_after_recover_is_rejected(self):
        # The ledger says COMMITTED but the file is back at its before-image:
        # answering ALREADY_APPLIED would report an apply that is not on disk.
        self.assertEqual(self.write()['status'], 'APPLIED')
        self.assertEqual(self.write(recover=True)['status'], 'RECOVERED')
        with self.assertRaisesRegex(Blocked, 'STEP_ALREADY_RECOVERED'):
            self.write()
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'before')
        self.assertEqual(self.write(recover=True)['status'], 'ALREADY_RECOVERED')
        # The same change can be applied again under a new step id.
        self.make_intent('src/one.txt', step='S2')
        self.assertEqual(self.write()['status'], 'APPLIED')
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'after')

    def test_interrupted_before_replace_closes_the_step(self):
        # PREPARED was recorded, the process died before the replacement: the
        # file is still at baseline. The step must close, not stay interrupted forever.
        (self.state / ('before-' + 'e' * 32)).write_bytes(b'before')
        runner.append_ledger(self.state, {'runId': 'RUN-TEST', 'stepId': 'S1',
                                          'op': 'PREPARED', 'target': 'src/one.txt',
                                          'expectedBefore': runner.sha(b'before'),
                                          'expectedAfter': runner.sha(b'after'),
                                          'backupName': 'before-' + 'e' * 32})
        with self.assertRaisesRegex(Blocked, 'INTERRUPTED_STEP_REQUIRES_RECOVERY'):
            self.write()
        self.assertEqual(self.write(recover=True)['status'], 'ALREADY_AT_BASELINE')
        with self.assertRaisesRegex(Blocked, 'STEP_ALREADY_RECOVERED'):
            self.write()
        self.assertEqual(self.write(recover=True)['status'], 'ALREADY_RECOVERED')
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'before')
        self.assertEqual(self.ops(), ['S1:PREPARED', 'S1:RECOVER'])

    def test_malformed_inputs_exit_as_blocked_json(self):
        # pruebas-adversariales: "contrato ausente o malformado -> BLOCKED".
        cases = {'repository is a list': {'repository': []}, 'scope is a list': {'scope': []},
                 'approved is the text "false"': {'approved': 'false'}, 'approved is 1': {'approved': 1},
                 'authorizedOperations is text': {'authorizedOperations': 'WRITE'},
                 'stateDir is absent': {'stateDir': None}, 'contract is a list': []}
        for label, contract in cases.items():
            with self.subTest(label):
                self.write_contract({**self.contract, **contract} if isinstance(contract, dict) else contract)
                self.assert_cli_blocked('write')
        self.write_contract(self.contract)
        self.intent.write_text('[]')
        with self.subTest('intent is a list'):
            self.assert_cli_blocked('write')
        self.intent.write_text('{not json')
        with self.subTest('intent is not JSON'):
            self.assert_cli_blocked('write')

    def test_authorization_requires_list_membership(self):
        self.assertEqual(self.write()['status'], 'APPLIED')
        # "UNAUTHORIZED_RECOVER" contains the word RECOVER: not an authorization.
        self.patch_contract(authorizedOperations='UNAUTHORIZED_RECOVER')
        with self.assertRaisesRegex(Blocked, 'OPERATION_NOT_AUTHORIZED'):
            self.write(recover=True)

    def test_torn_ledger_tail_is_dropped_and_reported(self):
        ledger = self.state / 'ledger.jsonl'
        torn = '{"runId": "RUN-TEST", "stepId": "S9", "op": "COMMITTED", "target": "src/o'
        ledger.write_text(torn)  # crash mid-append: no trailing newline
        result = self.write()
        self.assertEqual(result['status'], 'APPLIED')
        self.assertEqual(result['warnings'], ['LEDGER_TORN_TAIL_IGNORED'])
        self.assertEqual(self.ops(), ['S1:PREPARED', 'S1:COMMITTED'])  # nothing glued onto the torn line
        ledger.write_text(torn + '\n' + json.dumps({'runId': 'RUN-TEST', 'stepId': 'S8', 'op': 'RECOVER'}) + '\n')
        self.make_intent('src/one.txt', step='S2')
        with self.assertRaisesRegex(Blocked, 'LEDGER_CORRUPT'):
            self.write()

    def test_lock_timeout_is_blocked(self):
        (self.state / 'lock').touch()
        holder = subprocess.Popen(
            [sys.executable, '-c', 'import fcntl,sys,time;f=open(sys.argv[1],"a+");'
             'fcntl.flock(f,fcntl.LOCK_EX);print("held",flush=True);time.sleep(10)', str(self.state / 'lock')],
            stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), 'held')
            original = runner.LOCK_TIMEOUT
            runner.LOCK_TIMEOUT = 0.3
            try:
                with self.assertRaisesRegex(Blocked, 'LOCK_TIMEOUT'):
                    self.write()
            finally:
                runner.LOCK_TIMEOUT = original
        finally:
            holder.kill()
            holder.wait()

    def test_recover_recreates_a_deleted_target(self):
        # The step replaced a file that existed; if it is deleted afterwards, the
        # valid backup still restores it, bytes and mode alike.
        self.make_intent('src/run.sh', before=SH_OLD, after=SH_NEW)
        self.assertEqual(self.write()['status'], 'APPLIED')
        (self.ref / 'src' / 'run.sh').unlink()
        self.assertFalse((self.ref / 'src' / 'run.sh').exists())
        result = self.write(recover=True)
        self.assertEqual((result['status'], result.get('recreated')), ('RECOVERED', True))
        self.assertEqual((self.ref / 'src' / 'run.sh').read_bytes(), SH_OLD)
        self.assertEqual(mode_of(self.ref / 'src' / 'run.sh'), 0o755)
        self.assertEqual(git(self.ref, 'diff', '--summary'), '')

    def test_recover_of_deleted_target_never_guesses_metadata(self):
        # A ledger row written before modes were recorded cannot restore a file
        # that is gone: nothing is created and the reason says why.
        (self.state / ('before-' + 'a' * 32)).write_bytes(b'before')
        runner.append_ledger(self.state, {'runId': 'RUN-TEST', 'stepId': 'S1',
                                          'op': 'PREPARED', 'target': 'src/one.txt',
                                          'expectedBefore': runner.sha(b'before'),
                                          'expectedAfter': runner.sha(b'after'),
                                          'backupName': 'before-' + 'a' * 32})
        (self.ref / 'src' / 'one.txt').unlink()
        with self.assertRaisesRegex(Blocked, 'RECOVERY_MODE_UNKNOWN'):
            self.write(recover=True)
        self.assertFalse((self.ref / 'src' / 'one.txt').exists())

    def test_target_directory_missing_is_blocked(self):
        self.assertEqual(self.write()['status'], 'APPLIED')
        shutil.rmtree(self.ref / 'src')  # the target and its directory are both gone
        with self.assertRaisesRegex(Blocked, 'TARGET_DIRECTORY_MISSING'):
            self.write(recover=True)

    def test_content_limit_comes_from_the_contract(self):
        small = b's'
        big = b'x' * (runner.MAX_CONTENT + 100_000)
        (self.ref / 'src' / 'big.txt').write_bytes(small)  # in scope, so no drift is raised
        self.make_intent('src/big.txt', step='S1', before=small, after=big)
        with self.assertRaisesRegex(Blocked, 'INVALID_PAYLOAD'):  # the default is 2 MB
            self.write()
        raised = {**self.contract, 'maxContentBytes': runner.MAX_CONTENT + 500_000}
        self.write_contract(raised)
        self.assertEqual(self.write()['status'], 'APPLIED')
        self.write_contract(self.contract)  # back to the default: the target is now too large
        with self.assertRaisesRegex(Blocked, 'INVALID_TARGET_FILE'):
            self.write(recover=True)
        self.write_contract(raised)
        self.assertEqual(self.write(recover=True)['status'], 'RECOVERED')
        self.assertEqual((self.ref / 'src' / 'big.txt').read_bytes(), small)

    def test_content_limit_is_bounded(self):
        ceiling = runner.MAX_CONTENT_CEILING
        for bad in (0, -1, ceiling + 1, True, '3000000', 2.5):
            with self.subTest(bad=bad):
                self.patch_contract(maxContentBytes=bad)
                with self.assertRaisesRegex(Blocked, 'INVALID_MAX_CONTENT'):
                    self.write()
        self.patch_contract(maxContentBytes=20)  # lowering it is a legitimate, stricter choice
        self.make_intent('src/one.txt', before=b'before', after=b'a' * 50)  # target fits, payload does not
        with self.assertRaisesRegex(Blocked, 'INVALID_PAYLOAD'):
            self.write()
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'before')

    def test_ledger_rows_are_chained(self):
        applied = self.write()
        recovered = self.write(recover=True)
        rows = runner.read_ledger(self.state)[0]
        self.assertEqual([row['op'] for row in rows], ['PREPARED', 'COMMITTED', 'RECOVER'])
        self.assertNotIn('prev', rows[0])
        for previous, row in zip(rows, rows[1:]):
            self.assertEqual(row['prev'], previous['hash'])
        # The head is the last row written: COMMITTED after the write, RECOVER after the recovery.
        self.assertEqual((applied['ledgerHead'], recovered['ledgerHead']), (rows[1]['hash'], rows[2]['hash']))
        self.assertEqual(recovered['ledgerHead'], runner.read_ledger(self.state)[2])

    def test_rewritten_ledger_row_is_blocked(self):
        self.write()
        ledger = self.state / 'ledger.jsonl'
        lines = ledger.read_bytes().split(b'\n')
        forged = json.loads(lines[0])
        forged['target'] = 'src/other.txt'  # same bytes otherwise, a different story
        lines[0] = json.dumps(forged, sort_keys=True, separators=(',', ':')).encode('utf-8')
        ledger.write_bytes(b'\n'.join(lines))
        with self.assertRaisesRegex(Blocked, 'LEDGER_TAMPERED:0'):
            self.write(recover=True)
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'after')  # nothing was touched

    def test_removed_ledger_row_is_blocked(self):
        self.write()
        self.write(recover=True)
        self.make_intent('src/one.txt', step='S2')
        self.write()
        ledger = self.state / 'ledger.jsonl'
        lines = [line for line in ledger.read_bytes().split(b'\n') if line]
        del lines[1]  # the COMMITTED row of the first step disappears
        ledger.write_bytes(b'\n'.join(lines) + b'\n')
        with self.assertRaisesRegex(Blocked, 'LEDGER_CHAIN_BROKEN:1'):
            self.write(recover=True)

    def test_rows_older_than_the_chain_are_reported(self):
        # Ledgers written before chaining existed stay readable, and the chain starts after them.
        legacy = {'runId': 'RUN-OLD', 'stepId': 'S0', 'op': 'COMMITTED', 'target': 'src/one.txt'}
        (self.state / 'ledger.jsonl').write_text(json.dumps(legacy) + '\n')
        result = self.write()
        self.assertEqual(result['status'], 'APPLIED')
        self.assertEqual(result['warnings'], ['LEDGER_UNCHAINED_ROWS:1'])
        rows = runner.read_ledger(self.state)[0]
        self.assertNotIn('hash', rows[0])
        self.assertNotIn('prev', rows[1])

    def write_approvals(self, *rows):
        path = self.state / 'approvals.jsonl'
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        path.chmod(0o600)

    def test_step_approval_binds_path_and_content(self):
        self.patch_contract(stepApproval='coordinator')
        with self.assertRaisesRegex(Blocked, 'STEP_NOT_APPROVED'):  # nothing was ever approved
            self.write()
        after = runner.sha(b'after')
        issued = {'runId': 'RUN-TEST', 'stepId': 'S1', 'target': 'src/one.txt'}
        for label, wrong in (('another content', {**issued, 'expectedAfterSha256': '0' * 64}),
                             ('another file', {**issued, 'expectedAfterSha256': after, 'target': 'src/run.sh'}),
                             ('another run', {**issued, 'expectedAfterSha256': after, 'runId': 'RUN-OTHER'})):
            with self.subTest(label):
                self.write_approvals(wrong)
                with self.assertRaisesRegex(Blocked, 'STEP_NOT_APPROVED'):
                    self.write()
            self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'before')
        self.write_approvals({**issued, 'expectedAfterSha256': after})
        result = self.write()
        self.assertEqual((result['status'], result['approval']), ('APPLIED', 'coordinator'))
        self.assertEqual(self.write(recover=True)['status'], 'RECOVERED')  # restoring needs no approval

    def test_step_approval_expiry_and_untrusted_file(self):
        self.patch_contract(stepApproval='coordinator')
        expired = {'runId': 'RUN-TEST', 'stepId': 'S1', 'target': 'src/one.txt',
                   'expectedAfterSha256': runner.sha(b'after'), 'expiresAt': '2020-01-01T00:00:00Z'}
        self.write_approvals(expired)
        with self.assertRaisesRegex(Blocked, 'STEP_NOT_APPROVED'):
            self.write()
        path = self.state / 'approvals.jsonl'
        path.write_text('{not json\n')
        with self.assertRaisesRegex(Blocked, 'APPROVALS_CORRUPT'):
            self.write()
        path.write_text(json.dumps(expired).replace('2020-01-01', '2099-01-01') + '\n')
        path.chmod(0o666)  # writable by others: the agent could have approved itself
        with self.assertRaisesRegex(Blocked, 'UNSAFE_APPROVALS_PERMISSIONS'):
            self.write()
        elsewhere = self.base / 'elsewhere.jsonl'
        elsewhere.write_text('[]\n')
        path.unlink()
        path.symlink_to(elsewhere)
        with self.assertRaisesRegex(Blocked, 'APPROVALS_SYMLINK'):
            self.write()
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'before')

    def test_step_approval_is_opt_in_and_validated(self):
        self.assertEqual(self.write()['status'], 'APPLIED')  # a contract without the field needs nothing
        self.patch_contract(stepApproval='agent')  # only the coordinator may approve
        self.make_intent('src/one.txt', step='S2', before=b'after', after=b'later')
        with self.assertRaisesRegex(Blocked, 'INVALID_STEP_APPROVAL'):
            self.write()

    def test_critical_section_is_bound_to_the_worktree(self):
        # The ledger lock lives in stateDir. A second coordinator with its own
        # ledger must still be excluded by a lock that belongs to the worktree.
        import fcntl
        other = self.base / 'control-other'
        other.mkdir(mode=0o700)
        self.patch_contract(stateDir=str(other))
        held = os.open(git(self.ref, 'rev-parse', '--absolute-git-dir'), os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a step of another coordinator is in flight
            original = runner.LOCK_TIMEOUT
            runner.LOCK_TIMEOUT = 0.3
            try:
                with self.assertRaisesRegex(Blocked, 'WORKTREE_LOCK_TIMEOUT'):
                    self.write()
            finally:
                runner.LOCK_TIMEOUT = original
            self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'before')
            self.assertEqual(runner.read_ledger(other)[0], [])
        finally:
            os.close(held)
        self.assertEqual(self.write()['status'], 'APPLIED')

    def test_two_coordinators_cannot_lose_a_write(self):
        # Reproduced on the published runner: coordinator X read "before" and
        # waited, Y completed a whole step, then X wrote over it. Both reported
        # APPLIED and COMMITTED, and the change of Y was gone. The worktree lock
        # now puts Y behind X, and Y then sees the drift.
        import threading
        other = self.base / 'control-other'
        other.mkdir(mode=0o700)
        other_contract = self.base / 'run-other.json'
        other_contract.write_text(json.dumps({**self.contract, 'runId': 'RUN-OTHER', 'stateDir': str(other)}))
        other_contract.chmod(0o600)
        other_intent = self.base / 'intent-other.json'
        other_intent.write_text(json.dumps({'runId': 'RUN-OTHER', 'stepId': 'SY', 'target': 'src/one.txt',
                                            'expectedBeforeSha256': runner.sha(b'before'),
                                            'expectedAfterSha256': runner.sha(b'writer Y')}))
        other_content = self.base / 'content-y'
        other_content.write_bytes(b'writer Y')
        self.make_intent('src/one.txt', step='SX', after=b'writer X')
        release = threading.Event()
        original_read, original_timeout = runner.read_regular, runner.LOCK_TIMEOUT

        def read_then_wait(fd, name, limit=runner.MAX_CONTENT):
            result = original_read(fd, name, limit)
            if result[0] == b'before' and threading.current_thread().name == 'X':
                release.wait(timeout=10)
            return result

        outcome = {}

        def coordinator_x():
            try:
                outcome['X'] = runner.run(self.contract_path, self.intent, self.content)['status']
            except Blocked as exc:
                outcome['X'] = f'BLOCKED {exc}'

        runner.read_regular = read_then_wait
        runner.LOCK_TIMEOUT = 0.5
        try:
            x = threading.Thread(target=coordinator_x, name='X')
            x.start()
            time.sleep(0.3)  # X has read "before" and is holding the worktree lock
            with self.assertRaisesRegex(Blocked, 'WORKTREE_LOCK_TIMEOUT'):
                runner.run(other_contract, other_intent, other_content)
            release.set()
            x.join(timeout=10)
        finally:
            runner.read_regular = original_read
            runner.LOCK_TIMEOUT = original_timeout
        self.assertEqual(outcome, {'X': 'APPLIED'})
        self.assertEqual(runner.read_ledger(other)[0], [])  # Y never reached PREPARED
        with self.assertRaisesRegex(Blocked, 'SOURCE_CONTENT_DRIFT'):
            runner.run(other_contract, other_intent, other_content)  # Y retries: no silent overwrite
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'writer X')

    def test_step_waits_for_declared_predecessors(self):
        # Agents that share a ledger order themselves: a step names the steps,
        # of any run, that must be COMMITTED before it may be written.
        self.make_intent('src/one.txt', step='S2', before=b'after', after=b'later',
                         depends=['RUN-TEST/S1', 'RUN-OTHER/S9'])
        with self.assertRaisesRegex(Blocked, 'DEPENDENCY_NOT_MET:RUN-TEST/S1,RUN-OTHER/S9'):
            self.write()
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'before')
        self.make_intent('src/one.txt', step='S1')  # S1 goes first
        self.assertEqual(self.write()['status'], 'APPLIED')
        self.make_intent('src/one.txt', step='S2', before=b'after', after=b'later',
                         depends=['RUN-TEST/S1', 'RUN-OTHER/S9'])
        with self.assertRaisesRegex(Blocked, 'DEPENDENCY_NOT_MET:RUN-OTHER/S9'):
            self.write()  # still waiting for the other agent's step
        other_contract = self.base / 'run-other.json'  # another agent, same worktree and ledger
        other_contract.write_text(json.dumps({**self.contract, 'runId': 'RUN-OTHER'}))
        other_contract.chmod(0o600)
        other_intent = self.base / 'intent-other.json'
        other_intent.write_text(json.dumps({'runId': 'RUN-OTHER', 'stepId': 'S9', 'target': 'src/ro.cfg',
                                            'expectedBeforeSha256': runner.sha(b'x=1\n'),
                                            'expectedAfterSha256': runner.sha(b'x=9\n')}))
        other_content = self.base / 'content-other'
        other_content.write_bytes(b'x=9\n')
        self.assertEqual(runner.run(other_contract, other_intent, other_content)['status'], 'APPLIED')
        self.assertEqual(self.write()['status'], 'APPLIED')
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'later')
        prepared = [row for row in runner.read_ledger(self.state)[0] if row['stepId'] == 'S2'][0]
        self.assertEqual(prepared['dependsOn'], ['RUN-TEST/S1', 'RUN-OTHER/S9'])

    def test_step_dependencies_are_validated_and_never_hold_back_recovery(self):
        for bad in ('RUN-TEST/S1', ['S1'], [1]):
            with self.subTest(bad=bad):
                self.make_intent('src/one.txt', depends=bad)
                with self.assertRaisesRegex(Blocked, 'INVALID_DEPENDS_ON'):
                    self.write()
        self.make_intent('src/one.txt')
        self.assertEqual(self.write()['status'], 'APPLIED')
        self.make_intent('src/one.txt', depends=['RUN-OTHER/never'])
        self.assertEqual(self.write(recover=True)['status'], 'RECOVERED')

    def test_unsupported_host_is_blocked(self):
        with mock.patch.object(runner, 'fcntl', None):
            with self.assertRaisesRegex(Blocked, 'UNSUPPORTED_PLATFORM'):
                self.write()

    def make_create_intent(self, target, step='C1', after=b'new content\n', mode=None, depends=None, before=None):
        intent = {'runId': 'RUN-TEST', 'stepId': step, 'target': target,
                  'expectedAfterSha256': runner.sha(after)}
        if before is not None:
            intent['expectedBeforeSha256'] = before
        if mode is not None:
            intent['mode'] = mode
        if depends is not None:
            intent['dependsOn'] = depends
        self.intent.write_text(json.dumps(intent))
        self.content.write_bytes(after)

    def create(self):
        return runner.run(self.contract_path, self.intent, self.content, create=True)

    def test_create_is_opt_in_and_write_still_rejects_new_files(self):
        # Without CREATE in authorizedOperations, CREATE is blocked.
        self.make_create_intent('src/brand_new.txt')
        with self.assertRaisesRegex(Blocked, 'OPERATION_NOT_AUTHORIZED'):
            self.create()
        # Even when CREATE is authorized, WRITE still refuses new files.
        self.patch_contract(authorizedOperations=['WRITE', 'CREATE', 'RECOVER'])
        self.make_intent('src/brand_new.txt', step='W1', before=b'', after=b'new')
        with self.assertRaisesRegex(Blocked, 'SOURCE_CONTENT_DRIFT'):
            self.write()
        self.intent.write_text(json.dumps({'runId': 'RUN-TEST', 'stepId': 'W2', 'target': 'src/brand_new.txt',
                                           'expectedBeforeSha256': None,
                                           'expectedAfterSha256': runner.sha(b'new')}))
        self.content.write_bytes(b'new')
        with self.assertRaisesRegex(Blocked, 'NEW_FILES_NOT_SUPPORTED'):
            self.write()
        self.assertFalse((self.ref / 'src' / 'brand_new.txt').exists())

    def test_create_creates_nested_dirs_and_recovers_by_unlinking(self):
        self.patch_contract(authorizedOperations=['WRITE', 'CREATE', 'RECOVER'],
                            scope={'segment': 'SEG-GF', 'allowedPaths': ['src/**', 'pkg/**']})
        self.make_create_intent('pkg/nested/mod.py', step='C1', after=b'def f():\n    return 1\n')
        res = self.create()
        self.assertEqual((res['status'], res.get('created')), ('APPLIED', True))
        created_file = self.ref / 'pkg' / 'nested' / 'mod.py'
        self.assertEqual(created_file.read_bytes(), b'def f():\n    return 1\n')
        self.assertEqual(mode_of(created_file), runner.DEFAULT_CREATE_MODE)
        # Idempotent retry returns ALREADY_APPLIED.
        self.assertEqual(self.create()['status'], 'ALREADY_APPLIED')
        # Recover removes the created file when content matches.
        rec = self.write(recover=True)
        self.assertEqual((rec['status'], rec.get('removed'), rec['sha256']), ('RECOVERED', True, None))
        self.assertFalse(created_file.exists())
        self.assertEqual(self.write(recover=True)['status'], 'ALREADY_RECOVERED')
        with self.assertRaisesRegex(Blocked, 'STEP_ALREADY_RECOVERED'):
            self.create()

    def test_create_never_overwrites_existing_or_symlink_and_rejects_drift_on_recover(self):
        self.patch_contract(authorizedOperations=['WRITE', 'CREATE', 'RECOVER'],
                            scope={'segment': 'SEG-GF', 'allowedPaths': ['src/**']})
        # Existing file must never be overwritten by CREATE.
        self.make_create_intent('src/one.txt', step='C1', after=b'overwrite')
        with self.assertRaisesRegex(Blocked, 'TARGET_ALREADY_EXISTS'):
            self.create()
        self.assertEqual((self.ref / 'src' / 'one.txt').read_bytes(), b'before')
        # Non-null expectedBeforeSha256 is rejected on CREATE.
        self.make_create_intent('src/fresh.txt', step='C2', before=runner.sha(b'x'))
        with self.assertRaisesRegex(Blocked, 'CREATE_EXPECTS_NO_BEFORE'):
            self.create()
        # Recover refuses to unlink a created file that drifted outside the step.
        self.make_create_intent('src/fresh.txt', step='C3', after=b'v1')
        self.assertEqual(self.create()['status'], 'APPLIED')
        (self.ref / 'src' / 'fresh.txt').write_bytes(b'modified externally')
        with self.assertRaisesRegex(Blocked, 'SOURCE_CONTENT_DRIFT'):
            self.write(recover=True)
        self.assertEqual((self.ref / 'src' / 'fresh.txt').read_bytes(), b'modified externally')

    def test_create_respects_mode_step_approval_and_depends_on(self):
        self.patch_contract(authorizedOperations=['WRITE', 'CREATE', 'RECOVER'],
                            stepApproval='coordinator',
                            scope={'segment': 'SEG-GF', 'allowedPaths': ['src/**']})
        # Bad mode (special bits or group/other write) is rejected.
        for bad_mode in (0o4755, 0o777, 0o666):
            self.make_create_intent('src/tool.sh', step='C1', after=SH_NEW, mode=bad_mode)
            self.write_approvals({'runId': 'RUN-TEST', 'stepId': 'C1', 'target': 'src/tool.sh',
                                  'expectedAfterSha256': runner.sha(SH_NEW), 'mode': bad_mode})
            with self.assertRaisesRegex(Blocked, 'INVALID_CREATE_MODE'):
                self.create()
        # Missing dependency blocks before approval/creation.
        self.make_create_intent('src/tool.sh', step='C1', after=SH_NEW, mode=0o755,
                                depends=['RUN-TEST/S0'])
        with self.assertRaisesRegex(Blocked, 'DEPENDENCY_NOT_MET:RUN-TEST/S0'):
            self.create()
        # Without approval, CREATE is blocked.
        self.make_create_intent('src/tool.sh', step='C2', after=SH_NEW, mode=0o755)
        with self.assertRaisesRegex(Blocked, 'STEP_NOT_APPROVED'):
            self.create()
        # Approval without explicit mode only authorizes default 0o644, never 0o755.
        self.write_approvals({'runId': 'RUN-TEST', 'stepId': 'C2', 'target': 'src/tool.sh',
                              'expectedAfterSha256': runner.sha(SH_NEW)})
        with self.assertRaisesRegex(Blocked, 'STEP_NOT_APPROVED'):
            self.create()
        # With approval binding mode 0o755, CREATE succeeds and honors mode 0o755.
        self.write_approvals({'runId': 'RUN-TEST', 'stepId': 'C2', 'target': 'src/tool.sh',
                              'expectedAfterSha256': runner.sha(SH_NEW), 'op': 'CREATE', 'mode': 0o755})
        res = self.create()
        self.assertEqual((res['status'], res['approval'], res['created']), ('APPLIED', 'coordinator', True))
        self.assertEqual(mode_of(self.ref / 'src' / 'tool.sh'), 0o755)
        # Idempotent retry with a different mode must be rejected, not ALREADY_APPLIED.
        self.make_create_intent('src/tool.sh', step='C2', after=SH_NEW, mode=0o644)
        with self.assertRaisesRegex(Blocked, 'DUPLICATE_STEP_DIFFERENT_INTENT'):
            self.create()

    def test_create_interrupted_before_file_closes_as_already_at_baseline(self):
        self.patch_contract(authorizedOperations=['WRITE', 'CREATE', 'RECOVER'],
                            scope={'segment': 'SEG-GF', 'allowedPaths': ['src/**']})
        runner.append_ledger(self.state, {'runId': 'RUN-TEST', 'stepId': 'C9',
                                          'op': 'PREPARED', 'created': True, 'target': 'src/ghost.txt',
                                          'expectedBefore': None,
                                          'expectedAfter': runner.sha(b'ghost'),
                                          'backupName': None, 'mode': 0o644})
        self.make_create_intent('src/ghost.txt', step='C9', after=b'ghost')
        with self.assertRaisesRegex(Blocked, 'INTERRUPTED_STEP_REQUIRES_RECOVERY'):
            self.create()
        self.assertEqual(self.write(recover=True)['status'], 'ALREADY_AT_BASELINE')
        self.assertFalse((self.ref / 'src' / 'ghost.txt').exists())

    def test_create_recover_cleans_empty_parent_dirs_and_handles_missing_parent(self):
        self.patch_contract(authorizedOperations=['WRITE', 'CREATE', 'RECOVER'],
                            scope={'segment': 'SEG-GF', 'allowedPaths': ['pkg/**']})
        self.make_create_intent('pkg/nested/deep/mod.py', step='C10', after=b'x = 1\n')
        self.assertEqual(self.create()['status'], 'APPLIED')
        self.assertEqual(self.write(recover=True)['status'], 'RECOVERED')
        self.assertFalse((self.ref / 'pkg').exists())  # empty created dirs were pruned
        # Interrupted CREATE whose parent dir is already gone still closes cleanly.
        runner.append_ledger(self.state, {'runId': 'RUN-TEST', 'stepId': 'C11',
                                          'op': 'PREPARED', 'created': True, 'target': 'pkg/gone/f.py',
                                          'expectedBefore': None,
                                          'expectedAfter': runner.sha(b'y'),
                                          'backupName': None, 'mode': 0o644},
                             runner.read_ledger(self.state)[2])
        self.make_create_intent('pkg/gone/f.py', step='C11', after=b'y')
        self.assertEqual(self.write(recover=True)['status'], 'ALREADY_AT_BASELINE')

    def test_recovered_step_no_longer_satisfies_depends_on(self):
        self.patch_contract(authorizedOperations=['WRITE', 'CREATE', 'RECOVER'],
                            scope={'segment': 'SEG-GF', 'allowedPaths': ['src/**']})
        self.make_create_intent('src/dep.txt', step='C1', after=b'dep')
        self.assertEqual(self.create()['status'], 'APPLIED')
        self.assertEqual(self.write(recover=True)['status'], 'RECOVERED')
        self.make_intent('src/one.txt', step='W2', depends=['RUN-TEST/C1'])
        with self.assertRaisesRegex(Blocked, 'DEPENDENCY_NOT_MET:RUN-TEST/C1'):
            self.write()


if __name__ == '__main__':
    unittest.main()
