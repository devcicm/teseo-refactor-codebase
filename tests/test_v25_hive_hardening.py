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

    def test_sanity_filter_unhashables_empty_db_binary_py_and_saga_compensation_retry(self):
        import contract_check as cc
        import saga_runner as sr

        # Unhashable dict/list fields must return BLOCKED, never TypeError
        r_wc = wc.validate_registry({
            'version': 'teseo-workflow-registry-v1',
            'governance': {'permitted': ['a'], 'prohibited': ['b'], 'technicalDebt': []},
            'services': [{'id': 's1', 'name': 'S', 'kind': {'bad': 1}, 'category': ['x'], 'protocol': {'p': 1}, 'endpointOrHost': '127.0.0.1', 'owner': 'o'}],
            'workflows': [{'id': 'w1', 'name': 'W', 'domain': 'd', 'workspace': 'w', 'isolation': 'i', 'expectedFinalState': 'e',
                           'steps': [{'id': 'st', 'serviceId': 's1', 'kind': {'k': 1}, 'method': ['GET'], 'path': '/a', 'controller': 'c'}]}],
        })
        self.assertEqual(r_wc['status'], 'BLOCKED')
        self.assertEqual(tm.validate_graph({
            'version': 'teseo-test-graph-v1',
            'tests': [{'id': 't1', 'domain': {'bad': 1}, 'component': 'c', 'serviceId': 's', 'target': 't', 'covers': ['a.py']}],
        })['status'], 'BLOCKED')
        self.assertEqual(cc.validate_contract_alignment({
            'version': 'teseo-service-contract-v1',
            'producers': [{'id': 'p1', 'method': {'m': 1}, 'path': '/a', 'controller': 'c', 'status': 200, 'contentType': 'text/plain'}],
            'consumers': [],
        })['status'], 'BLOCKED')

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 0-byte SQLite rejected as EMPTY_DB_FILE
            empty_db = t / 'empty.sqlite'; empty_db.write_bytes(b'')
            with self.assertRaises(ss.SnapshotError) as ctx_db:
                ss.capture_snapshot(str(empty_db), t / 'out.sqlite', t / 'out.json')
            self.assertIn('EMPTY_DB_FILE', str(ctx_db.exception))

            # Corrupt/binary .py cannot return VERIFIED in contract_extract
            bdir = t / 'bdir'; bdir.mkdir()
            (bdir / 'bad.py').write_bytes(b'\x00\xff\xfedef broken(\n')
            ext = ce.extract_project(bdir)
            self.assertEqual(ext['status'], 'UNVERIFIED')
            self.assertTrue(ext['parseErrors'])

        # SAGA reverse compensation + clean retry on attempt 2
        log = []
        state = {'balance': 100, 'fail_once': True}
        def s1_do(c): c['balance'] -= 30; log.append('do:s1')
        def s1_undo(c): c['balance'] += 30; log.append('undo:s1')
        def s2_do(c): c['balance'] -= 20; log.append('do:s2')
        def s2_undo(c): c['balance'] += 20; log.append('undo:s2')
        def s3_do(c):
            log.append('do:s3')
            if c['fail_once']:
                c['fail_once'] = False
                raise RuntimeError('transient')
        def s3_undo(c): log.append('undo:s3')

        steps = [sr.SagaStep('s1', s1_do, s1_undo), sr.SagaStep('s2', s2_do, s2_undo), sr.SagaStep('s3', s3_do, s3_undo)]
        res = sr.run_saga(steps, context=state, max_retries=1)
        self.assertEqual(res['status'], 'VERIFIED')
        self.assertEqual(res['attempts'], 2)
        self.assertEqual(state['balance'], 50)
        self.assertEqual(log, ['do:s1', 'do:s2', 'do:s3', 'undo:s2', 'undo:s1', 'do:s1', 'do:s2', 'do:s3'])

        # Failed compensation -> BLOCKED COMPENSATION_FAILED
        bad_res = sr.run_saga([
            sr.SagaStep('s1', lambda c: None, lambda c: (_ for _ in ()).throw(RuntimeError('undo_err'))),
            sr.SagaStep('s2', lambda c: (_ for _ in ()).throw(RuntimeError('boom')), lambda c: None),
        ])
        self.assertEqual(bad_res['status'], 'BLOCKED')
        self.assertEqual(bad_res['reason'], 'COMPENSATION_FAILED')

    def test_modular_domain_memory_checkpoints_and_validated_saga_sqlite_cycle(self):
        import saga_runner as sr
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            wt = t / 'wt'; wt.mkdir()
            st = t / 'state'; st.mkdir()
            ts.init_run(st, 'RUN-MEM', str(wt), 'a' * 40)

            # Domain slug sanity filter rejects traversal
            with self.assertRaises(ts.StateError):
                ts.record_domain_memory(st, '../escape', 'ref#01', 'a.py', 'bad')

            # Record modular notes across two domains + checkpoint cut-point
            for i in range(6):
                ts.record_domain_memory(
                    st, 'frontend', f'fe#{i:02d}', f'src/ui/view_{i}.tsx',
                    f'Resumen compacto de componente UI {i} ' + ('x' * 60),
                    tags=['ui', 'dom:frontend'],
                )
            ts.record_domain_memory(st, 'backend', 'be#01', 'api/pay.py', 'Controlador pagos', tags=['api'])

            cp = ts.checkpoint_trace(
                st, max_chain_events=1, domain='frontend',
                affected_files=['src/ui/view_0.tsx', 'src/ui/view_0.tsx'],
                summary='Corte de referencia tras iteracion UI',
            )
            self.assertEqual(cp['status'], 'CHECKPOINTED')
            self.assertTrue(cp['checkpoint']['exceededThreshold'])
            self.assertEqual(cp['checkpoint']['affectedFiles'], ['src/ui/view_0.tsx'])

            # Read ONLY frontend domain strictly within byte budget
            mem = ts.read_domain_memory(st, 'frontend', max_bytes=700, max_entries=20)
            self.assertEqual(mem['status'], 'VERIFIED')
            self.assertEqual(mem['domain'], 'frontend')
            self.assertEqual(mem['totalEntries'], 6)
            self.assertTrue(mem['budget']['truncated'])
            self.assertLessEqual(mem['budget']['used_bytes'], 700)
            self.assertLessEqual(len(json.dumps(mem, ensure_ascii=False, separators=(',', ':')).encode('utf-8')), 700)

            # Brief surfaces compact memory_refs for selected domain
            br = ts.context_brief(st, max_bytes=4096, domain='frontend')
            self.assertEqual(br['memory_refs']['selectedDomain'], 'frontend')
            self.assertIn('frontend', br['memory_refs']['domains'])
            self.assertIn('backend', br['memory_refs']['domains'])
            self.assertIsNotNone(br['memory_refs']['latestCheckpoint'])

            # Validated SAGA + SQLite ACID snapshot/restore + iterative retry
            db = t / 'app.sqlite'
            conn = sqlite3.connect(str(db))
            try:
                conn.execute('CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT)')
                conn.execute("INSERT INTO items VALUES (1, 'orig')")
                conn.commit()
            finally:
                conn.close()

            ctx = {'target_val': 'bad'}
            def mutate_db(c):
                cn = sqlite3.connect(str(db))
                try:
                    cn.execute('UPDATE items SET val = ? WHERE id = 1', (c['target_val'],))
                    cn.commit()
                finally:
                    cn.close()

            def validate_db(_c):
                cn = sqlite3.connect(str(db))
                try:
                    val = cn.execute('SELECT val FROM items WHERE id = 1').fetchone()[0]
                finally:
                    cn.close()
                return {'status': 'VERIFIED', 'val': val} if val == 'good' else {'status': 'BLOCKED', 'val': val}

            retries_seen = []
            def on_retry(attempt, c, info):
                # Confirm SQLite was rolled back to 'orig' before retry
                cn = sqlite3.connect(str(db))
                try:
                    val = cn.execute('SELECT val FROM items WHERE id = 1').fetchone()[0]
                finally:
                    cn.close()
                retries_seen.append((attempt, val, info['failedStep']))
                c['target_val'] = 'good'

            step = sr.make_sqlite_snapshot_step('db_step', db, t / 'snap.sqlite', t / 'snap.json', mutate_db)
            out = sr.run_validated_saga([step], validate_db, context=ctx, max_retries=1, on_retry=on_retry)
            self.assertEqual(out['status'], 'VERIFIED')
            self.assertEqual(out['attempts'], 2)
            self.assertEqual(retries_seen, [(1, 'orig', '__validate__')])
            self.assertEqual(out['validation']['val'], 'good')

            # Exhausted validation retry rolls back SQLite cleanly
            ctx_fail = {'target_val': 'still_bad'}
            out_fail = sr.run_validated_saga([step], validate_db, context=ctx_fail, max_retries=0)
            self.assertEqual(out_fail['status'], 'BLOCKED')
            self.assertEqual(out_fail['reason'], 'VALIDATION_FAILED_ROLLED_BACK')
            self.assertTrue(out_fail['compensated'])
            cn = sqlite3.connect(str(db))
            try:
                self.assertEqual(cn.execute('SELECT val FROM items WHERE id = 1').fetchone()[0], 'good')
            finally:
                cn.close()

            # Refutation regressions:
            # 1. Partial SQLite mutation + exception inside step restores DB before retry
            seen_vals = []
            def mutate_then_crash(c):
                cn = sqlite3.connect(str(db))
                try:
                    seen_vals.append(cn.execute('SELECT val FROM items WHERE id = 1').fetchone()[0])
                    cn.execute("UPDATE items SET val = 'DIRTY' WHERE id = 1")
                    cn.commit()
                finally:
                    cn.close()
                raise RuntimeError('crash_after_commit')

            crash_step = sr.make_sqlite_snapshot_step('crash_step', db, t / 's2.sqlite', t / 's2.json', mutate_then_crash)
            crash_out = sr.run_saga([crash_step], max_retries=1)
            self.assertEqual(crash_out['status'], 'BLOCKED')
            self.assertEqual(seen_vals, ['good', 'good'])
            cn = sqlite3.connect(str(db))
            try:
                self.assertEqual(cn.execute('SELECT val FROM items WHERE id = 1').fetchone()[0], 'good')
            finally:
                cn.close()

            # 2. context_brief strictly honors max_bytes=512
            br512 = ts.context_brief(st, max_bytes=512)
            self.assertLessEqual(br512['budget']['used_bytes'], 512)
            self.assertLessEqual(len(json.dumps(br512, ensure_ascii=False, separators=(',', ':')).encode('utf-8')), 512)

            # 3. read_domain_memory detects tampered NOTES.jsonl sha256 -> BLOCKED
            notes_file = st / 'memory' / 'backend' / 'NOTES.jsonl'
            with notes_file.open('ab') as f:
                f.write(b'{"domain":"backend","refId":"fake","file":"a.py","summary":"tampered","sha256":"0000"}\n')
            tampered_mem = ts.read_domain_memory(st, 'backend')
            self.assertEqual(tampered_mem['status'], 'BLOCKED')

            # 4. state_snapshot.diff_snapshot rejects 0-byte DB
            zero_db = t / 'zero.sqlite'; zero_db.write_bytes(b'')
            with self.assertRaises(ss.SnapshotError) as zctx:
                ss.diff_snapshot(t / 's2.json', str(zero_db))
            self.assertIn('EMPTY_DB_FILE', str(zctx.exception))

    def test_ans_pilot_field_improvements(self):
        import subprocess
        import impact_graph as ig
        # 1. impact_graph reports SCC import cycles automatically
        g = ig.Graph.from_edges([['a.py', 'b.py'], ['b.py', 'a.py'], ['b.py', 'c.py']])
        s = ig.summary(g)
        self.assertEqual(s['cycles'], [['a.py', 'b.py']])

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            wt = t / 'wt'; wt.mkdir()
            st = t / 'state'; st.mkdir()
            ts.init_run(st, 'RUN-FIELD', str(wt), 'b' * 40)

            # 2. teseo_state event --refs-file works (PowerShell-safe)
            refs_f = t / 'refs.json'
            refs_f.write_text(json.dumps({'reason': 'pilot_rehydrate', 'phase': '0A'}), encoding='utf-8')
            r_ev = subprocess.run(
                [sys.executable, str(ROOT / 'scripts' / 'teseo_state.py'),
                 'event', '--state-dir', str(st), '--event', 'REHYDRATE',
                 '--span-id', 'RUN-FIELD', '--role', 'coordinator', '--refs-file', str(refs_f)],
                capture_output=True, text=True,
            )
            self.assertEqual(r_ev.returncode, 0, r_ev.stderr)

            # 3. Domain checkpoint surfaces in global brief (without --domain)
            ts.checkpoint_trace(st, max_chain_events=1, domain='governance', summary='pilot cut')
            br_global = ts.context_brief(st, max_bytes=4096)
            self.assertIsNotNone(br_global['memory_refs']['latestCheckpoint'])
            self.assertEqual(br_global['memory_refs']['latestCheckpoint']['domain'], 'governance')

            # 4. process_trace.py --state-dir auto-resolves trace/inventory/run-state
            r_pt = subprocess.run(
                [sys.executable, str(ROOT / 'scripts' / 'process_trace.py'), '--state-dir', str(st)],
                capture_output=True, text=True,
            )
            self.assertEqual(r_pt.returncode, 0, r_pt.stdout + r_pt.stderr)
            self.assertEqual(json.loads(r_pt.stdout)['status'], 'VERIFIED')

            # 5. init-run --status enforces valid choices in CLI
            r_bad = subprocess.run(
                [sys.executable, str(ROOT / 'scripts' / 'teseo_state.py'),
                 'init-run', '--state-dir', str(t / 's2'), '--run-id', 'R', '--worktree', str(wt),
                 '--baseline', 'a' * 40, '--status', 'ACTIVE'],
                capture_output=True, text=True,
            )
            self.assertNotEqual(r_bad.returncode, 0)
            self.assertIn('invalid choice', r_bad.stderr)

        # 6. Idempotency guard & retry-storm anti-pattern limit in saga_runner
        import saga_runner as sr
        runs = {'n': 0}
        store: set[str] = set()
        step = sr.SagaStep('s1', lambda c: runs.__setitem__('n', runs['n'] + 1), lambda c: None)
        first = sr.run_saga([step], idempotency_key='req-001', idempotency_store=store)
        second = sr.run_saga([step], idempotency_key='req-001', idempotency_store=store)
        self.assertEqual(first['status'], 'VERIFIED')
        self.assertTrue(second.get('idempotentReplay'))
        self.assertEqual(runs['n'], 1)
        with self.assertRaises(sr.SagaError) as storm:
            sr.run_saga([step], max_retries=sr.MAX_ALLOWED_RETRIES + 1)
        self.assertIn('RETRY_STORM_LIMIT_EXCEEDED', str(storm.exception))


if __name__ == '__main__':
    unittest.main()
