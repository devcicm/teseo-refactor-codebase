"""Tests for Teseo v2.5.1 Phase A modules:
- scripts/contract_extract.py (source-to-contract extraction & reconciliation)
- scripts/state_snapshot.py (atomic local SQLite snapshot, diff, restore)
- scripts/verify_invariants.py (normalized and schema comparators)
- scripts/sdlc_audit.py (automated Phases 0A-5 & ISO/IEC 25010 audit)
"""
from __future__ import annotations
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import contract_extract as ce  # noqa: E402
import sdlc_audit as sa  # noqa: E402
import state_snapshot as ss  # noqa: E402
import teseo_state as ts  # noqa: E402
import verify_invariants as vi  # noqa: E402


class PhaseAContractExtractTests(unittest.TestCase):
    def test_extracts_python_js_html_and_reconciles_clean_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / 'app'
            proj.mkdir()
            (proj / 'api.py').write_text(
                '@app.post("/api/charges")\n'
                'def create_charge():\n'
                '    return {"ok": True}\n'
                '@app.get("/api/charges/{id}")\n'
                'def get_charge():\n'
                '    return {"ok": True}\n',
                encoding='utf-8',
            )
            (proj / 'web.js').write_text(
                'app.get("/health", healthCtrl);\n'
                'fetch("/api/charges", { method: "POST" });\n',
                encoding='utf-8',
            )
            (proj / 'charge.html').write_text(
                '<form action="/api/charges" method="POST">'
                '<input name="customer" type="text">'
                '<input name="amount" type="number">'
                '<input name="taxExempt" type="checkbox">'
                '</form>',
                encoding='utf-8',
            )

            extracted = ce.extract_project(proj)
            self.assertEqual(extracted['status'], 'VERIFIED')
            self.assertEqual(extracted['filesScanned'], 3)
            self.assertEqual(len(extracted['routes']), 3)
            self.assertEqual(len(extracted['forms']), 1)

            good_contract = {
                'version': 'teseo-service-contract-v1',
                'producers': [
                    {'id': 'p1', 'method': 'POST', 'path': '/api/charges',
                     'requestSchema': {'customer': 'string', 'amount': 'number', 'taxExempt': 'boolean'}},
                    {'id': 'p2', 'method': 'GET', 'path': '/api/charges/{id}'},
                    {'id': 'p3', 'method': 'GET', 'path': '/health'},
                ],
                'consumers': [],
            }
            ok = ce.reconcile_with_contract(extracted, good_contract, strict_undeclared=True)
            self.assertEqual(ok['status'], 'VERIFIED')

            # Drift: missing route in code + wrong form type + missing form field + undeclared route
            bad_contract = {
                'version': 'teseo-service-contract-v1',
                'producers': [
                    {'id': 'p1', 'method': 'POST', 'path': '/api/charges',
                     'requestSchema': {'customer': 'number', 'missingField': 'string'}},
                    {'id': 'p_ghost', 'method': 'DELETE', 'path': '/api/ghost'},
                ],
                'consumers': [],
            }
            bad = ce.reconcile_with_contract(extracted, bad_contract, strict_undeclared=True)
            self.assertEqual(bad['status'], 'BLOCKED')
            self.assertTrue(any('CONTRACT_ROUTE_MISSING_IN_CODE:DELETE:/api/ghost' in p for p in bad['problems']))
            self.assertTrue(any('FORM_FIELD_TYPE_DRIFT_CODE_VS_CONTRACT:customer' in p for p in bad['problems']))
            self.assertTrue(any('FORM_FIELD_MISSING_IN_CODE:missingField' in p for p in bad['problems']))
            self.assertTrue(any('CODE_ROUTE_UNDECLARED_IN_CONTRACT:GET:/health' in p for p in bad['problems']))

    def test_extracts_router_prefix_and_js_template_literal_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            (proj / 'router.py').write_text(
                "router = APIRouter(prefix='/api/v1')\n"
                "@router.get('/users')\n"
                "def list_users():\n"
                "    return []\n",
                encoding='utf-8',
            )
            (proj / 'client.js').write_text(
                "fetch(`/api/v1/users/${id}`, { method: 'DELETE' });\n",
                encoding='utf-8',
            )
            ext = ce.extract_project(proj)
            self.assertEqual(ext['routes'][0]['path'], '/api/v1/users')
            self.assertEqual(len(ext['clientCalls']), 1)
            self.assertEqual(ext['clientCalls'][0]['method'], 'DELETE')
            self.assertEqual(ext['clientCalls'][0]['path'], '/api/v1/users/${id}')


