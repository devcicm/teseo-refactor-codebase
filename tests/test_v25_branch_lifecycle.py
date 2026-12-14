#!/usr/bin/env python3
"""Tests for scripts/branch_lifecycle.py (N-branch cycle, promotion to main, cleanup & next cycle)."""
from __future__ import annotations
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import branch_lifecycle as bl  # noqa: E402


def _git_bin() -> str | None:
    try:
        return bl._resolve_git_binary()
    except bl.LifecycleError:
        return None


def _run_git(repo: Path, git_bin: str, *args: str) -> str:
    proc = subprocess.run(
        [git_bin, '-C', str(repo)] + list(args),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f'git {args} failed: {proc.stderr}')
    return proc.stdout.strip()


class BranchLifecycleTests(unittest.TestCase):
    def test_five_branch_cycle_promote_retire_and_next_cycle(self):
        git_bin = _git_bin()
        if not git_bin:
            self.skipTest('trusted git binary not available')

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / 'repo'; repo.mkdir()
            state = t / 'state'; state.mkdir()
            manifest_1 = state / 'CYCLE-001.json'
            manifest_2 = state / 'CYCLE-002.json'

            _run_git(repo, git_bin, 'init', '-b', 'main')
            _run_git(repo, git_bin, 'config', 'user.email', 'teseo@example.local')
            _run_git(repo, git_bin, 'config', 'user.name', 'Teseo Test')
            (repo / 'app.py').write_text('v = 0\n', encoding='utf-8')
            _run_git(repo, git_bin, 'add', 'app.py')
            _run_git(repo, git_bin, 'commit', '-m', 'init main')
            base_sha = _run_git(repo, git_bin, 'rev-parse', 'HEAD')

            bl.init_cycle(
                manifest_1, 'CYCLE-001', 'PROMO-2026-001',
                target_branch='main', description='5-step refactor wave', base_commit=base_sha,
            )

            # Create 5 iterative branches (step 1..5), including a dedicated worktree on step 4
            wt_4 = t / 'wt-step-4'
            for i in range(1, 6):
                br = f'feat/step-{i}'
                if i == 4:
                    _run_git(repo, git_bin, 'worktree', 'add', '-b', br, str(wt_4), 'main')
                    (wt_4 / 'app.py').write_text(f'v = {i}\n', encoding='utf-8')
                    _run_git(wt_4, git_bin, 'add', 'app.py')
                    _run_git(wt_4, git_bin, 'commit', '-m', f'impl step {i}')
                    sha = _run_git(wt_4, git_bin, 'rev-parse', 'HEAD')
                    wt_arg = str(wt_4)
                else:
                    _run_git(repo, git_bin, 'checkout', '-b', br, 'main')
                    (repo / 'app.py').write_text(f'v = {i}\n', encoding='utf-8')
                    _run_git(repo, git_bin, 'add', 'app.py')
                    _run_git(repo, git_bin, 'commit', '-m', f'impl step {i}')
                    sha = _run_git(repo, git_bin, 'rev-parse', 'HEAD')
                    wt_arg = None
                st = 'VERIFIED_CANDIDATE' if i == 5 else 'SUPERSEDED'
                bl.register_branch(
                    manifest_1, br, sha, f'Implementacion iteracion {i}',
                    order=i, worktree=wt_arg, state=st,
                )

            _run_git(repo, git_bin, 'checkout', 'main')

            # Cannot promote with non-VERIFIED verdict or non-candidate branch
            self.assertEqual(bl.plan_promotion(manifest_1, 'feat/step-5', verdict='BLOCKED')['status'], 'BLOCKED')
            self.assertEqual(bl.plan_promotion(manifest_1, 'feat/step-3', verdict='VERIFIED')['status'], 'BLOCKED')

            # Valid dry-run plan captures all 5 branches
            plan = bl.plan_promotion(manifest_1, 'feat/step-5', verdict='VERIFIED')
            self.assertEqual(plan['status'], 'VERIFIED')
            self.assertEqual(plan['totalBranchesInCycle'], 5)
            self.assertIn('PROMO-2026-001', plan['mergeMessage'])
            self.assertIn('feat/step-1', plan['mergeMessage'])
            self.assertIn('feat/step-5', plan['mergeMessage'])

            # Execute promotion: merges step-5 into main, tags lineage, removes wt-step-4 and deletes all 5 branches
            promo = bl.execute_promotion(manifest_1, repo, 'feat/step-5', verdict='VERIFIED')
            self.assertEqual(promo['status'], 'PROMOTED')
            self.assertEqual(len(promo['deletedBranches']), 5)
            self.assertEqual(len(promo['removedWorktrees']), 1)
            self.assertFalse(wt_4.exists())

            # Only 'main' remains; app.py has v = 5; annotated tag contains full 5-branch lineage
            remaining = _run_git(repo, git_bin, 'branch', '--format=%(refname:short)').splitlines()
            self.assertEqual(remaining, ['main'])
            self.assertEqual((repo / 'app.py').read_text(encoding='utf-8'), 'v = 5\n')
            tag_msg = _run_git(repo, git_bin, 'tag', '-l', '--format=%(contents)', promo['promotionTag'])
            self.assertIn('Cycle-Id: CYCLE-001', tag_msg)
            self.assertIn('feat/step-5', tag_msg)

            # Open next isolated cycle (CYCLE-002) with a fresh worktree from promoted main
            wt_next = t / 'wt-cycle-2'
            nxt = bl.start_next_cycle(
                manifest_1, manifest_2, 'CYCLE-002', 'PROMO-2026-002', 'feat/cycle-2-start',
                repo_root=repo, worktree_path=wt_next, execute_git=True, description='Next isolated wave',
            )
            self.assertEqual(nxt['status'], 'NEXT_CYCLE_READY')
            self.assertTrue(wt_next.is_dir())
            self.assertEqual((wt_next / 'app.py').read_text(encoding='utf-8'), 'v = 5\n')
            # Clean up next worktree before temp dir exits on Windows
            _run_git(repo, git_bin, 'worktree', 'remove', '--force', str(wt_next))

    def test_rejects_protected_branch_registration(self):
        with tempfile.TemporaryDirectory() as tmp:
            m = Path(tmp) / 'c.json'
            bl.init_cycle(m, 'CYCLE-X', 'PROMO-X')
            with self.assertRaises(bl.LifecycleError):
                bl.register_branch(m, 'main', 'a' * 40, 'should fail')

    def test_unregistered_branch_preserved_and_dirty_worktree_blocks_removal(self):
        git_bin = _git_bin()
        if not git_bin:
            self.skipTest('trusted git binary not available')

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / 'repo'; repo.mkdir()
            manifest = t / 'state' / 'CYCLE-EDGE.json'

            _run_git(repo, git_bin, 'init', '-b', 'main')
            _run_git(repo, git_bin, 'config', 'user.email', 'teseo@example.local')
            _run_git(repo, git_bin, 'config', 'user.name', 'Teseo Test')
            (repo / 'app.py').write_text('v = 0\n', encoding='utf-8')
            _run_git(repo, git_bin, 'add', 'app.py')
            _run_git(repo, git_bin, 'commit', '-m', 'init')

            # Create an unregistered stray branch outside the cycle
            _run_git(repo, git_bin, 'branch', 'hotfix/suelta', 'main')

            # Create winner branch inside its own worktree
            wt_win = t / 'wt-win'
            _run_git(repo, git_bin, 'worktree', 'add', '-b', 'feat/win', str(wt_win), 'main')
            (wt_win / 'app.py').write_text('v = 2\n', encoding='utf-8')
            _run_git(wt_win, git_bin, 'add', 'app.py')
            _run_git(wt_win, git_bin, 'commit', '-m', 'win change')
            win_sha = _run_git(wt_win, git_bin, 'rev-parse', 'HEAD')

            # Leave an uncommitted dirty file inside wt-win
            (wt_win / 'unsaved.txt').write_text('wip\n', encoding='utf-8')

            bl.init_cycle(manifest, 'CYCLE-EDGE', 'PROMO-EDGE', target_branch='main')
            bl.register_branch(manifest, 'feat/win', win_sha, 'Winner in worktree', worktree=str(wt_win), state='VERIFIED_CANDIDATE')

            # audit_workspace detects both the dirty worktree and the stray unregistered branch
            aud = bl.audit_workspace(manifest, repo)
            self.assertEqual(aud['status'], 'BLOCKED')
            self.assertEqual(aud['unregisteredBranches'], ['hotfix/suelta'])
            self.assertEqual(len(aud['dirtyWorktrees']), 1)

            # execute_promotion refuses to delete a dirty worktree (zero data loss)
            with self.assertRaises(bl.LifecycleError) as ctx:
                bl.execute_promotion(manifest, repo, 'feat/win', verdict='VERIFIED')
            self.assertIn('DIRTY_WORKTREE_REFUSED_REMOVAL', str(ctx.exception))

            # Clean the worktree, then promote cleanly: removes wt-win & feat/win, preserves hotfix/suelta!
            (wt_win / 'unsaved.txt').unlink()
            res = bl.execute_promotion(manifest, repo, 'feat/win', verdict='VERIFIED')
            self.assertEqual(res['status'], 'PROMOTED')
            self.assertEqual(res['unregisteredBranchesPreserved'], ['hotfix/suelta'])
            self.assertFalse(wt_win.exists())
            remaining = _run_git(repo, git_bin, 'branch', '--format=%(refname:short)').splitlines()
            self.assertEqual(sorted(remaining), ['hotfix/suelta', 'main'])

    def test_zombie_port_and_pid_guard(self):
        import os
        import socket
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.bind(('127.0.0.1', 0))
            srv.listen(1)
            busy_port = srv.getsockname()[1]
            res_busy = bl.check_ports_and_pids(ports=[busy_port], pids=[os.getpid()])
            self.assertEqual(res_busy['status'], 'BLOCKED')
            self.assertIn(busy_port, res_busy['occupiedPorts'])
            self.assertIn(os.getpid(), res_busy['alivePids'])
        finally:
            srv.close()

        res_free = bl.check_ports_and_pids(ports=[busy_port])
        self.assertEqual(res_free['status'], 'VERIFIED')
        self.assertIn(busy_port, res_free['freePorts'])


if __name__ == '__main__':
    unittest.main()
