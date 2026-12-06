"""Regression tests for deep hive audit & codemap-desktop field findings."""
from __future__ import annotations
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import contract_extract as ce  # noqa: E402
import environment_probe as ep  # noqa: E402
import integration_order as io_mod  # noqa: E402
import process_trace as pt  # noqa: E402
import sandbox_check as sc  # noqa: E402
import sdlc_audit as sa  # noqa: E402
import state_snapshot as ss  # noqa: E402
import teseo_state as ts  # noqa: E402
import test_map as tm  # noqa: E402
import verify_invariants as vi  # noqa: E402
import workflow_check as wc  # noqa: E402


class HiveHardeningRegressions(unittest.TestCase):
    def test_environment_probe_reports_os_encoding_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            rep = ep.probe(Path(tmp))
            enc = rep.get('encoding_and_os')
            self.assertIsInstance(enc, dict)
            self.assertIn('locale_preferred_encoding', enc)
            self.assertIn('utf8_safe_by_default', enc)

    def test_process_trace_blocks_empty_log_sha256_marked_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            proj = t / 'proj'; state = t / 'state'
            proj.mkdir(); state.mkdir()
            ts.init_run(state, 'RUN-EMPTY-1', str(proj), '0' * 40, phase='0G', mode='brownfield')
            empty_sha = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
            with self.assertRaises(ts.StateError) as ctx:
                ts.record_event(
                    state, 'GATE_RESULT', 'G-1', 'coordinator', parent='RUN-EMPTY-1',
                    refs={'gate': 'npm-test', 'result': 'PASS'},
                    evidence=[f'sha256:{empty_sha}'],
                )
            self.assertIn('EMPTY_LOG_HASH_MARKED_PASS', str(ctx.exception))

    def test_sdlc_audit_blocks_blocked_verdict_and_invalid_contract_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            proj = t / 'proj'; state = t / 'state'; ev_dir = t / 'ev'
            proj.mkdir(); state.mkdir(); ev_dir.mkdir()
            as_is = t / 'as_is.md'; as_is.write_text('# as-is\n', encoding='utf-8')
            as_built = t / 'as_built.md'; as_built.write_text('# as-built\n', encoding='utf-8')
            plan = t / 'plan.md'; plan.write_text('# plan\n', encoding='utf-8')
            bad_contract = t / 'bad.json'; bad_contract.write_text('{{{bad', encoding='utf-8')
            (state / 'RUN-CONTRACT.json').write_text(json.dumps({'protocol': 'teseo-v2.5'}), encoding='utf-8')
            ts.init_run(state, 'RUN-BLK-1', str(proj), '0' * 40, phase='0G', mode='brownfield')
            ts.record_event(state, 'SPAN_START', 'PH-0G', 'coordinator', span='PHASE', parent='RUN-BLK-1', refs={'phase': '0G'})
            vf = ev_dir / 'v.md'; vf.write_text('VERDICT: BLOCKED\n', encoding='utf-8')
            ts.record_verdict(state, 'EV-1', 'BLOCKED', vf, phase='0G', parent='PH-0G', worktree=str(proj), evaluator_dir=ev_dir)
            ts.record_event(state, 'SPAN_END', 'PH-0G', 'coordinator', span='PHASE', parent='RUN-BLK-1', refs={'phase': '0G', 'status': 'PASS'})

            rep = sa.audit_sdlc(
                project_root=proj, state_dir=state, evaluator_dir=ev_dir,
                as_is=as_is, as_built=as_built, plan_doc=plan, contract_file=bad_contract,
            )
            self.assertEqual(rep['status'], 'BLOCKED')
            by_p = {p['phase']: p for p in rep['phases']}
            self.assertEqual(by_p['1']['status'], 'BLOCKED')
            self.assertEqual(by_p['5']['status'], 'BLOCKED')
            self.assertIn('EVAL_VERDICT_IS_BLOCKED', by_p['5']['problems'])

    def test_sandbox_check_blocks_advanced_container_bwrap_firejail_unshare_escapes(self):
        for unsafe in (
            ['docker', 'run', '--privileged=true', '--network=none', 'img', 'sh'],
            ['docker', 'run', '--network=none', '--pid', 'host', 'img', 'sh'],
            ['docker', 'run', '--network=none', '--network=bridge', 'img', 'sh'],
            ['docker', 'run', '--network=none', '-v', 'C:\\:/host', 'img', 'sh'],
            ['docker', 'run', '--network=none', '-v', '/tmp/../etc:/x', 'img', 'sh'],
            ['docker', 'run', '--network=none', '--volumes-from', 'other', 'img', 'sh'],
            ['bwrap', '--unshare-all', '--share-net', '--', 'sh'],
            ['firejail', '--net=none', '--writable-etc', 'sh'],
            ['unshare', '-n', 'rm', '-rf', '/'],
        ):
            with self.subTest(cmd=unsafe):
                self.assertEqual(sc.verify_argv(unsafe)['status'], 'BLOCKED')

    def test_contract_extract_root_slash_does_not_mask_missing_routes_and_nested_fetch_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / 'app.py').write_text(
                '@app.get("/")\ndef home(): return "ok"\n', encoding='utf-8',
            )
            (p / 'client.js').write_text(
                "fetch('/api/pay', { headers: { 'X-A': '1' }, method: 'POST' });\n", encoding='utf-8',
            )
            (p / 'tests').mkdir()
            (p / 'tests' / 't.py').write_text('@app.get("/only-in-test")\ndef x(): pass\n', encoding='utf-8')
            ext = ce.extract_project(p)
            self.assertEqual(ext['clientCalls'][0]['method'], 'POST')
            self.assertFalse(any(r['path'] == '/only-in-test' for r in ext['routes']))
            contract = {
                'version': 'teseo-service-contract-v1',
                'producers': [
                    {'id': 'p0', 'method': 'GET', 'path': '/'},
                    {'id': 'p1', 'method': 'GET', 'path': '/admin/never-implemented'},
                ],
                'consumers': [],
            }
            rec = ce.reconcile_with_contract(ext, contract)
            self.assertEqual(rec['status'], 'BLOCKED')
            self.assertIn('p1:CONTRACT_ROUTE_MISSING_IN_CODE:GET:/admin/never-implemented', rec['problems'])

    def test_test_map_dotfiles_empty_changed_files_and_unsafe_cover_patterns(self):
        g = {
            'version': 'teseo-test-graph-v1',
            'tests': [
                {'id': 'T-1', 'domain': 'infrastructure', 'component': 'ci', 'serviceId': 'ci',
                 'target': 'tests/test_ci.py', 'covers': ['.github/workflows/*.yml']},
                {'id': 'T-2', 'domain': 'infrastructure', 'component': 'ci', 'serviceId': 'ci',
                 'target': 'tests/test_ci.py', 'covers': ['.github/workflows/ci.yml']},
            ],
        }
        sel = tm.select_tests(g, changed_files=['.github/workflows/ci.yml'])
        self.assertEqual(sel['status'], 'VERIFIED')
        self.assertEqual(sel['targets'], ['tests/test_ci.py'])  # deduplicated

        # Empty changed_files=[] must NEVER run full suite
        empty = tm.select_tests(g, changed_files=[])
        self.assertEqual(empty['status'], 'UNVERIFIED')
        self.assertEqual(empty['selectedCount'], 0)

        # Unsafe cover pattern blocked at validate_graph
        g['tests'].append({'id': 'T-3', 'domain': 'backend', 'component': 'x', 'serviceId': 'x',
                           'target': 't.py', 'covers': ['../escape/*.py']})
        self.assertEqual(tm.validate_graph(g)['status'], 'BLOCKED')

    def test_state_snapshot_blob_and_user_version_plus_invariants_and_propose_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            db = t / 'b.sqlite'; snap = t / 's.sqlite'; meta = t / 's.json'
            conn = sqlite3.connect(str(db))
            conn.execute('PRAGMA user_version = 1')
            conn.execute('CREATE TABLE blobs (id INTEGER PRIMARY KEY, data BLOB)')
            conn.execute('INSERT INTO blobs VALUES (1, ?)', (b'\x00\xff\x01',))
            conn.commit(); conn.close()
            self.assertEqual(ss.capture_snapshot(str(db), snap, meta)['status'], 'VERIFIED')

            conn = sqlite3.connect(str(db))
            conn.execute('PRAGMA user_version = 2')
            conn.commit(); conn.close()
            diff = ss.diff_snapshot(meta, str(db))
            self.assertEqual(diff['status'], 'BLOCKED')
            self.assertIn('USER_VERSION_DRIFT:before=1,after=2', diff['diffs'])

        # verify_invariants handles invalid replacement & huge int overflow without crash
        bad_repl = {'version': 'teseo-invariants-v2.5', 'invariants': [{
            'id': 'n', 'comparator': 'normalized',
            'rules': [{'pattern': 'abc', 'replacement': r'\1', 'justification': 'test', 'counterexample': 'xyz'}],
        }]}
        self.assertEqual(vi.verify(bad_repl, {'n': 'abc'}, {'n': 'abc'}, strict_critical=True)['status'], 'BLOCKED')

        ovf = {'version': 'teseo-invariants-v2.5', 'invariants': [{'id': 'num', 'comparator': 'numeric_tolerance', 'epsilon': 1}]}
        self.assertEqual(vi.verify(ovf, {'num': 10**400}, {'num': 1.0}, strict_critical=True)['status'], 'BLOCKED')

        # workflow_check rejects expectedStatus: null on HTTP step
        reg = {
            'version': 'teseo-workflow-registry-v1',
            'governance': {'permitted': ['a'], 'prohibited': ['b'], 'technicalDebt': []},
            'services': [{'id': 's', 'name': 'S', 'kind': 'internal', 'protocol': 'http', 'endpointOrHost': '127.0.0.1', 'owner': 't'}],
            'workflows': [{'id': 'w', 'name': 'W', 'domain': 'd', 'workspace': 'ws', 'isolation': 'iso',
                           'expectedFinalState': 'ok', 'steps': [
                               {'id': 'st', 'serviceId': 's', 'kind': 'api', 'method': 'GET', 'path': '/x',
                                'controller': 'c.x', 'expectedStatus': None}]}],
        }
        self.assertEqual(wc.validate_registry(reg)['status'], 'BLOCKED')

        # integration_order.propose_order raises Blocked (never raw KeyError) on unknown branch
        with self.assertRaises(io_mod.Blocked) as ctx:
            io_mod.propose_order(['a'], {'a': False}, {'a': set()}, [('a', 'unknown')])
        self.assertIn('UNKNOWN_BRANCH_IN_DECLARED', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