class PhaseAStateSnapshotTests(unittest.TestCase):
    def test_sqlite_capture_diff_restore_and_tamper_or_remote_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            db = t / 'local.sqlite'
            snap = t / 'snap.sqlite'
            meta = t / 'snap.json'

            conn = sqlite3.connect(str(db))
            conn.execute('CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)')
            conn.execute('INSERT INTO items (name) VALUES (?)', ('alpha',))
            conn.commit()
            conn.close()

            cap = ss.capture_snapshot(str(db), snap, meta)
            self.assertEqual(cap['status'], 'VERIFIED')
            self.assertEqual(ss.diff_snapshot(meta, str(db))['status'], 'VERIFIED')

            # Mutate DB -> diff detects drift
            conn = sqlite3.connect(str(db))
            conn.execute('INSERT INTO items (name) VALUES (?)', ('beta',))
            conn.commit()
            conn.close()
            drift = ss.diff_snapshot(meta, str(db))
            self.assertEqual(drift['status'], 'BLOCKED')
            self.assertIn('ROW_COUNT_DRIFT:items:before=1,after=2', drift['diffs'])

            # Restore -> back to VERIFIED
            rest = ss.restore_snapshot(meta, str(db))
            self.assertEqual(rest['status'], 'VERIFIED')
            self.assertEqual(ss.diff_snapshot(meta, str(db))['status'], 'VERIFIED')

            # Tampered snapshot -> blocked by SHA-256
            snap.write_bytes(snap.read_bytes() + b'tamper')
            with self.assertRaises(ss.SnapshotError) as ctx:
                ss.restore_snapshot(meta, str(db))
            self.assertIn('SNAPSHOT_SHA256_MISMATCH', str(ctx.exception))

            # Remote DB URI -> honestly refused
            with self.assertRaises(ss.SnapshotError) as ctx2:
                ss.capture_snapshot('postgresql://user:pass@prod.db:5432/app', snap, meta)
            self.assertIn('EXTERNAL_STATE_SNAPSHOT_UNSUPPORTED_REMOTE', str(ctx2.exception))

    def test_sqlite_without_rowid_and_index_view_drift_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            db = t / 'kv.sqlite'
            snap = t / 'snap.sqlite'
            meta = t / 'snap.json'
            conn = sqlite3.connect(str(db))
            conn.execute('CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID')
            conn.execute('INSERT INTO kv VALUES (?, ?)', ('a', '1'))
            conn.execute('CREATE VIEW v_kv AS SELECT k, v FROM kv')
            conn.commit(); conn.close()

            cap = ss.capture_snapshot(str(db), snap, meta)
            self.assertEqual(cap['status'], 'VERIFIED')
            self.assertIn('view:v_kv', cap['meta']['objects'])

            conn = sqlite3.connect(str(db))
            conn.execute('DROP VIEW v_kv')
            conn.commit(); conn.close()
            drift = ss.diff_snapshot(meta, str(db))
            self.assertEqual(drift['status'], 'BLOCKED')
            self.assertIn('OBJECT_DROPPED:view:v_kv', drift['diffs'])


class PhaseAInvariantsComparatorsTests(unittest.TestCase):
    def test_normalized_and_schema_comparators(self):
        norm_spec = {
            'version': 'teseo-invariants-v2.5',
            'invariants': [{
                'id': 'event',
                'comparator': 'normalized',
                'rules': [{
                    'pattern': r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z',
                    'replacement': '<TS>',
                    'justification': 'ISO timestamp generated at runtime',
                    'counterexample': 'order-2026-static-id',
                }],
            }],
        }
        ok = vi.verify(
            norm_spec,
            {'event': {'msg': 'ok at 2026-01-01T10:00:00Z', 'code': 200}},
            {'event': {'msg': 'ok at 2026-12-04T22:00:00Z', 'code': 200}},
        )
        self.assertEqual(ok['status'], 'VERIFIED')

        # Rule whose counterexample matches pattern is rejected (Rule 3 of paridad.md)
        bad_norm = {
            'version': 'teseo-invariants-v2.5',
            'invariants': [{
                'id': 'event',
                'comparator': 'normalized',
                'rules': [{
                    'pattern': r'.*',
                    'replacement': '<X>',
                    'justification': 'overbroad',
                    'counterexample': 'must-not-match',
                }],
            }],
        }
        res_bad = vi.verify(bad_norm, {'event': 'a'}, {'event': 'b'}, strict_critical=True)
        self.assertEqual(res_bad['status'], 'BLOCKED')
        self.assertEqual(res_bad['evidence'][0]['reason'], 'NORMALIZER_COUNTEREXAMPLE_MATCHED')

        # Schema comparator: strict JSON types (1 vs 2 PASS; 1 vs True FAIL; 1 vs 1.0 FAIL)
        schema_spec = {'version': 'teseo-invariants-v2.5', 'invariants': [{'id': 'payload', 'comparator': 'schema'}]}
        self.assertEqual(
            vi.verify(schema_spec, {'payload': {'id': 1, 'name': 'a'}}, {'payload': {'id': 99, 'name': 'z'}})['status'],
            'VERIFIED',
        )
        self.assertEqual(
            vi.verify(schema_spec, {'payload': {'id': 1}}, {'payload': {'id': True}})['status'],
            'BLOCKED',
        )
        self.assertEqual(
            vi.verify(schema_spec, {'payload': {'id': 1}}, {'payload': {'id': 1.0}})['status'],
            'BLOCKED',
        )
        # Collections of same element schema pass regardless of length
        self.assertEqual(
            vi.verify(schema_spec, {'payload': [1]}, {'payload': [1, 2, 3]})['status'],
            'VERIFIED',
        )
        self.assertEqual(
            vi.verify(schema_spec, {'payload': [1]}, {'payload': [1, True]})['status'],
            'BLOCKED',
        )


