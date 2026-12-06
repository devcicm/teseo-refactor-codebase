"""Tests for Teseo v2.5 graph-based test correlation & targeted test selector (scripts/test_map.py)."""
from __future__ import annotations
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import test_map as tm  # noqa: E402


def _sample_graph() -> dict:
    return {
        'version': 'teseo-test-graph-v1',
        'tests': [
            {
                'id': 'T-01', 'domain': 'frontend', 'component': 'frontend/checkout',
                'serviceId': 'billing-ui', 'target': 'tests/fe/test_checkout_form.spec.ts',
                'covers': ['src/ui/checkout/*.tsx'], 'workflowIds': ['billing-charge'],
            },
            {
                'id': 'T-02', 'domain': 'frontend', 'component': 'frontend/navbar',
                'serviceId': 'shell-ui', 'target': 'tests/fe/test_navbar.spec.ts',
                'covers': ['src/ui/navbar/*.tsx'], 'workflowIds': ['shell-nav'],
            },
            {
                'id': 'T-06', 'domain': 'backend', 'component': 'backend/billing',
                'serviceId': 'billing-service', 'target': 'tests/be/test_invoices.py',
                'covers': ['src/services/billing/*.py'], 'workflowIds': ['billing-charge'],
            },
            {
                'id': 'T-09', 'domain': 'service', 'component': 'services/cloud-storage',
                'serviceId': 'cloud-s3', 'target': 'tests/svc/test_cloud_storage.py',
                'covers': ['src/services/cloud/*.py'], 'workflowIds': ['invoice-archive'],
            },
        ],
    }


class TestMapTests(unittest.TestCase):
    def test_targeted_selection_by_domain_component_service_and_changed_files(self):
        g = _sample_graph()
        val = tm.validate_graph(g, known_services={'billing-ui', 'shell-ui', 'billing-service', 'cloud-s3'})
        self.assertEqual(val['status'], 'VERIFIED')
        self.assertEqual(val['totalTests'], 4)

        # Only frontend tests
        fe = tm.select_tests(g, domain='frontend')
        self.assertEqual(fe['status'], 'VERIFIED')
        self.assertEqual([t['id'] for t in fe['selected']], ['T-01', 'T-02'])

        # Only a specific part of frontend (checkout)
        fe_sub = tm.select_tests(g, domain='frontend', component='frontend/checkout')
        self.assertEqual(fe_sub['status'], 'VERIFIED')
        self.assertEqual([t['id'] for t in fe_sub['selected']], ['T-01'])

        # By changed file -> selects ONLY T-06, never runs full suite
        by_file = tm.select_tests(g, changed_files=['src/services/billing/invoice.py'])
        self.assertEqual(by_file['status'], 'VERIFIED')
        self.assertEqual([t['id'] for t in by_file['selected']], ['T-06'])

        # Changed file with no mapped test -> UNVERIFIED / PARTIAL with uncoveredFiles
        unc = tm.select_tests(g, changed_files=['src/services/billing/invoice.py', 'src/unmapped/orphan.py'])
        self.assertEqual(unc['status'], 'PARTIAL')
        self.assertEqual(unc['uncoveredFiles'], ['src/unmapped/orphan.py'])

    def test_blocks_orphan_tests_undeclared_services_and_supports_cli(self):
        bad = _sample_graph()
        bad['tests'].append({'id': 'T-99', 'domain': 'frontend', 'component': '', 'serviceId': 'ghost', 'target': 'x', 'covers': []})
        res = tm.validate_graph(bad, known_services={'billing-ui', 'shell-ui', 'billing-service', 'cloud-s3'})
        self.assertEqual(res['status'], 'BLOCKED')
        self.assertIn('T-99:ORPHAN_TEST_MISSING_COMPONENT', res['problems'])
        self.assertIn('T-99:UNDECLARED_SERVICE_ID:ghost', res['problems'])
        self.assertIn('T-99:TEST_WITHOUT_FILE_CORRELATION', res['problems'])

        with tempfile.TemporaryDirectory() as tmp:
            gp = Path(tmp) / 'test_graph.json'
            gp.write_text(json.dumps(_sample_graph()), encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'test_map.py'), 'select',
                 '--graph', str(gp), '--component', 'frontend/checkout'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out['selectedCount'], 1)
            self.assertEqual(out['targets'], ['tests/fe/test_checkout_form.spec.ts'])


if __name__ == '__main__':
    unittest.main()
