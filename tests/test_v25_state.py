"""Tests for scripts/teseo_state.py: official validated CLI writer for run state."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
CATALOG = Path(__file__).resolve().parents[1] / 'references' / 'cataloga-problemas.json'
sys.path.insert(0, str(SCRIPTS))
import process_trace as pt  # noqa: E402
import teseo_state as ts  # noqa: E402
import teseo_runner as runner  # noqa: E402

BASE_OID = 'a' * 40
NEXT_OID = 'b' * 40


def _chmod_private(path: Path, is_dir: bool = False) -> None:
    if os.name == 'posix':
        path.chmod(0o700 if is_dir else 0o600)


class StateManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.wt = self.root / 'worktree'
        self.wt.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        _chmod_private(self.state, is_dir=True)
        self.eval_dir = self.root / 'evaluator'
        self.eval_dir.mkdir()
        _chmod_private(self.eval_dir, is_dir=True)

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / 'teseo_state.py'), *args],
            capture_output=True, text=True,
        )

    def test_init_run_and_full_lifecycle_verified_with_external_evaluator(self):
        # 1. Initialize run in greenfield mode.
        r = self.run_cli('init-run', '--state-dir', str(self.state),
                         '--run-id', 'RUN-GF-1', '--worktree', str(self.wt),
                         '--baseline', BASE_OID, '--mode', 'greenfield', '--phase', '1')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)['mode'], 'greenfield')
        # Re-initializing an existing run is blocked.
        dup = self.run_cli('init-run', '--state-dir', str(self.state),
                           '--run-id', 'RUN-GF-1', '--worktree', str(self.wt),
                           '--baseline', BASE_OID)
        self.assertEqual(dup.returncode, 2)
        self.assertIn('RUN_ALREADY_INITIALIZED', dup.stderr)

        # 2. Open PHASE-1, record OPER and INCIDENT, close phase after external verdict.
        self.assertEqual(self.run_cli(
            'event', '--state-dir', str(self.state),
            '--event', 'SPAN_START', '--span-id', 'FASE-1',
            '--span', 'PHASE', '--parent', 'RUN-GF-1', '--role', 'coordinator',
        ).returncode, 0)
        self.assertEqual(self.run_cli(
            'update-state', '--state-dir', str(self.state),
            '--phase', '1', '--status', 'EXECUTING',
        ).returncode, 0)
        (self.wt / 'app.py').write_text('print(1)\n', encoding='utf-8')
        self.assertEqual(self.run_cli(
            'event', '--state-dir', str(self.state),
            '--event', 'OPER', '--span-id', 'OP-1', '--parent', 'FASE-1', '--role', 'executor',
            '--refs-json', json.dumps({'op': 'created', 'pieceId': 'STEP-1', 'path': 'app.py',
                                       'location': {'kind': 'path', 'ref': 'app.py'}}),
        ).returncode, 0)
        self.assertEqual(self.run_cli(
            'event', '--state-dir', str(self.state),
            '--event', 'INCIDENT', '--span-id', 'INC-1', '--parent', 'FASE-1', '--role', 'executor',
            '--catalog', str(CATALOG),
            '--refs-json', json.dumps({'type': 'PROCESO', 'problem': 'sin CLI',
                                       'cause': 'faltaba escritor', 'solution': 'teseo_state.py',
                                       'status': 'CLOSED'}),
        ).returncode, 0)
        self.assertEqual(self.run_cli(
            'upsert-piece', '--state-dir', str(self.state),
            '--piece-id', 'STEP-1', '--kind', 'STEP', '--state', 'VERIFIED', '--phase', '1',
            '--location-kind', 'commit', '--location-ref', NEXT_OID,
            '--evidence', 'tests ok',
        ).returncode, 0)

        verdict_file = self.eval_dir / 'EVALUACION-FASE-1.md'
        verdict_file.write_text('# Veredicto independiente\nEstado: VERIFIED\n', encoding='utf-8')
        _chmod_private(verdict_file)
        vr = self.run_cli(
            'record-verdict', '--state-dir', str(self.state),
            '--span-id', 'EVAL-1', '--verdict', 'VERIFIED',
            '--verdict-file', str(verdict_file), '--phase', '1',
            '--parent', 'FASE-1', '--worktree', str(self.wt),
        )
        self.assertEqual(vr.returncode, 0, vr.stderr)
        self.assertEqual(json.loads(vr.stdout)['evaluator_provenance'], 'CORROBORATED_EXTERNAL')

        self.assertEqual(self.run_cli(
            'event', '--state-dir', str(self.state),
            '--event', 'SPAN_END', '--span-id', 'FASE-1', '--role', 'coordinator',
        ).returncode, 0)
        st = self.run_cli(
            'update-state', '--state-dir', str(self.state),
            '--phase', '1', '--status', 'CLOSED', '--last-verified', NEXT_OID,
            '--pending-json', '[]', '--verdict', 'VERIFIED',
        )
        self.assertEqual(st.returncode, 0, st.stderr)

        # 3. Validate everything with read-only process_trace.py + --evaluator-dir.
        check = subprocess.run([
            sys.executable, str(SCRIPTS / 'process_trace.py'),
            '--trace', str(self.state / 'TRACE-LEDGER.jsonl'),
            '--inventory', str(self.state / 'INVENTARIO-PIEZAS.jsonl'),
            '--run-state', str(self.state / 'RUN-STATE.json'),
            '--root', str(self.wt),
            '--catalog', str(CATALOG),
            '--evaluator-dir', str(self.eval_dir),
        ], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        report = json.loads(check.stdout)
        self.assertEqual(report['status'], 'VERIFIED')
        self.assertEqual(report['trace']['evaluator_provenance'], 'CORROBORATED_EXTERNAL')
        self.assertEqual(report['trace']['incidents']['total'], 1)

    def test_event_blocks_evaluator_self_certification_and_invalid_schema(self):
        ts.init_run(self.state, 'RUN-1', str(self.wt), BASE_OID)
        # Generic event command refuses EVAL_VERDICT and role=evaluator.
        for bad_args in (
            ['event', '--state-dir', str(self.state), '--event', 'EVAL_VERDICT',
             '--span-id', 'E1', '--role', 'evaluator', '--refs-json', '{"verdict":"VERIFIED"}'],
            ['event', '--state-dir', str(self.state), '--event', 'SPAN_START',
             '--span-id', 'E1', '--role', 'evaluator', '--span', 'EVAL', '--parent', 'RUN-1'],
        ):
            res = self.run_cli(*bad_args)
            self.assertEqual(res.returncode, 2)
            self.assertIn('USE_RECORD_VERDICT_FOR_EVALUATOR', res.stderr)
        # Invalid incident type is rejected BEFORE touching TRACE-LEDGER.jsonl.
        before = (self.state / 'TRACE-LEDGER.jsonl').read_bytes()
        bad_inc = self.run_cli(
            'event', '--state-dir', str(self.state), '--event', 'INCIDENT',
            '--span-id', 'I1', '--role', 'executor', '--catalog', str(CATALOG),
            '--refs-json', json.dumps({'type': 'INVENTADO', 'problem': 'x', 'status': 'OPEN'}),
        )
        self.assertEqual(bad_inc.returncode, 2)
        self.assertIn('TYPE_NOT_IN_CATALOG', bad_inc.stderr)
        self.assertEqual((self.state / 'TRACE-LEDGER.jsonl').read_bytes(), before)

    def test_record_verdict_requires_external_file_outside_state_and_worktree(self):
        ts.init_run(self.state, 'RUN-1', str(self.wt), BASE_OID)
        in_state = self.state / 'EVAL.md'
        in_state.write_text('Estado: VERIFIED\n', encoding='utf-8')
        with self.assertRaisesRegex(ts.StateError, 'VERDICT_FILE_OVERLAPS_STATE_DIR'):
            ts.record_verdict(self.state, 'E1', 'VERIFIED', in_state, worktree=str(self.wt))
        in_wt = self.wt / 'EVAL.md'
        in_wt.write_text('Estado: VERIFIED\n', encoding='utf-8')
        # Even when --worktree is omitted, RUN-STATE.json worktree blocks files inside worktree!
        with self.assertRaisesRegex(ts.StateError, 'VERDICT_FILE_OVERLAPS_WORKTREE'):
            ts.record_verdict(self.state, 'E1', 'VERIFIED', in_wt)
        # Verdict content contradicting declared verdict is rejected.
        contradicting = self.eval_dir / 'EVAL-BAD.md'
        contradicting.write_text('Estado: BLOCKED\n', encoding='utf-8')
        _chmod_private(contradicting)
        with self.assertRaisesRegex(ts.StateError, 'EVAL_VERDICT_CONTENT_MISMATCH'):
            ts.record_verdict(self.state, 'E2', 'VERIFIED', contradicting)

    def test_upsert_piece_and_update_state_validate_before_writing(self):
        ts.init_run(self.state, 'RUN-1', str(self.wt), BASE_OID, phase='1')
        # Placed piece without location or evidence is rejected; file untouched.
        with self.assertRaisesRegex(ts.StateError, 'INVALID_INVENTORY'):
            ts.upsert_piece(self.state, 'S1', 'STEP', 'APPLIED', '1')
        self.assertEqual((self.state / 'INVENTARIO-PIEZAS.jsonl').read_bytes(), b'')
        # Valid planned piece succeeds, then updates in place.
        self.assertEqual(ts.upsert_piece(self.state, 'S1', 'STEP', 'PLANNED', '1')['status'], 'ADDED')
        self.assertEqual(ts.upsert_piece(self.state, 'S1', 'STEP', 'VERIFIED', '1',
                                         location_kind='commit', location_ref=NEXT_OID,
                                         evidence=['ok'])['status'], 'UPDATED')
        # Closing run without EVAL_VERDICT is blocked and RUN-STATE.json stays unchanged.
        ts.update_state(self.state, '1', 'EXECUTING')
        before = (self.state / 'RUN-STATE.json').read_bytes()
        with self.assertRaisesRegex(ts.StateError, 'CLOSED_WITHOUT_EVAL_VERDICT'):
            ts.update_state(self.state, '1', 'CLOSED', last_verified=NEXT_OID)
        self.assertEqual((self.state / 'RUN-STATE.json').read_bytes(), before)

    def test_state_machines_enforce_valid_transitions_for_run_pieces_and_spans(self):
        ts.init_run(self.state, 'RUN-SM', str(self.wt), BASE_OID, phase='1', mode='greenfield')
        # 1. RUN-STATE transitions: PLANNING -> CLOSED directly is forbidden!
        with self.assertRaisesRegex(ts.StateError, 'INVALID_STATE_TRANSITION:PLANNING->CLOSED'):
            ts.update_state(self.state, '1', 'CLOSED', last_verified=NEXT_OID)
        # PLANNING -> BLOCKED -> CLOSED directly is forbidden (must recover to EXECUTING/PENDING first).
        ts.update_state(self.state, '1', 'BLOCKED')
        with self.assertRaisesRegex(ts.StateError, 'INVALID_STATE_TRANSITION:BLOCKED->CLOSED'):
            ts.update_state(self.state, '1', 'CLOSED', last_verified=NEXT_OID)
        # BLOCKED -> EXECUTING is allowed.
        ts.update_state(self.state, '1', 'EXECUTING')

        # 2. Piece state machine transitions:
        ts.upsert_piece(self.state, 'ST-1', 'STEP', 'PLANNED', '1')
        ts.upsert_piece(self.state, 'ST-1', 'STEP', 'APPLIED', '1', 'commit', NEXT_OID, ['ok'])
        ts.upsert_piece(self.state, 'ST-1', 'STEP', 'RECOVERED', '1', 'commit', NEXT_OID, ['rec'])
        # RECOVERED is terminal (cannot jump to VERIFIED or back to PLANNED).
        with self.assertRaisesRegex(ts.StateError, 'INVALID_PIECE_TRANSITION:STEP:RECOVERED->VERIFIED'):
            ts.upsert_piece(self.state, 'ST-1', 'STEP', 'VERIFIED', '1', 'commit', NEXT_OID, ['x'])
        # BATCH: RED -> VERIFIED is forbidden (must go RED -> PLANNED).
        ts.upsert_piece(self.state, 'B-1', 'BATCH', 'RED', '1', 'commit', NEXT_OID, ['fail'])
        with self.assertRaisesRegex(ts.StateError, 'INVALID_PIECE_TRANSITION:BATCH:RED->VERIFIED'):
            ts.upsert_piece(self.state, 'B-1', 'BATCH', 'VERIFIED', '1', 'commit', NEXT_OID, ['ok'])
        ts.upsert_piece(self.state, 'B-1', 'BATCH', 'PLANNED', '1')
        # DOC: FINAL -> DRAFT is forbidden.
        ts.upsert_piece(self.state, 'D-1', 'DOC', 'FINAL', '1', 'doc', 'README.md', ['ok'])
        with self.assertRaisesRegex(ts.StateError, 'INVALID_PIECE_TRANSITION:DOC:FINAL->DRAFT'):
            ts.upsert_piece(self.state, 'D-1', 'DOC', 'DRAFT', '1')
        # Kind cannot change for an existing pieceId.
        with self.assertRaisesRegex(ts.StateError, 'PIECE_KIND_IMMUTABLE:DOC->STEP'):
            ts.upsert_piece(self.state, 'D-1', 'STEP', 'PLANNED', '1')

        # 3. Trace span state machine: starting a child under an already-closed parent is BLOCKED.
        ts.record_event(self.state, 'SPAN_START', 'FASE-1', 'coordinator', span='PHASE', parent='RUN-SM')
        vf = self.eval_dir / 'EVAL-SM.md'
        vf.write_text('Estado: VERIFIED\n', encoding='utf-8')
        _chmod_private(vf)
        ts.record_verdict(self.state, 'E-SM', 'VERIFIED', vf, phase='1', parent='FASE-1', evaluator_dir=self.eval_dir)
        ts.record_event(self.state, 'SPAN_END', 'FASE-1', 'coordinator')
        with self.assertRaisesRegex(ts.StateError, 'PARENT_ALREADY_CLOSED'):
            ts.record_event(self.state, 'SPAN_START', 'LATE-CHILD', 'executor', span='STEP', parent='FASE-1')

        # 4. CLOSED run is terminal: cannot reopen to EXECUTING!
        ts.update_state(self.state, '1', 'CLOSED', last_verified=NEXT_OID, verdict='VERIFIED')
        with self.assertRaisesRegex(ts.StateError, 'INVALID_STATE_TRANSITION:CLOSED->EXECUTING'):
            ts.update_state(self.state, '1', 'EXECUTING')

    def test_context_brief_enforces_hard_byte_budget_on_large_runs(self):
        ts.init_run(self.state, 'RUN-BUDGET', str(self.wt), BASE_OID, phase='4', mode='brownfield')
        ts.update_state(self.state, '4', 'EXECUTING')
        ts.record_event(self.state, 'SPAN_START', 'FASE-4', 'coordinator', span='PHASE', parent='RUN-BUDGET')
        # Populate many pieces (most closed, some open) and many trace events.
        for i in range(40):
            st = 'VERIFIED' if i < 25 else 'PLANNED'
            if st == 'VERIFIED':
                ts.upsert_piece(self.state, f'STEP-{i:03d}', 'STEP', st, '4', 'commit', NEXT_OID, ['ok'])
            else:
                ts.upsert_piece(self.state, f'STEP-{i:03d}', 'STEP', st, '4')
            ts.record_event(self.state, 'OPER', f'OP-{i:03d}', 'executor', parent='FASE-4',
                            refs={'op': 'edited', 'pieceId': f'STEP-{i:03d}', 'path': f'src/f{i}.py',
                                  'location': {'kind': 'path', 'ref': f'src/f{i}.py'}})
        # Tight budget: brief must NEVER exceed max_bytes, omits closed pieces, and reports truncation honestly.
        brief = ts.context_brief(self.state, max_bytes=1200, tail_events=10, max_pieces=15)
        raw = json.dumps(brief, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.assertLessEqual(len(raw), 1200)
        self.assertTrue(brief['budget']['truncated'])
        self.assertEqual(brief['counts']['piecesTotal'], 40)
        self.assertTrue(all(p['state'] == 'PLANNED' for p in brief['open_pieces']))
        self.assertGreater(brief['budget']['omitted']['recent_events'], 0)

    def _append_ledger_row(self, row: dict, prev: str | None = None) -> str:
        if prev is not None:
            row = {**row, 'prev': prev}
        row = {**row, 'hash': runner.row_digest(row)}
        with open(self.state / 'ledger.jsonl', 'ab') as handle:
            handle.write(runner.encode_row(row))
        return row['hash']

    def test_advance_contract_requires_gate_pass_and_intact_ledger(self):
        contract_path = self.root / 'RUN-CONTRACT.json'
        contract = {
            'protocol': 'teseo-v2.5',
            'runId': 'RUN-1',
            'approved': True,
            'expiresAt': '2099-01-01T00:00:00Z',
            'stateDir': str(self.state),
            'authorizedOperations': ['WRITE', 'CREATE', 'RECOVER', 'GATE'],
            'repository': {
                'refactorWorktree': str(self.wt),
                'gitDir': str(self.wt / '.git'),
                'gitCommonDir': str(self.wt / '.git'),
                'expectedBranch': 'refs/heads/main',
                'lastVerifiedCommit': BASE_OID,
                'baselineCommit': BASE_OID,
            },
            'scope': {'segment': 'S1', 'allowedPaths': ['**']},
        }
        contract_path.write_text(json.dumps(contract), encoding='utf-8')
        _chmod_private(contract_path)
        # Without any GATE PASS in ledger.jsonl, advancing is blocked.
        with self.assertRaisesRegex(ts.StateError, 'GATE_PASS_REQUIRED'):
            ts.advance_contract(contract_path, NEXT_OID)
        # With a failing GATE, still blocked.
        head = self._append_ledger_row({'runId': 'RUN-1', 'stepId': 'GATE', 'op': 'GATE',
                                        'baselineCommit': BASE_OID, 'result': 'FAIL'})
        with self.assertRaisesRegex(ts.StateError, 'GATE_PASS_REQUIRED'):
            ts.advance_contract(contract_path, NEXT_OID)
        # After a PASS GATE, mutations occurring AFTER the gate block advance.
        head = self._append_ledger_row({'runId': 'RUN-1', 'stepId': 'GATE', 'op': 'GATE',
                                        'baselineCommit': BASE_OID, 'result': 'PASS'}, head)
        head = self._append_ledger_row({'runId': 'RUN-1', 'stepId': 'S2', 'op': 'COMMITTED',
                                        'baselineCommit': BASE_OID}, head)
        with self.assertRaisesRegex(ts.StateError, 'MUTATIONS_AFTER_GATE'):
            ts.advance_contract(contract_path, NEXT_OID)
        # Fresh PASS GATE allows advancing once, then replay of the same gate is blocked.
        self._append_ledger_row({'runId': 'RUN-1', 'stepId': 'GATE', 'op': 'GATE',
                                 'baselineCommit': BASE_OID, 'result': 'PASS'}, head)
        res = ts.advance_contract(contract_path, NEXT_OID)
        self.assertEqual(res['status'], 'CONTRACT_ADVANCED')
        self.assertEqual(json.loads(contract_path.read_text(encoding='utf-8'))['repository']['lastVerifiedCommit'], NEXT_OID)
        with self.assertRaisesRegex(ts.StateError, 'GATE_ALREADY_CONSUMED'):
            ts.advance_contract(contract_path, 'c' * 40)

    def test_sync_mirror_copies_and_verifies_sha256_and_refuses_overlap(self):
        ts.init_run(self.state, 'RUN-1', str(self.wt), BASE_OID)
        (self.state / 'gate-01-compile.log').write_text('ok\n', encoding='utf-8')
        mirror = self.root / 'mirror'
        res = ts.sync_mirror(self.state, mirror)
        self.assertEqual(res['status'], 'SYNCED')
        self.assertFalse(res['authoritative'])
        names = {f['name'] for f in res['files']}
        self.assertTrue({'RUN-STATE.json', 'TRACE-LEDGER.jsonl', 'INVENTARIO-PIEZAS.jsonl', 'gate-01-compile.log'} <= names)
        for item in res['files']:
            self.assertEqual((mirror / item['name']).read_bytes(), (self.state / item['name']).read_bytes())
        # Stale files removed from stateDir are pruned from mirror.
        (self.state / 'gate-01-compile.log').unlink()
        res2 = ts.sync_mirror(self.state, mirror)
        self.assertIn('gate-01-compile.log', res2['removed'])
        self.assertFalse((mirror / 'gate-01-compile.log').exists())
        # Refuses mirroring into stateDir WITHOUT creating the nested directory.
        with self.assertRaisesRegex(ts.StateError, 'MIRROR_OVERLAPS_STATE_DIR'):
            ts.sync_mirror(self.state, self.state / 'nested')
        self.assertFalse((self.state / 'nested').exists())
        # Refuses mirroring inside the worktree.
        with self.assertRaisesRegex(ts.StateError, 'MIRROR_OVERLAPS_WORKTREE'):
            ts.sync_mirror(self.state, self.wt / 'mirror-inside')
        self.assertFalse((self.wt / 'mirror-inside').exists())


if __name__ == '__main__':
    unittest.main()