class PhaseASdlcAuditTests(unittest.TestCase):
    def test_sdlc_audit_verified_and_blocked_on_missing_or_prod_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            proj = t / 'proj'
            state = t / 'state'
            ev_dir = t / 'evaluator'
            proj.mkdir(); state.mkdir(); ev_dir.mkdir()
            (proj / '.env').write_text('APP_ENV=development\nDATABASE_URL=sqlite:///local.db\n', encoding='utf-8')
            as_is = t / 'ARQUITECTURA-AS-IS.md'; as_is.write_text('# AS-IS\n', encoding='utf-8')
            as_built = t / 'ARQUITECTURA-AS-BUILT.md'; as_built.write_text('# AS-BUILT\n', encoding='utf-8')
            plan = t / 'PLAN.md'; plan.write_text('# Plan\n', encoding='utf-8')
            contract = t / 'contract.json'
            contract.write_text(json.dumps({
                'version': 'teseo-service-contract-v1',
                'producers': [{'id': 'p1', 'method': 'GET', 'path': '/ok', 'controller': 'c.ok',
                               'status': 200, 'contentType': 'application/json', 'responseSchema': {'ok': 'boolean'}}],
                'consumers': [{'id': 'c1', 'consumer': 'ui', 'method': 'GET', 'path': '/ok',
                               'requiredFields': {'ok': 'boolean'}}],
            }), encoding='utf-8')

            # Initialize valid state via teseo_state.py
            (state / 'RUN-CONTRACT.json').write_text(json.dumps({'protocol': 'teseo-v2.5'}), encoding='utf-8')
            ts.init_run(state, 'RUN-SDLC-1', str(proj), '0' * 40, phase='0G', mode='brownfield')
            (proj / 'ARQUITECTURA-AS-IS.md').write_text('# AS-IS\n', encoding='utf-8')
            ts.upsert_piece(
                state, 'P-1', 'DOC', 'FINAL', '0G',
                location_kind='path', location_ref='ARQUITECTURA-AS-IS.md',
                evidence=['ARQUITECTURA-AS-IS.md'], root=proj,
            )
            ts.record_event(state, 'SPAN_START', 'PH-0G', 'coordinator', span='PHASE', parent='RUN-SDLC-1', refs={'phase': '0G'})
            verdict_file = ev_dir / 'verdict.md'
            verdict_file.write_text('VERDICT: VERIFIED\n', encoding='utf-8')
            ts.record_verdict(state, 'EV-0G', 'VERIFIED', verdict_file, phase='0G', parent='PH-0G',
                              worktree=str(proj), evaluator_dir=ev_dir)
            ts.record_event(state, 'SPAN_END', 'PH-0G', 'coordinator', span='PHASE', parent='RUN-SDLC-1', refs={'phase': '0G', 'status': 'PASS'})

            report = sa.audit_sdlc(
                project_root=proj, state_dir=state, evaluator_dir=ev_dir,
                as_is=as_is, as_built=as_built, plan_doc=plan, contract_file=contract,
            )
            self.assertEqual(report['status'], 'VERIFIED', report)
            self.assertFalse(report['certificationClaim'])
            self.assertTrue(all(v == 'VERIFIED' for v in report['iso25010Summary'].values()))

            # Production env triggers BLOCKED in Phase 0C_0D
            (proj / '.env').write_text('NODE_ENV=production\nDATABASE_URL=postgres://u:p@prod.db/x\n', encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'sdlc_audit.py'),
                 '--project', str(proj), '--state-dir', str(state), '--evaluator-dir', str(ev_dir),
                 '--as-is', str(as_is), '--as-built', str(as_built), '--plan', str(plan), '--contract', str(contract)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 2)
            out = json.loads(proc.stdout)
            # Invalid RUN-CONTRACT.json must BLOCK Phase 0E_0G (never superficial existence check)
            (state / 'RUN-CONTRACT.json').write_text('NOT JSON {{{', encoding='utf-8')
            bad_rc = sa.audit_sdlc(
                project_root=proj, state_dir=state, evaluator_dir=ev_dir,
                as_is=as_is, as_built=as_built, plan_doc=plan, contract_file=contract,
            )
            self.assertEqual(bad_rc['phases'][2]['status'], 'BLOCKED')
            self.assertIn('INVALID_RUN_CONTRACT_JSON', bad_rc['phases'][2]['problems'])


if __name__ == '__main__':
    unittest.main()
