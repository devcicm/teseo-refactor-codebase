#!/usr/bin/env python3
"""Tests for scripts/teseo.py unified CLI, rigor profiles, 2-axis doctor, saga CLI & sdlc_audit integration."""
from __future__ import annotations
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import sdlc_audit as sd  # noqa: E402
import teseo as teseo_cli  # noqa: E402


class UnifiedCliAndSdlcSynergyTests(unittest.TestCase):
    def test_profiles_and_list_commands(self):
        for prof in ('lightweight', 'standard', 'strict'):
            res = teseo_cli.get_profile(prof)
            self.assertEqual(res['status'], 'VERIFIED')
            self.assertEqual(res['profile'], prof)
            self.assertTrue(res['requiredGates'])
        self.assertEqual(teseo_cli.get_profile('invalid')['status'], 'BLOCKED')

        r = subprocess.run([sys.executable, str(ROOT / 'scripts' / 'teseo.py'), 'list'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        cmds = json.loads(r.stdout)['commands']
        self.assertIn('branches', cmds)
        self.assertIn('saga', cmds)
        self.assertIn('migrate', cmds)
        self.assertIn('security', cmds)

    def test_doctor_separates_technical_parity_from_custody_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / 'mod_a.py').write_text('def f():\n    return 1\n', encoding='utf-8')
            doc = teseo_cli.run_doctor(t)
            self.assertEqual(doc['technicalParity'], 'VERIFIED')
            self.assertIn(doc['custodyLevel'], ('POSIX_FULL', 'WINDOWS_PARTIAL', 'UNVERIFIED_CUSTODY'))

            # Hardcoded secret flips technicalParity to BLOCKED
            fake_key = 'AKIA' + 'ABCDEF1234567890'
            (t / 'leak.py').write_text(f'K = "{fake_key}"\n', encoding='utf-8')
            doc_bad = teseo_cli.run_doctor(t)
            self.assertEqual(doc_bad['technicalParity'], 'BLOCKED')
            self.assertNotIn(fake_key, json.dumps(doc_bad))

            # sdlc_audit Phase 0C_0D also blocks on hardcoded secret and exposes 2-axis fields
            sd_res = sd.audit_sdlc(project_root=t)
            self.assertEqual(sd_res['status'], 'BLOCKED')
            self.assertIn('technicalParity', sd_res)
            self.assertIn('custodyLevel', sd_res)
            p0cd = next(p for p in sd_res['phases'] if p['phase'] == '0C_0D')
            self.assertEqual(p0cd['status'], 'BLOCKED')
            self.assertTrue(any('HARDCODED_SECRET_DETECTED' in pr for pr in p0cd['problems']))

    def test_unified_cli_delegates_to_saga_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            plan_p = t / 'plan.json'
            plan_p.write_text(json.dumps({
                'maxRetries': 1,
                'idempotencyKey': 'cli-saga-1',
                'steps': [
                    {'id': 's1', 'failTimes': 0},
                    {'id': 's2', 'failTimes': 1},
                ],
            }), encoding='utf-8')
            r = subprocess.run(
                [sys.executable, str(ROOT / 'scripts' / 'teseo.py'), 'saga', '--plan', str(plan_p)],
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            out = json.loads(r.stdout)
            self.assertEqual(out['status'], 'VERIFIED')
            self.assertEqual(out['attempts'], 2)

            # Retry storm plan returns exit code 2
            storm_p = t / 'storm.json'
            storm_p.write_text(json.dumps({
                'maxRetries': 99,
                'steps': [{'id': 's1'}],
            }), encoding='utf-8')
            r_storm = subprocess.run(
                [sys.executable, str(ROOT / 'scripts' / 'teseo.py'), 'saga', '--plan', str(storm_p)],
                capture_output=True, text=True,
            )
            self.assertEqual(r_storm.returncode, 2)
            self.assertIn('RETRY_STORM_LIMIT_EXCEEDED', r_storm.stderr)


if __name__ == '__main__':
    unittest.main()
