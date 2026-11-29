#!/usr/bin/env python3
"""Tests adversariales contra repositorios efímeros; no toca repos del usuario."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest import mock

MOD = Path(__file__).resolve().parents[1] / 'scripts' / 'git_guard.py'
spec = importlib.util.spec_from_file_location('git_guard', MOD)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

# Fixture setup uses the same fixed git binary as the guard: a different `git`
# first on PATH must not decide whether these tests mean anything.
GIT = guard.TRUSTED_GIT


def g(repo, *args):
    return subprocess.run([GIT, '-C', str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(GIT, 'the guard needs /usr/bin/git')
class TestGitGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.original = d / 'original'
        self.original.mkdir()
        g(self.original, 'init', '-q')
        g(self.original, 'config', 'user.email', 'test@example.invalid')
        g(self.original, 'config', 'user.name', 'Teseo Test')
        (self.original / 'src').mkdir()
        (self.original / 'src' / 'valid.txt').write_text('baseline\n')
        (self.original / 'outside.txt').write_text('baseline\n')
        g(self.original, 'add', '.')
        g(self.original, 'commit', '-qm', 'seed')
        self.refactor = d / 'refactor'
        g(self.original, 'worktree', 'add', '-q', '-b', 'refactor/teseo-test', str(self.refactor))
        i = guard.identity(self.refactor)
        self.contract = {
            'protocol': 'teseo-v2.4',
            'repository': {
                'refactorWorktree': i['worktree'], 'gitDir': i['gitDir'],
                'gitCommonDir': i['gitCommonDir'], 'expectedBranch': i['branch'],
                'lastVerifiedCommit': i['HEAD']},
            'scope': {'segment': 'SEG-001', 'allowedPaths': ['src/**']}}
    def tearDown(self):
        self.tmp.cleanup()

    def configure_filter(self, command, in_worktree=False):
        # Committed history carries .gitattributes in the tree; a scope check would
        # flag that file, so the second form uses $GIT_DIR/info/attributes instead.
        if in_worktree:
            (self.refactor / '.gitattributes').write_text('src/*.txt filter=probe\n')
        else:
            common = g(self.refactor, 'rev-parse', '--path-format=absolute', '--git-common-dir')
            (Path(common) / 'info' / 'attributes').write_text('src/*.txt filter=probe\n')
        g(self.refactor, 'config', 'filter.probe.clean', command)
        g(self.refactor, 'config', 'filter.probe.required', 'true')

    def test_clean_preflight(self):
        self.assertIn('VERIFIED', guard.check_contract(self.contract, 'preflight', 'src/valid.txt')['result'])
    def test_wrong_worktree(self):
        self.contract['repository']['refactorWorktree'] = str(self.original)
        with self.assertRaisesRegex(guard.Blocked, '(GITDIR|BRANCH|WORKTREE)_DRIFT'):
            guard.check_contract(self.contract, 'preflight', 'src/valid.txt')
    def test_wrong_branch(self):
        self.contract['repository']['expectedBranch'] = 'refs/heads/main'
        with self.assertRaisesRegex(guard.Blocked, 'BRANCH_DRIFT'):
            guard.check_contract(self.contract, 'preflight', 'src/valid.txt')
    def test_wrong_oid(self):
        self.contract['repository']['lastVerifiedCommit'] = '0' * 40
        with self.assertRaisesRegex(guard.Blocked, 'HEAD_DRIFT'):
            guard.check_contract(self.contract, 'preflight', 'src/valid.txt')
    def test_path_escape(self):
        with self.assertRaisesRegex(guard.Blocked, 'INVALID_PATH'):
            guard.check_contract(self.contract, 'preflight', '../original/outside.txt')
    def test_path_out_of_scope(self):
        with self.assertRaisesRegex(guard.Blocked, 'OUT_OF_SCOPE'):
            guard.check_contract(self.contract, 'preflight', 'outside.txt')
    def test_dirty_outside_scope(self):
        (self.refactor / 'outside.txt').write_text('bad\n')
        with self.assertRaisesRegex(guard.Blocked, 'DIRTY_OUTSIDE_SCOPE'):
            guard.check_contract(self.contract, 'postflight')
    def test_good_modified_file(self):
        (self.refactor / 'src' / 'valid.txt').write_text('changed\n')
        self.assertIn('src/valid.txt', guard.check_contract(self.contract, 'postflight')['dirtyTrackedAndUntracked'])
    def test_symlink_escape(self):
        link = self.refactor / 'src' / 'evil'
        try:
            link.symlink_to(self.original, target_is_directory=True)
        except OSError:
            self.skipTest('symlink unavailable')
        with self.assertRaisesRegex(guard.Blocked, 'SYMLINK_PATH'):
            guard.check_contract(self.contract, 'preflight', 'src/evil/outside.txt')
    def test_rogue_gitdir(self):
        self.contract['repository']['gitDir'] = self.contract['repository']['gitCommonDir']
        with self.assertRaisesRegex(guard.Blocked, 'GITDIR_DRIFT'):
            guard.check_contract(self.contract, 'preflight', 'src/valid.txt')
    def test_missing_scope(self):
        self.contract['scope']['allowedPaths'] = []
        with self.assertRaisesRegex(guard.Blocked, 'EMPTY_SCOPE'):
            guard.check_contract(self.contract, 'preflight', 'src/valid.txt')
    def test_rename_out_of_scope(self):
        g(self.refactor, 'mv', 'outside.txt', 'outside-renamed.txt')
        with self.assertRaisesRegex(guard.Blocked, 'DIRTY_OUTSIDE_SCOPE'):
            guard.check_contract(self.contract, 'postflight')

    def test_clean_filter_is_never_executed(self):
        # 'git status' hashes stat-dirty files through their clean filter, so a
        # repository (git-lfs works this way) could otherwise name a program for
        # the guard to run during a supposedly passive inspection.
        spy = self.original.parent / 'clean.sh'
        marker = self.original.parent / 'executed'
        spy.write_text(f'#!/bin/sh\ntouch "{marker}"\ncat\n')
        spy.chmod(0o755)
        self.configure_filter(str(spy), in_worktree=True)
        future = time.time() + 3600
        os.utime(self.refactor / 'src' / 'valid.txt', (future, future))  # stat-dirty, same content
        paths = guard.status_paths(self.refactor)
        self.assertIn('.gitattributes', paths)
        self.assertNotIn('src/valid.txt', paths)
        (self.refactor / 'src' / 'valid.txt').write_text('changed\n')
        self.assertIn('src/valid.txt', guard.status_paths(self.refactor))
        self.assertFalse(marker.exists())
    def test_status_survives_a_broken_required_filter(self):
        # A repository configured for git-lfs without git-lfs installed fails
        # every plain 'git status'; the guard must still answer.
        self.configure_filter('/bin/false')
        (self.refactor / 'src' / 'valid.txt').write_text('changed\n')
        result = guard.check_contract(self.contract, 'postflight')
        self.assertIn('src/valid.txt', result['dirtyTrackedAndUntracked'])
    def test_git_timeout_is_blocked(self):
        def slow(*args, **kwargs):
            raise subprocess.TimeoutExpired('git', 20)
        with mock.patch.object(guard.subprocess, 'run', slow):
            with self.assertRaisesRegex(guard.Blocked, 'GIT_TIMEOUT'):
                guard.check_contract(self.contract, 'preflight', 'src/valid.txt')
    def test_malformed_contract_shapes_are_blocked(self):
        cases = [('contract is a list', [{'protocol': 'teseo-v2.4'}]),
                 ('repository is a list', {**self.contract, 'repository': []}),
                 ('scope is a list', {**self.contract, 'scope': []}),
                 ('undeclared protocol', {**self.contract, 'protocol': 'teseo-v2.6'})]
        for label, bad in cases:
            with self.subTest(label), self.assertRaises(guard.Blocked):
                guard.check_contract(bad, 'preflight', 'src/valid.txt')
    def test_patch_rendering_never_runs_a_repo_diff_driver(self):
        # .gitattributes plus .git/config may name an external diff or a textconv
        # program, and it runs whenever a patch of committed content is rendered.
        # 'diff.external=false' is no defence: git runs a program called "false"
        # and the diff fails.
        spy = self.original.parent / 'diff.sh'
        marker = self.original.parent / 'ran'
        spy.write_text(f'#!/bin/sh\ntouch "{marker}"\nexit 0\n')
        spy.chmod(0o755)
        g(self.refactor, 'config', 'diff.evil.textconv', str(spy))
        common = g(self.refactor, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        (Path(common) / 'info' / 'attributes').write_text('src/*.txt diff=evil\n')
        (self.refactor / 'src' / 'valid.txt').write_text('changed\n')
        g(self.refactor, 'commit', '-qam', 'change')
        plain = subprocess.run([GIT, '-C', str(self.refactor), 'diff', 'HEAD~1', 'HEAD'], capture_output=True)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertTrue(marker.exists())  # the fixture is real: a plain diff runs the program
        marker.unlink()
        out = guard.git(self.refactor, 'diff', *guard.PATCH_SAFETY, 'HEAD~1', 'HEAD')
        self.assertFalse(marker.exists())
        self.assertIn('diff --git', out)
        self.assertNotIn('diff.external=false', guard.git_command(self.refactor))

    def test_target_inside_submodule_is_refused(self):
        d = self.original.parent
        sub = d / 'sub'
        sub.mkdir()
        g(sub, 'init', '-q')
        g(sub, 'config', 'user.email', 'test@example.invalid')
        g(sub, 'config', 'user.name', 'Teseo Test')
        (sub / 'README.txt').write_text('x\n')
        g(sub, 'add', '.')
        g(sub, 'commit', '-qm', 'init')
        try:
            # protocol.file.allow only prepares the fixture on git >= 2.38.1.
            g(self.refactor, '-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', str(sub), 'sub')
        except (subprocess.CalledProcessError, OSError):
            self.skipTest('cannot create a submodule fixture on this host')
        self.contract['scope']['allowedPaths'] = ['**']
        # A submodule is another repository this guard does not inspect.
        with self.assertRaisesRegex(guard.Blocked, 'SUBMODULE_PATH_UNSUPPORTED'):
            guard.check_contract(self.contract, 'preflight', 'sub/README.txt')
        result = guard.check_contract(self.contract, 'preflight', 'src/valid.txt')
        self.assertEqual(result['submodules'], ['sub'])
        self.assertTrue(any('Submodules' in item for item in result['limitations']))

if __name__ == '__main__':
    unittest.main(verbosity=2)
