"""Tests for Teseo v2.5.1 Phase B modules:
- scripts/sandbox_check.py & gate_runner.py (opt-in requireSandbox)
- scripts/browser_capture.py (driver check, permission gate, capture & SHA-256 signing)
- scripts/worktree_guard.py (POSIX live multi-worktree collision scan & flock claims)
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import browser_capture as bc  # noqa: E402
import gate_runner as gr  # noqa: E402
import sandbox_check as sc  # noqa: E402
import worktree_guard as wg  # noqa: E402

POSIX_GIT = os.name == 'posix' and Path('/usr/bin/git').is_file()


class PhaseBSandboxCheckTests(unittest.TestCase):
    def test_valid_and_unsafe_sandbox_wrappers_and_gate_opt_in(self):
        ok_docker = sc.verify_argv(['docker', 'run', '--rm', '--network=none', 'python:3.12', 'pytest'])
        self.assertEqual(ok_docker['status'], 'VERIFIED')
        self.assertEqual(ok_docker['isolationLevel'], 'KERNEL_SANDBOX_DECLARED')

        ok_bwrap = sc.verify_argv(['bwrap', '--unshare-all', '--', 'pytest'])
        self.assertEqual(ok_bwrap['status'], 'VERIFIED')

        # Raw command without OS wrapper -> BLOCKED
        raw = sc.verify_argv(['python3', '-m', 'unittest'])
        self.assertEqual(raw['status'], 'BLOCKED')
        self.assertTrue(any('NO_OS_SANDBOX_WRAPPER' in p for p in raw['problems']))

        # Dangerous container flags -> BLOCKED
        priv = sc.verify_argv(['docker', 'run', '--privileged', '--network=none', 'img', 'sh'])
        self.assertEqual(priv['status'], 'BLOCKED')
        self.assertIn('UNSAFE_SANDBOX_FLAG:--privileged', priv['problems'])

        host_net = sc.verify_argv(['docker', 'run', '--network', 'host', 'img', 'sh'])
        self.assertEqual(host_net['status'], 'BLOCKED')
        self.assertIn('UNSAFE_SANDBOX_FLAG:--network=host', host_net['problems'])

        root_mount = sc.verify_argv(['docker', 'run', '--network=none', '-v', '/:/host', 'img', 'sh'])
        self.assertEqual(root_mount['status'], 'BLOCKED')
        self.assertIn('UNSAFE_ROOT_BIND_MOUNT', root_mount['problems'])

        # Deep audit bypass regressions: cap-add, seccomp=unconfined, --mount root, /etc, bwrap --bind /, firejail/unshare without net=none
        for unsafe_cmd in (
            ['docker', 'run', '--network=none', '--cap-add=SYS_ADMIN', 'img', 'sh'],
            ['docker', 'run', '--network=none', '--security-opt=seccomp=unconfined', 'img', 'sh'],
            ['docker', 'run', '--network=none', '--mount', 'type=bind,source=/,target=/host', 'img', 'sh'],
            ['docker', 'run', '--network=none', '-v', '/etc:/host_etc', 'img', 'sh'],
            ['bwrap', '--unshare-net', '--bind', '/', '/', 'sh'],
            ['firejail', 'sh'],
            ['unshare', '-r', 'sh'],
        ):
            with self.subTest(cmd=unsafe_cmd):
                self.assertEqual(sc.verify_argv(unsafe_cmd)['status'], 'BLOCKED')
        self.assertEqual(sc.verify_argv(['firejail', '--net=none', 'sh'])['status'], 'VERIFIED')
        self.assertEqual(sc.verify_argv(['unshare', '-n', '-r', 'sh'])['status'], 'VERIFIED')

        # Missing binary with check_binary=True -> RESOURCE_MISSING_ASK_PERMISSION
        miss = sc.verify_argv(
            ['bwrap', '--unshare-all', '--', 'true'],
            check_binary=True, which_fn=lambda _: None,
        )
        self.assertEqual(miss['status'], 'BLOCKED')
        self.assertEqual(miss['reason'], 'RESOURCE_MISSING_ASK_PERMISSION')
        self.assertFalse(miss['permissionRequest']['autoInstallAllowed'])

        # gate_runner.load_gate opt-in requireSandbox preserves backward compat when False
        plain_contract = {'gate': {'commands': [{'name': 't1', 'argv': ['python3', '-V'], 'timeout': 10}]}}
        self.assertEqual(len(gr.load_gate(plain_contract)), 1)

        strict_bad = {'gate': {'requireSandbox': True, 'commands': [{'name': 't1', 'argv': ['python3', '-V'], 'timeout': 10}]}}
        with self.assertRaises(gr.Blocked) as ctx:
            gr.load_gate(strict_bad)
        self.assertIn('GATE_SANDBOX_REQUIRED', str(ctx.exception))

        strict_ok = {'gate': {'requireSandbox': True, 'commands': [
            {'name': 't1', 'argv': ['bwrap', '--unshare-all', '--', 'python3', '-V'], 'timeout': 10}
        ]}}
        self.assertEqual(len(gr.load_gate(strict_ok)), 1)


class PhaseBBrowserCaptureTests(unittest.TestCase):
    def test_missing_driver_asks_permission_and_signed_evidence_verifies_in_workflow_check(self):
        miss = bc.check_drivers(which_fn=lambda _: None, find_spec_fn=lambda _: None)
        self.assertEqual(miss['status'], 'BLOCKED')
        self.assertEqual(miss['reason'], 'RESOURCE_MISSING_ASK_PERMISSION')
        self.assertFalse(miss['permissionRequest']['autoInstallAllowed'])

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Non-loopback host refused
            with self.assertRaises(bc.CaptureError) as ctx:
                bc.capture_and_sign('wf-1', 'https://prod.example.com', t / 'ev.json')
            self.assertIn('NON_LOOPBACK_HOST_REFUSED', str(ctx.exception))

            # Clean capture signed with SHA-256 and corroborated by workflow_check.py
            def fake_clean_runner(url, selectors, timeout_ms):
                return {
                    'tool': 'playwright',
                    'consoleCaptureEnabled': True,
                    'networkCaptureEnabled': True,
                    'visitedUrls': [url],
                    'actions': [f'navigate:{url}', 'assert:#app'],
                    'consoleErrors': [],
                    'consoleWarnings': [],
                    'pageErrors': [],
                    'failedRequests': [],
                    'domAssertions': [{'selector': '#app', 'passed': True}],
                }

            ev_path = t / 'browser_evidence.json'
            cap = bc.capture_and_sign(
                'wf-ui', 'http://127.0.0.1:8080/ui', ev_path,
                selectors=['#app'], runner_fn=fake_clean_runner,
            )
            self.assertEqual(cap['status'], 'VERIFIED')
            self.assertEqual(len(cap['evidenceSha256']), 64)

            reg = {
                'version': 'teseo-workflow-registry-v1',
                'governance': {'permitted': ['test'], 'prohibited': ['prod'], 'technicalDebt': []},
                'services': [{'id': 'web', 'name': 'Web', 'kind': 'internal', 'protocol': 'http',
                              'endpointOrHost': '127.0.0.1', 'owner': 'team'}],
                'workflows': [{
                    'id': 'wf-ui', 'name': 'UI', 'domain': 'ui', 'workspace': 'app',
                    'isolation': 'local', 'expectedFinalState': 'rendered', 'requiresBrowserE2E': True,
                    'steps': [{'id': 's1', 'serviceId': 'web', 'kind': 'browser_action'}],
                }],
            }
            reg_path = t / 'reg.json'
            reg_path.write_text(json.dumps(reg), encoding='utf-8')
            proc = subprocess.run(
                [
                    sys.executable, str(SCRIPTS / 'workflow_check.py'),
                    '--registry', str(reg_path),
                    '--browser-evidence', str(ev_path),
                    '--browser-evidence-sha256', cap['evidenceSha256'],
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            # Console error capture marks BLOCKED
            def fake_noisy_runner(url, selectors, timeout_ms):
                entry = fake_clean_runner(url, selectors, timeout_ms)
                entry['consoleErrors'] = ['TypeError: null is not an object']
                entry['failedRequests'] = [{'url': '/missing.js', 'status': 404}]
                return entry

            noisy = bc.capture_and_sign(
                'wf-ui', 'http://127.0.0.1:8080/ui', t / 'noisy.json',
                runner_fn=fake_noisy_runner,
            )
            self.assertEqual(noisy['status'], 'BLOCKED')
            self.assertEqual(noisy['consoleErrorCount'], 1)
            self.assertEqual(noisy['failedRequestCount'], 1)


@unittest.skipUnless(POSIX_GIT, 'worktree_guard POSIX tests need POSIX and /usr/bin/git')
class PhaseBWorktreeGuardPosixTests(unittest.TestCase):
    def test_live_collision_detection_and_flock_claims_outside_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            repo = t / 'repo'
            wt2 = t / 'wt2'
            claims_dir = t / 'state-claims'
            repo.mkdir()
            env = {**os.environ, 'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@t',
                   'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@t'}
            subprocess.run(['/usr/bin/git', '-C', str(repo), 'init', '-q'], check=True, env=env)
            (repo / 'app.py').write_text('x = 1\n', encoding='utf-8')
            (repo / 'other.py').write_text('y = 2\n', encoding='utf-8')
            subprocess.run(['/usr/bin/git', '-C', str(repo), 'add', '.'], check=True, env=env)
            subprocess.run(['/usr/bin/git', '-C', str(repo), 'commit', '-q', '-m', 'init'], check=True, env=env)
            subprocess.run(['/usr/bin/git', '-C', str(repo), 'worktree', 'add', '-q', '-b', 'b2', str(wt2)], check=True, env=env)

            # Disjoint dirty files -> VERIFIED
            (repo / 'app.py').write_text('x = 2\n', encoding='utf-8')
            (wt2 / 'other.py').write_text('y = 3\n', encoding='utf-8')
            ok = wg.scan_live_collisions(repo)
            self.assertEqual(ok['status'], 'VERIFIED')
            self.assertEqual(ok['worktreesChecked'], 2)

            # Both worktrees touch app.py -> LIVE_WORKTREE_FILE_COLLISION
            (wt2 / 'app.py').write_text('x = 99\n', encoding='utf-8')
            bad = wg.scan_live_collisions(repo)
            self.assertEqual(bad['status'], 'BLOCKED')
            self.assertEqual(len(bad['collisions']), 1)
            self.assertEqual(bad['collisions'][0]['path'], 'app.py')

            # Cooperative flock claims stored outside worktrees
            c1 = wg.claim_files(claims_dir, str(repo), ['app.py'])
            self.assertEqual(c1['status'], 'VERIFIED')
            c2 = wg.claim_files(claims_dir, str(wt2), ['app.py'])
            self.assertEqual(c2['status'], 'BLOCKED')
            self.assertTrue(any('WORKTREE_CLAIM_CONFLICT:app.py' in x for x in c2['conflicts']))
            rel = wg.release_files(claims_dir, str(repo), ['app.py'])
            self.assertEqual(rel['status'], 'VERIFIED')
            c2_ok = wg.claim_files(claims_dir, str(wt2), ['app.py'])
            self.assertEqual(c2_ok['status'], 'VERIFIED')

            # Invalid --baseline must fail loudly instead of silently swallowing Blocked
            with self.assertRaises(wg.Blocked) as ctx_b:
                wg.scan_live_collisions(repo, baseline='nonexistent-ref-xyz')
            self.assertIn('INVALID_BASELINE_REF', str(ctx_b.exception))


if __name__ == '__main__':
    unittest.main()
