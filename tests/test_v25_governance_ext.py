#!/usr/bin/env python3
"""Tests for migration_audit.py, security_slo_audit.py and git_guard windows-custody."""
from __future__ import annotations
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import git_guard as gg  # noqa: E402
import migration_audit as ma  # noqa: E402
import security_slo_audit as ssa  # noqa: E402


class GovernanceExtensionsTests(unittest.TestCase):
    def test_migration_audit_safe_destructive_and_alembic_downgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mig = t / 'migrations'; mig.mkdir()
            (mig / '001_init.sql').write_text(
                'CREATE TABLE IF NOT EXISTS users (id INT PRIMARY KEY);\n'
                'CREATE INDEX IF NOT EXISTS idx_users_id ON users(id);\n',
                encoding='utf-8',
            )
            ok = ma.audit_migrations(t)
            self.assertEqual(ok['status'], 'VERIFIED')
            self.assertEqual(ok['filesScanned'], 1)

            # Destructive DDL + blocking NOT NULL without DEFAULT + missing Alembic downgrade
            (mig / '002_bad.sql').write_text(
                'DROP TABLE old_orders;\n'
                'ALTER TABLE users ADD COLUMN tenant_id INT NOT NULL;\n',
                encoding='utf-8',
            )
            (mig / '003_alembic.py').write_text(
                'def upgrade():\n    op.add_column("users", "x")\n',
                encoding='utf-8',
            )
            bad = ma.audit_migrations(t)
            self.assertEqual(bad['status'], 'BLOCKED')
            joined = ' '.join(bad['problems'])
            self.assertIn('DESTRUCTIVE_DDL_WITHOUT_EXPAND_CONTRACT', joined)
            self.assertIn('BLOCKING_NOT_NULL_WITHOUT_DEFAULT', joined)
            self.assertIn('MISSING_ROLLBACK_DOWNGRADE', joined)

            # Approved expand-contract marker clears destructive DDL block
            (mig / '002_bad.sql').write_text(
                '-- teseo:expand-contract-approved\nDROP TABLE old_orders;\n',
                encoding='utf-8',
            )
            (mig / '003_alembic.py').unlink()
            approved = ma.audit_migrations(t)
            self.assertEqual(approved['status'], 'VERIFIED')

    def test_security_slo_audit_secrets_lockfile_ci_flags_and_slo(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / 'package.json').write_text('{"name": "demo"}\n', encoding='utf-8')
            fake_aws = 'AKIA' + '1234567890ABCDEF'
            (t / 'app.py').write_text(
                f'KEY = "{fake_aws}"\nFEATURE_NEW_CHECKOUT = True\n',
                encoding='utf-8',
            )
            wf = t / '.github' / 'workflows'; wf.mkdir(parents=True)
            (wf / 'ci.yml').write_text(
                'permissions: write-all\njobs:\n  b:\n    steps:\n      - uses: actions/checkout@main\n',
                encoding='utf-8',
            )
            slo_bad = {
                'budgets': {'maxLatencyMs': 200, 'maxErrorRate': 0.01, 'minAvailability': 99.9},
                'observed': {'maxLatencyMs': 350, 'maxErrorRate': 0.005, 'minAvailability': 99.95},
            }
            res = ssa.audit_project(t, slo_spec=slo_bad)
            self.assertEqual(res['status'], 'BLOCKED')
            # Never leaks the raw secret value into JSON output
            raw_json = json.dumps(res)
            self.assertNotIn(fake_aws, raw_json)
            joined_p = ' '.join(res['problems'])
            joined_w = ' '.join(res['warnings'])
            self.assertIn('HARDCODED_SECRET_DETECTED:AWS_ACCESS_KEY', joined_p)
            self.assertIn('CI_WRITE_ALL_PERMISSIONS', joined_p)
            self.assertIn('SLO_BUDGET_BREACHED:maxLatencyMs', joined_p)
            self.assertIn('MISSING_LOCKFILE_FOR_MANIFEST:package.json', joined_w)
            self.assertIn('CI_UNPINNED_ACTION', joined_w)
            self.assertIn('FEATURE_NEW_CHECKOUT', res['featureFlags'])

            # Clean SLO passes
            slo_ok = {
                'budgets': {'maxLatencyMs': 200, 'maxErrorRate': 0.01},
                'observed': {'maxLatencyMs': 120, 'maxErrorRate': 0.001},
            }
            self.assertEqual(ssa.evaluate_slo_budgets(slo_ok)['status'], 'VERIFIED')

    def test_git_guard_windows_custody_declares_partial_ceiling(self):
        if gg._find_windows_custody_git() is None:
            self.skipTest('no trusted system git binary available')
        res = gg.windows_custody_inspect(ROOT, require_clean=False)
        self.assertEqual(res['confinement'], 'WINDOWS_CUSTODIA_GIT_AUTORIZADA')
        self.assertEqual(res['ceiling'], 'PARTIAL')
        self.assertTrue(len(res['identity']['HEAD']) >= 40)


if __name__ == '__main__':
    unittest.main()
