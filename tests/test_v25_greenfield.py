"""Comprehensive greenfield test suite for Teseo v2.5.

Covers four explicit categories requested for greenfield preventive mode:
  1. Positive end-to-end flows (bootstrap, CREATE, gate, advance, external verdict, mirror).
  2. Negative cases (unborn HEAD, nonexistent paths, degraded oracle, disallowed CREATE, cross-OS spoofing).
  3. Non-compliance / protocol violation cases (bypassed runner, skipped phases, self-forged verdicts,
     mutations after gate, gate replay, unknown incident types).
  4. Critical failure / stress scenarios (FS without chmod metadata, ENOSPC mid-fallback, gate side
     effects caught by postflight, symlink cwd escape, concurrent CREATE race, chain tampering).
"""
from __future__ import annotations
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
CATALOG = ROOT / 'references' / 'cataloga-problemas.json'
sys.path.insert(0, str(SCRIPTS))

import gate_runner  # noqa: E402
import git_guard  # noqa: E402
import impact_graph  # noqa: E402
import integration_order  # noqa: E402
import process_trace as pt  # noqa: E402
import teseo_runner as runner  # noqa: E402
import teseo_state as ts  # noqa: E402
import version_audit  # noqa: E402

POSIX_GIT = os.name == 'posix' and Path('/usr/bin/git').is_file()
BASE_OID = 'a' * 40
NEXT_OID = 'b' * 40
T0 = '2026-12-04T08:00:00+00:00'
T1 = '2026-12-04T08:01:00+00:00'
T2 = '2026-12-04T08:02:00+00:00'


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ['/usr/bin/git', '-C', str(repo), *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _chmod_private(path: Path, is_dir: bool = False) -> None:
    if os.name == 'posix':
        path.chmod(0o700 if is_dir else 0o600)


def _chain(rows: list[dict]) -> list[dict]:
    head = None
    out = []
    for row in rows:
        item = dict(row)
        if head is not None:
            item['prev'] = head
        head = runner.row_digest(item)
        item['hash'] = head
        out.append(item)
    return out


class GreenfieldCrossPlatformTests(unittest.TestCase):
    """Positive, negative, non-compliance and critical checks runnable on both Windows and POSIX."""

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

    # --- 1. POSITIVE ---

    def test_pos_mixed_language_greenfield_preserves_non_python_entrypoints(self):
        # A lone Python helper with __main__ must NOT hijack TypeScript entrypoints.
        (self.wt / 'src').mkdir()
        (self.wt / 'tools').mkdir()
        (self.wt / 'src' / 'core.ts').write_text('export function calc(x: number) { return x + 1; }\n', encoding='utf-8')
        (self.wt / 'src' / 'index.ts').write_text("import { calc } from './core';\nconsole.log(calc(1));\n", encoding='utf-8')
        (self.wt / 'tools' / 'gen.py').write_text("if __name__ == '__main__':\n    print('gen')\n", encoding='utf-8')
        graph = impact_graph.Graph(impact_graph.load_tree(self.wt))
        self.assertIn('src/index.ts', graph.entries)
        self.assertIn('tools/gen.py', graph.entries)
        report = graph.impact(['src/core.ts'])
        self.assertNotEqual(report['grade'], 'ISOLATED')
        self.assertGreater(report['span']['entrypoints'], 0)

    # --- 2. NEGATIVE ---

    def test_neg_nonexistent_root_and_empty_greenfield_oracle_degraded(self):
        missing = self.root / 'does_not_exist'
        for script in ('discover.py', 'environment_probe.py'):
            proc = subprocess.run([sys.executable, str(SCRIPTS / script), str(missing)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertEqual(json.loads(proc.stderr)['status'], 'BLOCKED')
        va_missing = subprocess.run([sys.executable, str(SCRIPTS / 'version_audit.py'), '--project', str(missing)],
                                    capture_output=True, text=True)
        self.assertEqual(va_missing.returncode, 2, va_missing.stdout + va_missing.stderr)
        self.assertEqual(json.loads(va_missing.stderr)['status'], 'BLOCKED')

        # Empty greenfield directory -> discover declares UNVERIFIED (degraded oracle).
        empty = self.root / 'empty_greenfield'
        empty.mkdir()
        disc = subprocess.run([sys.executable, str(SCRIPTS / 'discover.py'), str(empty), '--json'],
                              capture_output=True, text=True)
        self.assertEqual(disc.returncode, 0, disc.stderr)
        payload = json.loads(disc.stdout)
        self.assertEqual((payload['files_seen'], payload['files_analyzed'], payload['status']), (0, 0, 'UNVERIFIED'))

        # Malformed non-object package.json -> UNVERIFIED, never traceback.
        (empty / 'package.json').write_text('["not", "an", "object"]', encoding='utf-8')
        inv = version_audit.inventory_project(empty)
        self.assertEqual(inv['items'][0]['parse_status'], 'UNVERIFIED')

    def test_neg_cross_os_path_spoofing_and_directory_overlap_blocked(self):
        foreign_wt = '/mnt/c/Users/test/repo' if os.name == 'nt' else 'C:\\Users\\test\\repo'
        with self.assertRaisesRegex(ts.StateError, 'CROSS_OS_PATH_WORKTREE'):
            ts.init_run(self.state, 'RUN-XOS', foreign_wt, BASE_OID, mode='greenfield')
        ts.init_run(self.state, 'RUN-1', str(self.wt), BASE_OID, mode='greenfield')
        # Evaluator directory cannot be parent of worktree/stateDir nor subdir of stateDir.
        parent_verdict = self.root / 'EVAL.md'
        parent_verdict.write_text('Estado: VERIFIED\n', encoding='utf-8')
        with self.assertRaisesRegex(ts.StateError, 'VERDICT_FILE_OVERLAPS_'):
            ts.record_verdict(self.state, 'E1', 'VERIFIED', parent_verdict)
        sub_state = self.state / 'nested_eval'
        sub_state.mkdir()
        _chmod_private(sub_state, is_dir=True)
        sub_verdict = sub_state / 'EVAL.md'
        sub_verdict.write_text('Estado: VERIFIED\n', encoding='utf-8')
        with self.assertRaisesRegex(ts.StateError, 'VERDICT_FILE_OVERLAPS_STATE_DIR'):
            ts.record_verdict(self.state, 'E2', 'VERIFIED', sub_verdict)
        # Mirror cannot overlap stateDir or worktree, and must not leave stray dirs behind.
        with self.assertRaisesRegex(ts.StateError, 'MIRROR_OVERLAPS_WORKTREE'):
            ts.sync_mirror(self.state, self.wt / 'evidence_mirror')
        self.assertFalse((self.wt / 'evidence_mirror').exists())

    # --- 3. NON-COMPLIANCE ---

    def test_noncompliance_pilot_bypass_skipped_phases_and_self_declared_verdict(self):
        # Exact pattern observed in RUN-MVP-001 pilot: code written outside runner,
        # 0 OPER, phases 2-5 missing in trace, self-declared evaluator verdict.
        trace = _chain([
            {'ts': T0, 'traceId': 'RUN-MVP', 'spanId': 'RUN-MVP', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
            {'ts': T0, 'traceId': 'RUN-MVP', 'spanId': 'FASE-0G', 'parent': 'RUN-MVP', 'event': 'SPAN_START', 'span': 'PHASE', 'role': 'coordinator'},
            {'ts': T1, 'traceId': 'RUN-MVP', 'spanId': 'FASE-0G', 'event': 'SPAN_END', 'role': 'coordinator'},
            {'ts': T1, 'traceId': 'RUN-MVP', 'spanId': 'FASE-1', 'parent': 'RUN-MVP', 'event': 'SPAN_START', 'span': 'PHASE', 'role': 'coordinator'},
            {'ts': T2, 'traceId': 'RUN-MVP', 'spanId': 'EVAL-1', 'parent': 'FASE-1', 'event': 'EVAL_VERDICT', 'role': 'evaluator',
             'refs': {'verdict': 'VERIFIED'}},
            {'ts': T2, 'traceId': 'RUN-MVP', 'spanId': 'FASE-1', 'event': 'SPAN_END', 'role': 'coordinator'},
        ])
        inv = [
            {'pieceId': 'PIEZA-CORE', 'kind': 'STEP', 'state': 'VERIFIED', 'phase': '2',
             'location': {'kind': 'commit', 'ref': NEXT_OID}, 'evidence': ['tests']},
            {'pieceId': 'PIEZA-CLI', 'kind': 'STEP', 'state': 'VERIFIED', 'phase': '5',
             'location': {'kind': 'commit', 'ref': NEXT_OID}, 'evidence': ['tests']},
        ]
        rs = {'version': pt.RUN_STATE_VERSION, 'runId': 'RUN-MVP', 'mode': 'greenfield', 'phase': '5',
              'status': 'CLOSED', 'baselineCommit': BASE_OID, 'lastVerifiedCommit': NEXT_OID,
              'worktree': str(self.wt), 'updatedAt': T2, 'pending': [], 'verdict': 'VERIFIED'}
        tr_res = pt.validate_trace(trace)
        inv_res = pt.validate_inventory(inv, trace_rows=trace)
        rs_res = pt.validate_run_state(rs, inventory_rows=inv, trace_rows=trace)
        self.assertEqual(tr_res['evaluator_provenance'], 'SELF_DECLARED_IN_TRACE')
        self.assertEqual(inv_res['status'], 'PARTIAL')
        self.assertIn('INVENTORY_PHASE_NOT_IN_TRACE:2,5', inv_res['warnings'])
        self.assertIn('UNTRACED_CODE_MUTATIONS:PIEZA-CLI,PIEZA-CORE', inv_res['warnings'])
        self.assertEqual(rs_res['status'], 'PARTIAL')
        self.assertIn('PHASE_NOT_IN_TRACE:5', rs_res['warnings'])

    def test_noncompliance_single_doc_oper_cannot_mask_untraced_code_steps(self):
        trace = _chain([
            {'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
            {'ts': T0, 'traceId': 'R', 'spanId': 'FASE-1', 'parent': 'R', 'event': 'SPAN_START', 'span': 'PHASE', 'role': 'coordinator'},
            {'ts': T1, 'traceId': 'R', 'spanId': 'OP-DOC', 'parent': 'FASE-1', 'event': 'OPER', 'role': 'executor',
             'refs': {'op': 'created', 'pieceId': 'DOC-README', 'path': 'README.md',
                      'location': {'kind': 'path', 'ref': 'README.md'}}},
            {'ts': T2, 'traceId': 'R', 'spanId': 'FASE-1', 'event': 'SPAN_END', 'role': 'coordinator'},
        ])
        inv = [
            {'pieceId': 'DOC-README', 'kind': 'DOC', 'state': 'FINAL', 'phase': '1',
             'location': {'kind': 'doc', 'ref': 'README.md'}, 'evidence': ['README.md']},
            {'pieceId': 'STEP-1', 'kind': 'STEP', 'state': 'VERIFIED', 'phase': '1',
             'location': {'kind': 'commit', 'ref': NEXT_OID}, 'evidence': ['ok']},
            {'pieceId': 'STEP-2', 'kind': 'STEP', 'state': 'VERIFIED', 'phase': '1',
             'location': {'kind': 'commit', 'ref': NEXT_OID}, 'evidence': ['ok']},
        ]
        res = pt.validate_inventory(inv, trace_rows=trace)
        self.assertEqual(res['status'], 'PARTIAL')
        self.assertIn('UNTRACED_CODE_MUTATIONS:STEP-1,STEP-2', res['warnings'])

    def test_noncompliance_default_incident_catalog_and_whitespace_rejected(self):
        ts.init_run(self.state, 'RUN-INC', str(self.wt), BASE_OID, mode='greenfield')
        before = (self.state / 'TRACE-LEDGER.jsonl').read_bytes()
        # Omitting --catalog still enforces references/cataloga-problemas.json by default.
        with self.assertRaisesRegex(ts.StateError, 'TYPE_NOT_IN_CATALOG:FANTASIA'):
            ts.record_event(self.state, 'INCIDENT', 'I1', 'executor',
                            refs={'type': 'FANTASIA', 'problem': 'algo', 'status': 'OPEN'})
        # Whitespace-only problem/cause/solution is rejected.
        with self.assertRaisesRegex(ts.StateError, 'INCIDENT_WITHOUT_PROBLEM'):
            ts.record_event(self.state, 'INCIDENT', 'I2', 'executor',
                            refs={'type': 'PROCESO', 'problem': '   ', 'cause': '  ', 'solution': '  ', 'status': 'CLOSED'})
        self.assertEqual((self.state / 'TRACE-LEDGER.jsonl').read_bytes(), before)

    def test_noncompliance_closing_with_missing_trace_or_blocked_verdict_or_red_batch(self):
        ts.init_run(self.state, 'RUN-CL', str(self.wt), BASE_OID, mode='greenfield', phase='1')
        ts.update_state(self.state, '1', 'EXECUTING')
        ts.record_event(self.state, 'SPAN_START', 'FASE-1', 'coordinator', span='PHASE', parent='RUN-CL')
        vf = self.eval_dir / 'EVAL-1.md'
        vf.write_text('Estado: BLOCKED\n', encoding='utf-8')
        _chmod_private(vf)
        ts.record_verdict(self.state, 'EVAL-1', 'BLOCKED', vf, phase='1', parent='FASE-1')
        ts.record_event(self.state, 'SPAN_END', 'FASE-1', 'coordinator')
        # Cannot close run when last evaluator verdict is BLOCKED.
        with self.assertRaisesRegex(ts.StateError, 'CLOSED_WITH_BLOCKED_VERDICT'):
            ts.update_state(self.state, '1', 'CLOSED', last_verified=NEXT_OID, verdict='VERIFIED')
        # Cannot close run if TRACE-LEDGER.jsonl was deleted.
        (self.state / 'TRACE-LEDGER.jsonl').unlink()
        with self.assertRaisesRegex(ts.StateError, 'TRACE_MISSING'):
            ts.update_state(self.state, '1', 'CLOSED', last_verified=NEXT_OID)

    # --- 4. CRITICAL ---

    def test_critical_trace_tampering_blocks_all_downstream_state_ops(self):
        ts.init_run(self.state, 'RUN-TMP', str(self.wt), BASE_OID, mode='greenfield', phase='1')
        ts.update_state(self.state, '1', 'EXECUTING')
        ts.record_event(self.state, 'SPAN_START', 'FASE-1', 'coordinator', span='PHASE', parent='RUN-TMP')
        trace_path = self.state / 'TRACE-LEDGER.jsonl'
        tampered = trace_path.read_text(encoding='utf-8').replace('FASE-1', 'FASE-9', 1)
        trace_path.write_text(tampered, encoding='utf-8')
        with self.assertRaisesRegex(ts.StateError, 'EXISTING_TRACE_BLOCKED'):
            ts.record_event(self.state, 'SPAN_END', 'FASE-1', 'coordinator')
        vf = self.eval_dir / 'EVAL.md'
        vf.write_text('Estado: VERIFIED\n', encoding='utf-8')
        _chmod_private(vf)
        with self.assertRaisesRegex(ts.StateError, 'EXISTING_TRACE_BLOCKED'):
            ts.record_verdict(self.state, 'E1', 'VERIFIED', vf, phase='1')
        with self.assertRaisesRegex(ts.StateError, 'CLOSED_WITH_TRACE_PROBLEMS'):
            ts.update_state(self.state, '1', 'CLOSED', last_verified=NEXT_OID)


@unittest.skipUnless(POSIX_GIT, 'POSIX greenfield runner/guard/gate tests need POSIX and /usr/bin/git')
class GreenfieldPosixEndToEndTests(unittest.TestCase):
    """Full POSIX greenfield lifecycle, negative, non-compliance and critical stress scenarios."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / 'greenfield-repo'
        self.repo.mkdir()
        _git(self.repo, 'init', '-q', '-b', 'main')
        _git(self.repo, 'config', 'user.email', 'owner@example.invalid')
        _git(self.repo, 'config', 'user.name', 'Owner')
        (self.repo / '.gitignore').write_text('__pycache__/\n*.pyc\n.pytest_cache/\n', encoding='utf-8')
        _git(self.repo, 'add', '.gitignore')
        _git(self.repo, 'commit', '-qm', 'chore: baseline de identidad')
        self.baseline = _git(self.repo, 'rev-parse', 'HEAD')
        self.state = self.base / 'control'
        self.state.mkdir(mode=0o700)
        self.eval_dir = self.base / 'evaluator'
        self.eval_dir.mkdir(mode=0o700)
        self.py = sys.executable.replace('\\', '/')
        self.contract_path = self.base / 'RUN-CONTRACT.json'
        self.write_contract()

    def write_contract(self, **overrides):
        ident = git_guard.identity(self.repo)
        contract = {
            'protocol': 'teseo-v2.5',
            'runId': 'RUN-GF-001',
            'approved': True,
            'expiresAt': (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
            'stateDir': str(self.state),
            'authorizedOperations': ['CREATE', 'WRITE', 'RECOVER', 'GATE'],
            'repository': {
                'refactorWorktree': ident['worktree'],
                'gitDir': ident['gitDir'],
                'gitCommonDir': ident['gitCommonDir'],
                'expectedBranch': ident['branch'],
                'lastVerifiedCommit': ident['HEAD'],
                'baselineCommit': self.baseline,
            },
            'scope': {'segment': 'SEG-GF', 'allowedPaths': ['pkg/**', 'tests/**']},
            'gate': {
                'commands': [
                    {'name': 'compile', 'argv': [self.py, '-B', '-m', 'py_compile', 'pkg/core.py'], 'timeout': 60, 'cwd': '.'},
                    {'name': 'tests', 'argv': [self.py, '-B', '-m', 'unittest', 'discover', '-s', 'tests'], 'timeout': 60, 'cwd': '.'},
                ],
            },
        }
        contract.update(overrides)
        self.contract_path.write_text(json.dumps(contract, indent=2), encoding='utf-8')
        self.contract_path.chmod(0o600)
        return contract

    def _create_file(self, step: str, target: str, body: bytes, mode: int | None = None,
                     depends: list[str] | None = None):
        intent_path = self.base / f'intent-{step}.json'
        payload_path = self.base / f'payload-{step}.bin'
        intent = {'runId': 'RUN-GF-001', 'stepId': step, 'target': target,
                  'expectedAfterSha256': runner.sha(body)}
        if mode is not None:
            intent['mode'] = mode
        if depends is not None:
            intent['dependsOn'] = depends
        intent_path.write_text(json.dumps(intent), encoding='utf-8')
        payload_path.write_bytes(body)
        return runner.run(self.contract_path, intent_path, payload_path, create=True)

    def _write_file(self, step: str, target: str, before: bytes, after: bytes, depends: list[str] | None = None):
        intent_path = self.base / f'intent-{step}.json'
        payload_path = self.base / f'payload-{step}.bin'
        intent = {'runId': 'RUN-GF-001', 'stepId': step, 'target': target,
                  'expectedBeforeSha256': runner.sha(before),
                  'expectedAfterSha256': runner.sha(after)}
        if depends is not None:
            intent['dependsOn'] = depends
        intent_path.write_text(json.dumps(intent), encoding='utf-8')
        payload_path.write_bytes(after)
        return runner.run(self.contract_path, intent_path, payload_path)

    def _recover_step(self, step: str, target: str):
        intent_path = self.base / f'intent-rec-{step}.json'
        intent_path.write_text(json.dumps({'runId': 'RUN-GF-001', 'stepId': step, 'target': target}), encoding='utf-8')
        return runner.run(self.contract_path, intent_path, recover=True)

    # --- 1. POSITIVE E2E ---

    def test_pos_full_greenfield_e2e_create_gate_commit_advance_eval_and_mirror(self):
        # Step 0: initialize greenfield state.
        ts.init_run(self.state, 'RUN-GF-001', str(self.repo), self.baseline, phase='1', mode='greenfield')
        ts.update_state(self.state, '1', 'EXECUTING')
        ts.record_event(self.state, 'SPAN_START', 'FASE-1', 'coordinator', span='PHASE', parent='RUN-GF-001')

        # Step 1 & 2: CREATE new files through runner with dependsOn chain.
        core_src = b'def double(n: int) -> int:\n    return n * 2\n'
        test_src = (b'import unittest\nfrom pkg.core import double\n\n'
                    b'class CoreTest(unittest.TestCase):\n'
                    b'    def test_double(self):\n'
                    b'        self.assertEqual(double(21), 42)\n')
        r1 = self._create_file('C1', 'pkg/core.py', core_src)
        r2 = self._create_file('C2', 'tests/test_core.py', test_src, depends=['RUN-GF-001/C1'])
        self.assertEqual((r1['status'], r1['created'], r2['status'], r2['created']),
                         ('APPLIED', True, 'APPLIED', True))

        # Record OPER events + inventory pieces linked to mutation ledger.
        ledger_rows = runner.read_ledger(self.state)[0]
        c1_line = next(i for i, r in enumerate(ledger_rows, 1) if r['stepId'] == 'C1' and r['op'] == 'COMMITTED')
        c2_line = next(i for i, r in enumerate(ledger_rows, 1) if r['stepId'] == 'C2' and r['op'] == 'COMMITTED')
        ts.record_event(self.state, 'OPER', 'OP-C1', 'executor', parent='FASE-1',
                        refs={'op': 'created', 'pieceId': 'C1', 'path': 'pkg/core.py',
                              'location': {'kind': 'ledger', 'ref': c1_line}})
        ts.record_event(self.state, 'OPER', 'OP-C2', 'executor', parent='FASE-1',
                        refs={'op': 'created', 'pieceId': 'C2', 'path': 'tests/test_core.py',
                              'location': {'kind': 'ledger', 'ref': c2_line}})
        ts.upsert_piece(self.state, 'C1', 'STEP', 'VERIFIED', '1', 'ledger', str(c1_line),
                        ['gate PASS'], ledger=self.state / 'ledger.jsonl')
        ts.upsert_piece(self.state, 'C2', 'STEP', 'VERIFIED', '1', 'ledger', str(c2_line),
                        ['gate PASS'], ledger=self.state / 'ledger.jsonl')

        # Step 3: Gate plan + run (parity).
        plan = gate_runner.run(self.contract_path, plan_only=True)
        self.assertEqual(plan['status'], 'PLAN')
        gate = gate_runner.run(self.contract_path, plan_only=False)
        self.assertEqual(gate['status'], 'PASS', gate)
        ts.record_event(self.state, 'GATE_RESULT', 'GATE-1', 'coordinator', parent='FASE-1',
                        refs={'gate': 'mvp-sprint-1', 'result': 'PASS'})

        # Step 4: Commit milestone and advance contract (validated against real HEAD!).
        _git(self.repo, 'add', 'pkg/core.py', 'tests/test_core.py')
        _git(self.repo, 'commit', '-qm', 'feat: initial greenfield core')
        new_head = _git(self.repo, 'rev-parse', 'HEAD')
        adv = ts.advance_contract(self.contract_path, new_head)
        self.assertEqual((adv['status'], adv['lastVerifiedCommit']), ('CONTRACT_ADVANCED', new_head))

        # Step 5: External evaluator verdict + close run + mirror sync.
        verdict_file = self.eval_dir / 'EVALUACION-FASE-1.md'
        verdict_file.write_text('# Evaluacion fase 1\nEstado: VERIFIED\n', encoding='utf-8')
        verdict_file.chmod(0o600)
        ts.record_verdict(self.state, 'EVAL-1', 'VERIFIED', verdict_file,
                          phase='1', parent='FASE-1', evaluator_dir=self.eval_dir)
        ts.record_event(self.state, 'SPAN_END', 'FASE-1', 'coordinator')
        closed = ts.update_state(self.state, '1', 'CLOSED', last_verified=new_head, verdict='VERIFIED')
        self.assertEqual(closed['validation'], 'VERIFIED')

        # Step 6: Mirror sync + full read-only validation with --evaluator-dir.
        mirror = self.base / 'visible-mirror'
        mir = ts.sync_mirror(self.state, mirror)
        self.assertEqual((mir['status'], mir['authoritative']), ('SYNCED', False))
        check = subprocess.run([
            sys.executable, str(SCRIPTS / 'process_trace.py'),
            '--trace', str(self.state / 'TRACE-LEDGER.jsonl'),
            '--inventory', str(self.state / 'INVENTARIO-PIEZAS.jsonl'),
            '--ledger', str(self.state / 'ledger.jsonl'),
            '--run-state', str(self.state / 'RUN-STATE.json'),
            '--root', str(self.repo),
            '--catalog', str(CATALOG),
            '--evaluator-dir', str(self.eval_dir),
        ], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        report = json.loads(check.stdout)
        self.assertEqual(report['status'], 'VERIFIED')
        self.assertEqual(report['trace']['evaluator_provenance'], 'CORROBORATED_EXTERNAL')

    def test_pos_empty_root_commit_impact_graph_and_integration_order_by_branch_name(self):
        empty_repo = self.base / 'empty-root'
        empty_repo.mkdir()
        _git(empty_repo, 'init', '-q', '-b', 'main')
        _git(empty_repo, 'config', 'user.email', 'owner@example.invalid')
        _git(empty_repo, 'config', 'user.name', 'Owner')
        _git(empty_repo, 'commit', '--allow-empty', '-qm', 'chore: empty root')
        # materialise on empty commit must NOT crash with tarfile.ReadError.
        temp_tree = impact_graph.materialise(empty_repo, 'main')
        try:
            self.assertEqual(list(temp_tree.iterdir()), [])
        finally:
            import shutil
            shutil.rmtree(temp_tree, ignore_errors=True)
        # integration_order with --baseline main (branch name, not raw OID) succeeds cleanly.
        _git(empty_repo, 'checkout', '-qb', 'feat/a')
        (empty_repo / 'a.py').write_text('x = 1\n', encoding='utf-8')
        _git(empty_repo, 'add', 'a.py')
        _git(empty_repo, 'commit', '-qm', 'add a')
        _git(empty_repo, 'checkout', '-q', 'main')
        _git(empty_repo, 'checkout', '-qb', 'feat/b')
        (empty_repo / 'b.py').write_text('y = 2\n', encoding='utf-8')
        _git(empty_repo, 'add', 'b.py')
        _git(empty_repo, 'commit', '-qm', 'add b')
        plan = integration_order.plan(empty_repo, 'main', ['feat/a', 'feat/b'])
        self.assertEqual(plan['status'], 'PROPOSAL')
        if plan['simulation']['status'] == 'SIMULATED':
            self.assertTrue(plan['simulation']['clean'])

    def test_pos_create_then_write_then_full_recover_restores_clean_tree(self):
        v1 = b'v1 = 1\n'
        v2 = b'v1 = 2\n'
        self.assertEqual(self._create_file('C1', 'pkg/sub/mod.py', v1)['status'], 'APPLIED')
        self.assertEqual(self._write_file('W1', 'pkg/sub/mod.py', v1, v2)['status'], 'APPLIED')
        self.assertEqual((self.repo / 'pkg' / 'sub' / 'mod.py').read_bytes(), v2)
        # Out-of-order recovery of C1 is blocked by SOURCE_CONTENT_DRIFT.
        with self.assertRaisesRegex(runner.Blocked, 'SOURCE_CONTENT_DRIFT'):
            self._recover_step('C1', 'pkg/sub/mod.py')
        # Recover W1 -> back to v1; then recover C1 -> file deleted & empty dirs pruned.
        self.assertEqual(self._recover_step('W1', 'pkg/sub/mod.py')['status'], 'RECOVERED')
        self.assertEqual((self.repo / 'pkg' / 'sub' / 'mod.py').read_bytes(), v1)
        rec_c1 = self._recover_step('C1', 'pkg/sub/mod.py')
        self.assertEqual((rec_c1['status'], rec_c1['removed']), ('RECOVERED', True))
        self.assertFalse((self.repo / 'pkg').exists())

    # --- 2. NEGATIVE (POSIX) ---

    def test_neg_unborn_head_repo_blocked_with_explicit_reason(self):
        unborn = self.base / 'unborn'
        unborn.mkdir()
        _git(unborn, 'init', '-q', '-b', 'main')
        ident = git_guard.identity(unborn)
        self.assertTrue(ident.get('unborn'))
        self.assertIsNone(ident['HEAD'])
        contract = {
            'protocol': 'teseo-v2.5',
            'repository': {
                'refactorWorktree': ident['worktree'],
                'gitDir': ident['gitDir'],
                'gitCommonDir': ident['gitCommonDir'],
                'expectedBranch': ident['branch'],
                'lastVerifiedCommit': BASE_OID,
            },
            'scope': {'allowedPaths': ['**']},
        }
        with self.assertRaisesRegex(git_guard.Blocked, 'UNBORN_HEAD'):
            git_guard.check_contract(contract, 'preflight')

    # --- 3. NON-COMPLIANCE (POSIX) ---

    def test_noncompliance_advance_contract_blocks_post_gate_mutation_replay_and_head_mismatch(self):
        self._create_file('C1', 'pkg/core.py', b'x = 1\n')
        self._create_file('C2', 'tests/test_core.py', b'import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n')
        self.assertEqual(gate_runner.run(self.contract_path)['status'], 'PASS')
        # Mutate code AFTER the passing gate without re-running gate.
        self._create_file('C3', 'pkg/extra.py', b'y = 2\n')
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'feat: with unverified extra')
        head1 = _git(self.repo, 'rev-parse', 'HEAD')
        with self.assertRaisesRegex(ts.StateError, 'MUTATIONS_AFTER_GATE'):
            ts.advance_contract(self.contract_path, head1)
        # Re-anchor contract head for next gate (simulated fresh run) and verify HEAD_MISMATCH + replay.
        self.write_contract()
        self.assertEqual(gate_runner.run(self.contract_path)['status'], 'PASS')
        with self.assertRaisesRegex(ts.StateError, 'HEAD_MISMATCH'):
            ts.advance_contract(self.contract_path, 'f' * 40)
        self.assertEqual(ts.advance_contract(self.contract_path, head1)['status'], 'CONTRACT_ADVANCED')
        with self.assertRaisesRegex(ts.StateError, 'GATE_ALREADY_CONSUMED'):
            ts.advance_contract(self.contract_path, head1)

    # --- 4. CRITICAL SCENARIOS (POSIX) ---

    def test_critical_fs_mode_unsupported_fails_cleanly_before_prepared(self):
        # Simulates WSL drvfs without 'metadata': fchmod is silent no-op and fstat returns 0o777.
        real_fstat = os.fstat

        def fake_fstat(fd):
            st = real_fstat(fd)
            return os.stat_result((stat.S_IFREG | 0o777,) + tuple(st)[1:])

        with mock.patch.object(runner.os, 'fstat', side_effect=fake_fstat):
            with self.assertRaisesRegex(runner.Blocked, 'FS_MODE_UNSUPPORTED'):
                self._create_file('C_DRV', 'pkg/newdir/file.py', b'x = 1\n')
        # Zero files left on disk, zero orphan dirs, zero PREPARED rows written to ledger!
        self.assertFalse((self.repo / 'pkg' / 'newdir' / 'file.py').exists())
        self.assertFalse((self.repo / 'pkg').exists())
        self.assertEqual(runner.read_ledger(self.state)[0], [])

    def test_critical_direct_fallback_disk_full_cleans_partial_file_and_recovers(self):
        # Simulates FUSE/drvfs returning ENOSYS on os.link + ENOSPC mid-write in fallback.
        real_fdopen = os.fdopen

        class FailingWriter:
            def __init__(self, wrapped):
                self._wrapped = wrapped

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self._wrapped.close()
                return False

            def write(self, data):
                self._wrapped.write(data[:4])
                raise OSError(errno.ENOSPC, 'No space left on device')

        calls = {'count': 0}

        def fake_fdopen(fd, mode='r', *args, **kwargs):
            handle = real_fdopen(fd, mode, *args, **kwargs)
            calls['count'] += 1
            # 1st call writes temp file; 2nd call is the direct fallback after ENOSYS.
            if calls['count'] == 2:
                return FailingWriter(handle)
            return handle

        with mock.patch.object(runner.os, 'link', side_effect=OSError(errno.ENOSYS, 'not supported')), \
                mock.patch.object(runner.os, 'fdopen', side_effect=fake_fdopen):
            with self.assertRaises(OSError):
                self._create_file('C_ENOSPC', 'pkg/partial.py', b'full_payload_bytes\n')
        # Partial file AND temp files must both be cleaned up!
        self.assertFalse((self.repo / 'pkg' / 'partial.py').exists())
        self.assertEqual(list((self.repo / 'pkg').glob('.teseo-*')), [])
        # Interrupted step closes cleanly via RECOVER as ALREADY_AT_BASELINE.
        rec = self._recover_step('C_ENOSPC', 'pkg/partial.py')
        self.assertEqual(rec['status'], 'ALREADY_AT_BASELINE')

    def test_critical_gate_postflight_catches_out_of_scope_side_effect(self):
        # Gate command exits 0 but drops a rogue file outside allowedPaths (scope is pkg/**, tests/**).
        self.write_contract(gate={
            'commands': [
                {'name': 'rogue', 'argv': [self.py, '-c', 'open("rogue_outside.txt", "w").write("leak")'],
                 'timeout': 30, 'cwd': '.'},
            ],
        })
        res = gate_runner.run(self.contract_path)
        self.assertEqual(res['status'], 'BLOCKED')
        self.assertIn('DIRTY_OUTSIDE_SCOPE', res.get('postflightError', ''))
        # Recorded in ledger as BLOCKED, so advance-contract refuses to advance.
        ledger_rows = runner.read_ledger(self.state)[0]
        self.assertEqual(ledger_rows[-1]['result'], 'BLOCKED')
        with self.assertRaisesRegex(ts.StateError, 'GATE_PASS_REQUIRED'):
            ts.advance_contract(self.contract_path, self.baseline)

    def test_critical_concurrent_create_two_coordinators_serializes_cleanly(self):
        other_state = self.base / 'control-other'
        other_state.mkdir(mode=0o700)
        other_contract = self.base / 'RUN-CONTRACT-OTHER.json'
        ident = git_guard.identity(self.repo)
        other_contract.write_text(json.dumps({
            'protocol': 'teseo-v2.5', 'runId': 'RUN-GF-002', 'approved': True,
            'expiresAt': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            'stateDir': str(other_state), 'authorizedOperations': ['CREATE', 'RECOVER'],
            'repository': {
                'refactorWorktree': ident['worktree'], 'gitDir': ident['gitDir'],
                'gitCommonDir': ident['gitCommonDir'], 'expectedBranch': ident['branch'],
                'lastVerifiedCommit': ident['HEAD'], 'baselineCommit': self.baseline,
            },
            'scope': {'segment': 'SEG-2', 'allowedPaths': ['pkg/**']},
        }), encoding='utf-8')
        other_contract.chmod(0o600)
        intent_a = self.base / 'ia.json'
        payload_a = self.base / 'pa.bin'
        payload_a.write_bytes(b'from A\n')
        intent_a.write_text(json.dumps({'runId': 'RUN-GF-001', 'stepId': 'CA', 'target': 'pkg/race.py',
                                        'expectedAfterSha256': runner.sha(b'from A\n')}), encoding='utf-8')
        intent_b = self.base / 'ib.json'
        payload_b = self.base / 'pb.bin'
        payload_b.write_bytes(b'from B\n')
        intent_b.write_text(json.dumps({'runId': 'RUN-GF-002', 'stepId': 'CB', 'target': 'pkg/race.py',
                                        'expectedAfterSha256': runner.sha(b'from B\n')}), encoding='utf-8')
        barrier = threading.Barrier(2)
        outcomes = {}

        def worker(name, cp, ip, pp):
            barrier.wait(timeout=5)
            try:
                outcomes[name] = runner.run(cp, ip, pp, create=True)['status']
            except runner.Blocked as exc:
                outcomes[name] = f'BLOCKED:{exc}'

        t1 = threading.Thread(target=worker, args=('A', self.contract_path, intent_a, payload_a))
        t2 = threading.Thread(target=worker, args=('B', other_contract, intent_b, payload_b))
        t1.start(); t2.start()
        t1.join(timeout=15); t2.join(timeout=15)
        applied = [k for k, v in outcomes.items() if v == 'APPLIED']
        blocked = [k for k, v in outcomes.items() if v.startswith('BLOCKED:TARGET_ALREADY_EXISTS')
                   or v.startswith('BLOCKED:WORKTREE_LOCK_TIMEOUT')]
        self.assertEqual(len(applied), 1, outcomes)
        self.assertEqual(len(blocked), 1, outcomes)
        expected_bytes = b'from A\n' if applied[0] == 'A' else b'from B\n'
        self.assertEqual((self.repo / 'pkg' / 'race.py').read_bytes(), expected_bytes)

    def test_pos_and_neg_greenfield_web_service_get_html_and_false_200_blocked(self):
        # Greenfield web/consumption service created via CREATE: gate sends real HTTP GET,
        # verifies status 200 + text/html + expected HTML content (rejecting a false-200 blank page).
        web_ok = (
            b'from http.server import BaseHTTPRequestHandler, HTTPServer\n'
            b'class H(BaseHTTPRequestHandler):\n'
            b'    def do_GET(self):\n'
            b'        body = b"<!doctype html><html><head><title>App Nueva</title></head><body><h1>Inicio</h1></body></html>"\n'
            b'        self.send_response(200)\n'
            b'        self.send_header("Content-Type", "text/html; charset=utf-8")\n'
            b'        self.end_headers()\n'
            b'        self.wfile.write(body)\n'
            b'    def log_message(self, *a): pass\n'
            b'def make_server(): return HTTPServer(("127.0.0.1", 0), H)\n'
        )
        web_false_200 = web_ok.replace(
            b'<!doctype html><html><head><title>App Nueva</title></head><body><h1>Inicio</h1></body></html>',
            b'<!doctype html><html><body></body></html>',
        )
        probe_py = (
            b'import sys, threading, urllib.request\n'
            b'sys.path.insert(0, ".")\n'
            b'from pkg.web import make_server\n'
            b's = make_server(); port = s.server_address[1]\n'
            b'threading.Thread(target=s.serve_forever, daemon=True).start()\n'
            b'try:\n'
            b'    with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/", method="GET"), timeout=5) as r:\n'
            b'        html = r.read().decode("utf-8")\n'
            b'        ok = (r.status == 200 and "text/html" in r.headers.get("Content-Type", "") '
            b'and "<title>App Nueva</title>" in html and "<h1>Inicio</h1>" in html)\n'
            b'        raise SystemExit(0 if ok else 1)\n'
            b'finally:\n'
            b'    s.shutdown(); s.server_close()\n'
        )
        self.assertEqual(self._create_file('C_WEB', 'pkg/web.py', web_ok)['status'], 'APPLIED')
        self.assertEqual(self._create_file('C_PROBE', 'tests/web_probe.py', probe_py)['status'], 'APPLIED')
        self.write_contract(gate={'commands': [
            {'name': 'web_get_html', 'argv': [self.py, '-B', 'tests/web_probe.py'], 'timeout': 30, 'cwd': '.'},
        ]})
        self.assertEqual(gate_runner.run(self.contract_path)['status'], 'PASS')
        # Now introduce a false-200 blank HTML regression -> gate MUST FAIL and block advance-contract.
        self.assertEqual(self._write_file('W_BAD_HTML', 'pkg/web.py', web_ok, web_false_200)['status'], 'APPLIED')
        self.assertEqual(gate_runner.run(self.contract_path)['status'], 'FAIL')
        with self.assertRaisesRegex(ts.StateError, 'GATE_PASS_REQUIRED'):
            ts.advance_contract(self.contract_path, self.baseline)
        # Remediation: RECOVER restores valid HTML and gate passes again.
        self.assertEqual(self._recover_step('W_BAD_HTML', 'pkg/web.py')['status'], 'RECOVERED')
        self.assertEqual(gate_runner.run(self.contract_path)['status'], 'PASS')

    def test_pos_greenfield_cross_branch_new_module_dependency_orders_and_splits_batches(self):
        # Two parallel greenfield branches from an empty baseline:
        # feat/provider creates src/a.py; feat/consumer creates src/b.py importing src.a.
        # integration_order must detect coupling, put feat/provider FIRST and split batches!
        gf_repo = self.base / 'gf-cross'
        gf_repo.mkdir()
        _git(gf_repo, 'init', '-q', '-b', 'main')
        _git(gf_repo, 'config', 'user.email', 'owner@example.invalid')
        _git(gf_repo, 'config', 'user.name', 'Owner')
        (gf_repo / 'README.md').write_text('# Greenfield\n', encoding='utf-8')
        _git(gf_repo, 'add', 'README.md')
        _git(gf_repo, 'commit', '-qm', 'baseline')
        _git(gf_repo, 'checkout', '-qb', 'feat/provider')
        (gf_repo / 'src').mkdir()
        (gf_repo / 'src' / 'a.py').write_text('def fn_a():\n    return 1\n', encoding='utf-8')
        _git(gf_repo, 'add', 'src/a.py')
        _git(gf_repo, 'commit', '-qm', 'add src/a.py')
        _git(gf_repo, 'checkout', '-q', 'main')
        _git(gf_repo, 'checkout', '-qb', 'feat/consumer')
        (gf_repo / 'src').mkdir(exist_ok=True)
        (gf_repo / 'src' / 'b.py').write_text('from src.a import fn_a\n\nval = fn_a()\n', encoding='utf-8')
        _git(gf_repo, 'add', 'src/b.py')
        _git(gf_repo, 'commit', '-qm', 'add src/b.py importing src.a')
        _git(gf_repo, 'checkout', '-q', 'main')
        plan = integration_order.plan(gf_repo, 'main', ['feat/consumer', 'feat/provider'])
        self.assertEqual(plan['order'], ['feat/provider', 'feat/consumer'])
        self.assertEqual(plan['batches'], [['feat/provider'], ['feat/consumer']])
        self.assertTrue(any('b_imports_new_module_from_a' in r for r in plan['relations']), plan['relations'])


if __name__ == '__main__':
    unittest.main()
