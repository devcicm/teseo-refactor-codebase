"""Process trace, spans and piece inventory, on synthetic records."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import process_trace as pt  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
T0, T1, T2, T3 = ('2026-11-29T10:00:00+00:00', '2026-11-29T10:01:00+00:00',
                  '2026-11-29T10:02:00+00:00', '2026-11-29T10:03:00+00:00')


def root():
    return {'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'}


def chain(rows):
    """Fill prev/hash like the runner does, so tests write the same wire format."""
    head = None
    for row in rows:
        if head is not None:
            row['prev'] = head
        head = pt.row_digest(row)
        row['hash'] = head
    return rows


def run_events():
    return [
        {'ts': T0, 'traceId': 'RUN-1', 'spanId': 'RUN-1', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
        {'ts': T0, 'traceId': 'RUN-1', 'spanId': 'PHASE-4', 'parent': 'RUN-1', 'event': 'SPAN_START', 'span': 'PHASE', 'role': 'coordinator'},
        {'ts': T0, 'traceId': 'RUN-1', 'spanId': 'SPRINT-2', 'parent': 'PHASE-4', 'event': 'SPAN_START', 'span': 'SPRINT', 'role': 'coordinator'},
        {'ts': T1, 'traceId': 'RUN-1', 'spanId': 'STEP-7', 'parent': 'SPRINT-2', 'event': 'SPAN_START', 'span': 'STEP', 'role': 'executor'},
        {'ts': T2, 'traceId': 'RUN-1', 'spanId': 'STEP-7', 'event': 'SPAN_END', 'role': 'executor',
         'metrics': {'files': 1, 'parity': 1}},
        {'ts': T3, 'traceId': 'RUN-1', 'spanId': 'SPRINT-2', 'event': 'SPAN_END', 'role': 'coordinator'},
        {'ts': T3, 'traceId': 'RUN-1', 'spanId': 'EVAL-PHASE-4', 'event': 'EVAL_VERDICT', 'role': 'evaluator',
         'refs': {'verdict': 'VERIFIED', 'phase': '4'}},
        {'ts': T3, 'traceId': 'RUN-1', 'spanId': 'PHASE-4', 'event': 'SPAN_END', 'role': 'coordinator'},
    ]


def write_jsonl(path, rows, chained=True):
    rows = chain(rows) if chained else rows
    path.write_text(''.join(json.dumps(r, sort_keys=True) + '\n' for r in rows), encoding='utf-8')
    return path


class TraceTests(unittest.TestCase):
    def test_a_well_formed_run_is_verified(self):
        with tempfile.TemporaryDirectory() as td:
            trace = write_jsonl(Path(td) / 'trace.jsonl', run_events())
            result = pt.validate_trace(pt.read_events(trace)[0])
            self.assertEqual(result['status'], 'VERIFIED')
            self.assertEqual(result['spans'], {'PHASE': 1, 'SPRINT': 1, 'STEP': 1})
            self.assertEqual(result['verdicts'], [{'span': 'EVAL-PHASE-4', 'verdict': 'VERIFIED', 'ts': T3}])
            self.assertEqual(result['durations_seconds']['STEP-7'], 60.0)
            self.assertEqual(result['spans_open'], [])

    def test_tampering_and_removal_are_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            events = run_events()
            tampered = write_jsonl(Path(td) / 't.jsonl', events)
            text = tampered.read_text(encoding='utf-8').replace('"files": 1', '"files": 9')
            tampered.write_text(text, encoding='utf-8')
            result = pt.validate_trace(pt.read_events(tampered)[0])
            self.assertEqual(result['status'], 'BLOCKED')
            self.assertTrue(any(p.endswith(':TAMPERED') for p in result['problems']))
            removed = write_jsonl(Path(td) / 'r.jsonl', events)
            lines = removed.read_text(encoding='utf-8').splitlines()
            removed.write_text('\n'.join(lines[:3] + lines[4:]) + '\n', encoding='utf-8')
            result = pt.validate_trace(pt.read_events(removed)[0])
            self.assertTrue(any(':CHAIN_BROKEN' in p for p in result['problems']))

    def test_structure_errors(self):
        cases = {
            'END_WITHOUT_START': [{'ts': T0, 'traceId': 'R', 'spanId': 'x', 'event': 'SPAN_END', 'role': 'executor'}],
            'ORPHAN_SPAN': [{'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
                            {'ts': T0, 'traceId': 'R', 'spanId': 'y', 'parent': 'nope', 'event': 'SPAN_START', 'span': 'STEP', 'role': 'executor'}],
            'TIMESTAMP_BACKWARDS': [{'ts': T1, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
                                    {'ts': T0, 'traceId': 'R', 'spanId': 'y', 'parent': 'R', 'event': 'SPAN_START', 'span': 'STEP', 'role': 'executor'}],
            'VERDICT_NOT_INDEPENDENT': [{'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
                                        {'ts': T1, 'traceId': 'R', 'spanId': 'v', 'event': 'EVAL_VERDICT', 'role': 'executor',
                                         'refs': {'verdict': 'VERIFIED'}}],
            'BAD_METRICS': [{'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator',
                             'metrics': {'cost': 'mucho'}}],
            'INCOMPLETE_GATE': [{'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
                                {'ts': T1, 'traceId': 'R', 'spanId': 'g', 'event': 'GATE_RESULT', 'role': 'coordinator', 'refs': {}}],
        }
        for label, events in cases.items():
            with self.subTest(label):
                result = pt.validate_trace(chain(events))
                self.assertEqual(result['status'], 'BLOCKED', result)
                self.assertTrue(any(label in p for p in result['problems']), result['problems'])

    def test_unclosed_children_and_open_spans(self):
        events = [
            {'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
            {'ts': T0, 'traceId': 'R', 'spanId': 'phase', 'parent': 'R', 'event': 'SPAN_START', 'span': 'PHASE', 'role': 'coordinator'},
            {'ts': T1, 'traceId': 'R', 'spanId': 'step', 'parent': 'phase', 'event': 'SPAN_START', 'span': 'STEP', 'role': 'executor'},
            {'ts': T2, 'traceId': 'R', 'spanId': 'phase', 'event': 'SPAN_END', 'role': 'coordinator'},
        ]
        result = pt.validate_trace(chain(events))
        self.assertTrue(any(':UNCLOSED_CHILDREN:' in p for p in result['problems']))
        open_only = [e for e in run_events() if e['event'] != 'SPAN_END']
        result = pt.validate_trace(chain(open_only))
        self.assertEqual(result['status'], 'PARTIAL')
        self.assertTrue(any(w.startswith('UNCLOSED_SPANS:') for w in result['warnings']))

    def test_torn_tail_is_a_warning_and_the_validator_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            trace = write_jsonl(Path(td) / 'trace.jsonl', run_events())
            with trace.open('a', encoding='utf-8') as handle:
                handle.write('{"ts": "2026-11-29T10:0')  # crash mid-append
            before = trace.read_bytes()
            rows, warnings = pt.read_events(trace)
            result = pt.validate_trace(rows)
            self.assertEqual(result['status'], 'VERIFIED')  # the torn tail is not part of the chain
            self.assertIn('8:TORN_TAIL_IGNORED', result['warnings'] + warnings)
            self.assertEqual(trace.read_bytes(), before)  # read-only: nothing truncated here


class InventoryTests(unittest.TestCase):
    def ledger_fixture(self, td):
        ledger = Path(td) / 'ledger.jsonl'
        rows = [
            {'runId': 'RUN-1', 'stepId': 'STEP-7', 'op': 'PREPARED', 'target': 'src/a.py'},
            {'runId': 'RUN-1', 'stepId': 'STEP-7', 'op': 'COMMITTED', 'target': 'src/a.py'},
            {'runId': 'RUN-1', 'stepId': 'STEP-8', 'op': 'RECOVER', 'target': 'src/b.py'},
        ]
        ledger.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
        return ledger, rows

    def test_placed_pieces_are_verified_with_the_ledger_cross_check(self):
        with tempfile.TemporaryDirectory() as td:
            ledger, _ = self.ledger_fixture(td)
            rows = [
                {'pieceId': 'N-05#3', 'kind': 'FINDING', 'state': 'CONFIRMED', 'phase': '2',
                 'location': {'kind': 'doc', 'ref': 'HALLAZGOS.md#n05'}, 'evidence': ['src/a.py:12']},
                {'pieceId': 'STEP-7', 'kind': 'STEP', 'state': 'APPLIED', 'phase': '4',
                 'location': {'kind': 'ledger', 'ref': 2}, 'evidence': ['ledger:2']},
                {'pieceId': 'STEP-8', 'kind': 'STEP', 'state': 'RECOVERED', 'phase': '4',
                 'location': {'kind': 'ledger', 'ref': 3}, 'evidence': ['ledger:3']},
                {'pieceId': 'B-2', 'kind': 'BATCH', 'state': 'INTEGRATED', 'phase': '4',
                 'location': {'kind': 'commit', 'ref': 'a' * 40}, 'evidence': ['gate PASS']},
                {'pieceId': 'SEG-1', 'kind': 'SEGMENT', 'state': 'PLANNED', 'phase': '3'},  # planned: no shelf yet
            ]
            result = pt.validate_inventory(rows, ledger=ledger)
            self.assertEqual(result['status'], 'VERIFIED', result['problems'])

    def test_the_shelf_rules_are_enforced(self):
        base = {'kind': 'STEP', 'phase': '4', 'evidence': ['x']}
        cases = {
            'applied without a shelf': {'pieceId': 'S1', **base, 'state': 'APPLIED'},
            'applied with a bad commit ref': {'pieceId': 'S1', **base, 'state': 'APPLIED',
                                              'location': {'kind': 'commit', 'ref': 'zz'}},
            'applied with a path escape': {'pieceId': 'S1', **base, 'state': 'APPLIED',
                                           'location': {'kind': 'path', 'ref': '../outside'}},
            'confirmed without evidence': {'pieceId': 'F1', 'kind': 'FINDING', 'state': 'CONFIRMED', 'phase': '2',
                                           'location': {'kind': 'doc', 'ref': 'H.md'}},
            'unknown state': {'pieceId': 'S1', **base, 'state': 'SHIPPED',
                              'location': {'kind': 'commit', 'ref': 'a' * 40}},
            'unknown kind': {'pieceId': 'X1', 'kind': 'COOKIE', 'state': 'PLANNED', 'phase': '4'},
            'bad phase': {'pieceId': 'S1', **base, 'state': 'APPLIED', 'phase': 'sprint two',
                          'location': {'kind': 'commit', 'ref': 'a' * 40}},
            'duplicate piece': {'pieceId': 'S1', **base, 'state': 'APPLIED',
                                'location': {'kind': 'commit', 'ref': 'b' * 40}},
        }
        for label, row in cases.items():
            with self.subTest(label):
                rows = [{'pieceId': 'S0', 'kind': 'STEP', 'state': 'PLANNED', 'phase': '3'}, row]
                if label == 'duplicate piece':
                    rows = [row, row]
                result = pt.validate_inventory(rows)
                self.assertEqual(result['status'], 'BLOCKED', result)

    def test_ledger_mismatches_are_named(self):
        with tempfile.TemporaryDirectory() as td:
            ledger, _ = self.ledger_fixture(td)
            wrong_line = {'pieceId': 'STEP-9', 'kind': 'STEP', 'state': 'APPLIED', 'phase': '4',
                          'location': {'kind': 'ledger', 'ref': 99}, 'evidence': ['x']}
            wrong_op = {'pieceId': 'STEP-7', 'kind': 'STEP', 'state': 'RECOVERED', 'phase': '4',
                        'location': {'kind': 'ledger', 'ref': 2}, 'evidence': ['x']}
            result = pt.validate_inventory([wrong_line, wrong_op], ledger=ledger)
            problems = result['problems']
            self.assertTrue(any(p.endswith(':LEDGER_LINE_MISSING') for p in problems))
            self.assertTrue(any(p.endswith(':LEDGER_MISMATCH') for p in problems))

    def test_path_locations_are_checked_against_a_checkout(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'docs').mkdir()
            (root / 'docs' / 'AS-BUILT.md').write_text('x', encoding='utf-8')
            there = {'pieceId': 'D1', 'kind': 'DOC', 'state': 'FINAL', 'phase': '5',
                     'location': {'kind': 'path', 'ref': 'docs/AS-BUILT.md'}, 'evidence': ['x']}
            missing = {'pieceId': 'D2', 'kind': 'DOC', 'state': 'FINAL', 'phase': '5',
                       'location': {'kind': 'path', 'ref': 'docs/GONE.md'}, 'evidence': ['x']}
            self.assertEqual(pt.validate_inventory([there], root=root)['status'], 'VERIFIED')
            result = pt.validate_inventory([there, missing], root=root)
            self.assertTrue(any(p.endswith(':LOCATION_MISSING') for p in result['problems']))

    def test_cli_combines_both_and_answers_by_status(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            trace = write_jsonl(d / 'trace.jsonl', run_events())
            ledger, _ = self.ledger_fixture(td)
            inventory = write_jsonl(d / 'inv.jsonl', [
                {'pieceId': 'STEP-7', 'kind': 'STEP', 'state': 'APPLIED', 'phase': '4',
                 'location': {'kind': 'ledger', 'ref': 2}, 'evidence': ['ledger:2']}], chained=False)
            process = subprocess.run([sys.executable, str(SCRIPTS / 'process_trace.py'), '--trace', str(trace),
                                      '--inventory', str(inventory), '--ledger', str(ledger)],
                                     capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            report = json.loads(process.stdout)
            self.assertEqual((report['trace']['status'], report['inventory']['status']), ('VERIFIED', 'VERIFIED'))
            broken = write_jsonl(d / 'broken.jsonl', run_events())
            lines = broken.read_text(encoding='utf-8').splitlines()
            broken.write_text('\n'.join(lines[1:]) + '\n', encoding='utf-8')  # root removed: chain broken
            process = subprocess.run([sys.executable, str(SCRIPTS / 'process_trace.py'), '--trace', str(broken)],
                                     capture_output=True, text=True)
            self.assertEqual(process.returncode, 1)
            self.assertEqual(json.loads(process.stdout)['trace']['status'], 'BLOCKED')
            process = subprocess.run([sys.executable, str(SCRIPTS / 'process_trace.py')], capture_output=True, text=True)
            self.assertEqual(process.returncode, 2)


    def test_operations_declare_reference_and_location(self):
        # Every file operation declares, at the moment it happens, which piece it
        # serves and where the file lives.
        def oper(**refs):
            return {'ts': T1, 'traceId': 'R', 'spanId': 's', 'event': 'OPER', 'role': 'executor', 'refs': refs}
        ok = oper(op='edited', pieceId='STEP-7', path='docs/AS-BUILT.md',
                  location={'kind': 'path', 'ref': 'docs/AS-BUILT.md'})
        self.assertEqual(pt.validate_trace(chain([root(), ok]))['status'], 'VERIFIED')
        cases = {'no piece': {'op': 'edited', 'path': 'x', 'location': {'kind': 'path', 'ref': 'x'}},
                 'no path': {'op': 'edited', 'pieceId': 'S', 'location': {'kind': 'path', 'ref': 'x'}},
                 'bad op': {'op': 'moved', 'pieceId': 'S', 'path': 'x', 'location': {'kind': 'path', 'ref': 'x'}},
                 'bad location': {'op': 'edited', 'pieceId': 'S', 'path': 'x', 'location': {'kind': 'commit', 'ref': 'zz'}}}
        for label, refs in cases.items():
            with self.subTest(label):
                result = pt.validate_trace(chain([root(), oper(**refs)]))
                self.assertEqual(result['status'], 'BLOCKED', result['problems'])

    def test_incidents_are_annotated_classified_and_closed_with_cause(self):
        def incident(refs):
            return {'ts': T2, 'traceId': 'R', 'spanId': 'i', 'event': 'INCIDENT', 'role': 'executor', 'refs': refs}
        catalog = {'PARIDAD', 'ENTORNO'}
        closed = incident({'type': 'PARIDAD', 'problem': 'run.sh acabó en 0600', 'cause': 'el temporal no heredaba el modo',
                           'solution': 'escribir con fchmod al modo del reemplazado', 'status': 'CLOSED',
                           'pieceId': 'STEP-7'})
        self.assertEqual(pt.validate_trace(chain([root(), closed]), catalog)['status'], 'VERIFIED')
        open_ok = incident({'type': 'ENTORNO', 'problem': 'flaky en el CI', 'status': 'OPEN'})
        self.assertEqual(pt.validate_trace(chain([root(), open_ok]), catalog)['status'], 'VERIFIED')
        cases = {
            'TYPE_NOT_IN_CATALOG': {'type': 'COSAS', 'problem': 'x', 'status': 'OPEN'},
            'INCIDENT_WITHOUT_TYPE': {'problem': 'x', 'status': 'OPEN'},
            'INCIDENT_WITHOUT_PROBLEM': {'type': 'PARIDAD', 'status': 'OPEN'},
            'BAD_INCIDENT_STATUS': {'type': 'PARIDAD', 'problem': 'x', 'status': 'SOLVED'},
            'INCIDENT_WITHOUT_SOLUTION': {'type': 'PARIDAD', 'problem': 'x', 'status': 'MITIGATED'},
            'INCIDENT_WITHOUT_CAUSE': {'type': 'PARIDAD', 'problem': 'x', 'solution': 'y', 'status': 'CLOSED'},
        }
        for label, refs in cases.items():
            with self.subTest(label):
                result = pt.validate_trace(chain([root(), incident(refs)]), catalog)
                self.assertEqual(result['status'], 'BLOCKED', result['problems'])
                self.assertTrue(any(label in p for p in result['problems']), result['problems'])

    def test_patterns_surface_in_the_summary(self):
        def incident(kind, status='CLOSED'):
            return {'ts': T2, 'traceId': 'R', 'spanId': f'i{kind}{status}', 'event': 'INCIDENT', 'role': 'executor',
                    'refs': {'type': kind, 'problem': 'x', 'cause': 'y', 'solution': 'z', 'status': status}}
        events = [root(), incident('PARIDAD'), incident('PARIDAD'), incident('ENTORNO'),
                  incident('ENTORNO', 'OPEN')]
        result = pt.validate_trace(chain(events), {'PARIDAD', 'ENTORNO'})
        self.assertEqual(result['incidents']['by_type'], {'PARIDAD': 2, 'ENTORNO': 2})
        self.assertEqual(result['incidents']['recurring_types'], ['ENTORNO', 'PARIDAD'])
        self.assertEqual(result['incidents']['open'], 1)  # the vigilated list for the next retrospective

    def test_the_catalog_itself_is_validated(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            good = d / 'catalog.json'
            good.write_text(json.dumps({'types': [{'id': 'PARIDAD', 'nombre': 'n', 'prevencion': 'p'}]}), encoding='utf-8')
            self.assertEqual(pt.load_catalog(good), {'PARIDAD'})
            for label, text in (('no types', '{"types": []}'),
                                ('incomplete type', '{"types": [{"id": "X", "nombre": "n"}]}'),
                                ('duplicate id', '{"types": [{"id": "X", "nombre": "n", "prevencion": "p"},'
                                                 '{"id": "X", "nombre": "n", "prevencion": "p"}]}')):
                with self.subTest(label):
                    bad = d / 'bad.json'
                    bad.write_text(text, encoding='utf-8')
                    with self.assertRaisesRegex(pt.ContractError, 'BAD_CATALOG'):
                        pt.load_catalog(bad)

    def test_cli_checks_incident_types_against_the_catalog(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            catalog = d / 'catalog.json'
            catalog.write_text(json.dumps({'types': [{'id': 'PARIDAD', 'nombre': 'n', 'prevencion': 'p'}]}), encoding='utf-8')
            def trace_with_type(type_id):
                path = d / f'trace-{type_id}.jsonl'
                write_jsonl(path, chain([root(), {'ts': T1, 'traceId': 'R', 'spanId': 'i', 'event': 'INCIDENT',
                                                  'role': 'executor',
                                                  'refs': {'type': type_id, 'problem': 'x', 'status': 'OPEN'}}]))
                return path
            process = subprocess.run([sys.executable, str(SCRIPTS / 'process_trace.py'), '--trace',
                                      str(trace_with_type('PARIDAD')), '--catalog', str(catalog)],
                                     capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            report = json.loads(process.stdout)
            self.assertEqual(report['trace']['incidents']['by_type'], {'PARIDAD': 1})
            process = subprocess.run([sys.executable, str(SCRIPTS / 'process_trace.py'), '--trace',
                                      str(trace_with_type('COSAS')), '--catalog', str(catalog)],
                                     capture_output=True, text=True)
            self.assertEqual(process.returncode, 1)
            self.assertTrue(any('TYPE_NOT_IN_CATALOG' in p for p in json.loads(process.stdout)['trace']['problems']))
            bad = d / 'bad.json'
            bad.write_text('{"types": [{"id": "X"}]}', encoding='utf-8')
            process = subprocess.run([sys.executable, str(SCRIPTS / 'process_trace.py'), '--trace',
                                      str(trace_with_type('PARIDAD')), '--catalog', str(bad)],
                                     capture_output=True, text=True)
            self.assertEqual((process.returncode, json.loads(process.stdout)['reason']), (2, 'BAD_CATALOG'))


class RunStateTests(unittest.TestCase):
    def state(self, **overrides):
        base = {'version': 'teseo-run-state-v1', 'runId': 'RUN-1', 'phase': '4',
                'status': 'EXECUTING', 'baselineCommit': 'a' * 40, 'lastVerifiedCommit': 'b' * 40,
                'worktree': '/worktrees/RUN-1', 'updatedAt': '2026-11-29T10:00:00+00:00',
                'pending': []}
        base.update(overrides)
        return base

    def inventory_row(self, piece_id, state='PLANNED'):
        return {'pieceId': piece_id, 'kind': 'STEP', 'state': state, 'phase': '4'}

    def test_a_well_formed_snapshot_is_verified(self):
        result = pt.validate_run_state(self.state())
        self.assertEqual(result['status'], 'VERIFIED')

    def test_bad_shapes_are_blocked(self):
        cases = {'version': {'version': 'v0'}, 'runId': {'runId': ''}, 'phase': {'phase': 'sprint 2'},
                 'status': {'status': 'WORKING'}, 'baseline': {'baselineCommit': 'zz'},
                 'updated': {'updatedAt': 'yesterday'}}
        for label, overrides in cases.items():
            with self.subTest(label):
                result = pt.validate_run_state(self.state(**overrides))
                self.assertEqual(result['status'], 'BLOCKED', result['problems'])

    def test_pending_pieces_must_be_on_the_shelf_and_open(self):
        pending = [{'pieceId': 'STEP-9', 'why': 'espera veredicto del evaluador'}]
        result = pt.validate_run_state(self.state(pending=pending),
                                       inventory_rows=[self.inventory_row('STEP-9')])
        self.assertEqual((result['status'], result['pending']), ('VERIFIED', 1))
        result = pt.validate_run_state(self.state(pending=pending), inventory_rows=[])
        self.assertTrue(any('PIECE_NOT_ON_SHELF' in p for p in result['problems']))
        result = pt.validate_run_state(self.state(pending=pending),
                                       inventory_rows=[self.inventory_row('STEP-9', 'VERIFIED')])
        self.assertEqual(result['status'], 'PARTIAL')
        self.assertTrue(any('STALE_PIECE:VERIFIED' in w for w in result['warnings']))

    def test_the_snapshot_and_the_trace_must_tell_one_tale(self):
        rows = chain(run_events())  # traceId RUN-1
        result = pt.validate_run_state(self.state(), trace_rows=rows)
        self.assertEqual(result['status'], 'VERIFIED')
        result = pt.validate_run_state(self.state(runId='RUN-OTHER'), trace_rows=rows)
        self.assertTrue(any('TRACE_RUN_ID_MISMATCH' in p for p in result['problems']))

    def test_pending_verification_without_deadline_is_a_warning(self):
        result = pt.validate_run_state(self.state(status='PENDING_VERIFICATION'))
        self.assertEqual(result['status'], 'PARTIAL')
        self.assertIn('PENDING_WITHOUT_DEADLINE', result['warnings'])
        result = pt.validate_run_state(self.state(status='PENDING_VERIFICATION', verdictDueAt='2026-12-01T00:00:00+00:00'))
        self.assertEqual(result['status'], 'VERIFIED')

    def test_cli_validates_the_snapshot_with_the_inventory(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            snapshot = d / 'run-state.json'
            snapshot.write_text(json.dumps(self.state(pending=[{'pieceId': 'STEP-9', 'why': 'x'}])), encoding='utf-8')
            inventory = d / 'inv.jsonl'
            inventory.write_text(json.dumps(self.inventory_row('STEP-9')) + '\n', encoding='utf-8')
            process = subprocess.run([sys.executable, str(SCRIPTS / 'process_trace.py'), '--run-state', str(snapshot),
                                      '--inventory', str(inventory)], capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            report = json.loads(process.stdout)
            self.assertEqual((report['status'], report['run_state']['pending']), ('VERIFIED', 1))
            orphan = d / 'orphan.jsonl'
            orphan.write_text(json.dumps(self.inventory_row('OTHER')) + '\n', encoding='utf-8')
            process = subprocess.run([sys.executable, str(SCRIPTS / 'process_trace.py'), '--run-state', str(snapshot),
                                      '--inventory', str(orphan)], capture_output=True, text=True)
            self.assertEqual(process.returncode, 1)
            self.assertTrue(any('PIECE_NOT_ON_SHELF' in p for p in json.loads(process.stdout)['run_state']['problems']))

    def test_evaluator_dir_corroborates_external_verdict_and_rejects_tampering(self):
        import hashlib
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            state_dir = d / 'state'
            eval_dir = d / 'evaluator'
            wt_dir = d / 'worktree'
            state_dir.mkdir()
            eval_dir.mkdir()
            wt_dir.mkdir()
            verdict_file = eval_dir / 'EVALUACION-FASE-4.md'
            verdict_file.write_text('# Veredicto fase 4: VERIFIED\n', encoding='utf-8')
            digest = hashlib.sha256(verdict_file.read_bytes()).hexdigest()
            events = run_events()
            events[6]['refs'] = {'verdict': 'VERIFIED', 'phase': '4',
                                 'verdictFile': verdict_file.name, 'verdictSha256': digest}
            trace_path = write_jsonl(state_dir / 'TRACE-LEDGER.jsonl', events)
            # Valid external corroboration.
            res = pt.validate_trace(pt.read_events(trace_path)[0], evaluator_dir=eval_dir,
                                    root=wt_dir, trace_path=trace_path)
            self.assertEqual(res['status'], 'VERIFIED', res)
            self.assertEqual(res['evaluator_provenance'], 'CORROBORATED_EXTERNAL')
            # Same directory as trace is blocked (no separation of duties).
            same = pt.validate_trace(pt.read_events(trace_path)[0], evaluator_dir=state_dir,
                                     root=wt_dir, trace_path=trace_path)
            self.assertEqual(same['status'], 'BLOCKED')
            self.assertIn('EVALUATOR_DIR_NOT_SEPARATE', same['problems'])
            # Tampered verdict file fails hash check.
            verdict_file.write_text('# Altered\n', encoding='utf-8')
            tampered = pt.validate_trace(pt.read_events(trace_path)[0], evaluator_dir=eval_dir,
                                         root=wt_dir, trace_path=trace_path)
            self.assertEqual(tampered['status'], 'BLOCKED')
            self.assertTrue(any('EVAL_VERDICT_HASH_MISMATCH' in p for p in tampered['problems']))
            # Without verdictFile/verdictSha256, provenance is SELF_DECLARED_IN_TRACE and fails with --evaluator-dir.
            plain_events = run_events()
            plain_path = write_jsonl(state_dir / 'PLAIN.jsonl', plain_events)
            plain_res = pt.validate_trace(pt.read_events(plain_path)[0])
            self.assertEqual(plain_res['evaluator_provenance'], 'SELF_DECLARED_IN_TRACE')
            uncorr = pt.validate_trace(pt.read_events(plain_path)[0], evaluator_dir=eval_dir,
                                       root=wt_dir, trace_path=plain_path)
            self.assertEqual(uncorr['status'], 'BLOCKED')
            self.assertTrue(any('EVAL_VERDICT_UNCORROBORATED' in p for p in uncorr['problems']))

    def test_closed_run_state_enforces_invariants(self):
        rows = chain(run_events())
        # Valid CLOSED state with matching phase and no pending pieces.
        inv = [{'pieceId': 'STEP-7', 'kind': 'STEP', 'state': 'VERIFIED', 'phase': '4',
                'location': {'kind': 'commit', 'ref': 'a' * 40}, 'evidence': ['ok']}]
        ok = pt.validate_run_state(self.state(status='CLOSED', verdict='VERIFIED'),
                                   inventory_rows=inv, trace_rows=rows)
        self.assertEqual(ok['status'], 'VERIFIED', ok)
        # CLOSED with pending items is BLOCKED.
        with_pending = pt.validate_run_state(
            self.state(status='CLOSED', pending=[{'pieceId': 'STEP-7', 'why': 'leftover'}]),
            inventory_rows=inv, trace_rows=rows,
        )
        self.assertEqual(with_pending['status'], 'BLOCKED')
        self.assertIn('CLOSED_WITH_PENDING', with_pending['problems'])
        # CLOSED with open spans is BLOCKED.
        open_trace = chain([e for e in run_events() if e['event'] != 'SPAN_END'])
        with_open = pt.validate_run_state(self.state(status='CLOSED'), inventory_rows=inv, trace_rows=open_trace)
        self.assertEqual(with_open['status'], 'BLOCKED')
        self.assertIn('CLOSED_WITH_OPEN_SPANS', with_open['problems'])
        # CLOSED without EVAL_VERDICT is BLOCKED.
        no_eval = chain([e for e in run_events() if e['event'] != 'EVAL_VERDICT'])
        without_eval = pt.validate_run_state(self.state(status='CLOSED'), inventory_rows=inv, trace_rows=no_eval)
        self.assertEqual(without_eval['status'], 'BLOCKED')
        self.assertIn('CLOSED_WITHOUT_EVAL_VERDICT', without_eval['problems'])
        # CLOSED with non-terminal inventory piece is PARTIAL.
        open_inv = [self.inventory_row('STEP-7', 'APPLIED')]
        with_open_piece = pt.validate_run_state(self.state(status='CLOSED'), inventory_rows=open_inv, trace_rows=rows)
        self.assertEqual(with_open_piece['status'], 'PARTIAL')
        self.assertTrue(any('CLOSED_WITH_OPEN_PIECES:STEP-7' in w for w in with_open_piece['warnings']))

    def test_phase_coherence_and_untraced_code_mutations_degrade_to_partial(self):
        # Mirrors the real greenfield pilot gap: trace only opened FASE-0G and FASE-1,
        # while RUN-STATE jumped to phase 5 and STEP pieces point to commit with 0 OPER.
        pilot_trace = chain([
            {'ts': T0, 'traceId': 'RUN-1', 'spanId': 'RUN-1', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
            {'ts': T0, 'traceId': 'RUN-1', 'spanId': 'FASE-0G', 'parent': 'RUN-1', 'event': 'SPAN_START', 'span': 'PHASE', 'role': 'coordinator'},
            {'ts': T1, 'traceId': 'RUN-1', 'spanId': 'FASE-0G', 'event': 'SPAN_END', 'role': 'coordinator'},
            {'ts': T1, 'traceId': 'RUN-1', 'spanId': 'FASE-1', 'parent': 'RUN-1', 'event': 'SPAN_START', 'span': 'PHASE', 'role': 'coordinator'},
            {'ts': T2, 'traceId': 'RUN-1', 'spanId': 'EVAL-1', 'parent': 'FASE-1', 'event': 'EVAL_VERDICT', 'role': 'evaluator',
             'refs': {'verdict': 'VERIFIED'}},
            {'ts': T3, 'traceId': 'RUN-1', 'spanId': 'FASE-1', 'event': 'SPAN_END', 'role': 'coordinator'},
        ])
        pilot_inv = [
            {'pieceId': 'PIEZA-1', 'kind': 'STEP', 'state': 'VERIFIED', 'phase': '3',
             'location': {'kind': 'commit', 'ref': 'a' * 40}, 'evidence': ['ok']},
        ]
        inv_res = pt.validate_inventory(pilot_inv, trace_rows=pilot_trace)
        self.assertEqual(inv_res['status'], 'PARTIAL')
        self.assertIn('INVENTORY_PHASE_NOT_IN_TRACE:3', inv_res['warnings'])
        self.assertTrue(any(w.startswith('UNTRACED_CODE_MUTATIONS:') for w in inv_res['warnings']))
        rs_res = pt.validate_run_state(self.state(phase='5', status='CLOSED'),
                                       inventory_rows=pilot_inv, trace_rows=pilot_trace)
        self.assertEqual(rs_res['status'], 'PARTIAL')
        self.assertIn('PHASE_NOT_IN_TRACE:5', rs_res['warnings'])

    def test_hive_hardening_verdict_content_red_batch_and_zero_phases(self):
        import hashlib
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            st_dir = d / 'state'
            ev_sub = st_dir / 'eval_sub'
            ev_dir = d / 'eval'
            wt_dir = d / 'wt'
            st_dir.mkdir(); ev_sub.mkdir(); ev_dir.mkdir(); wt_dir.mkdir()
            vf = ev_dir / 'EVAL.md'
            vf.write_text('Estado: BLOCKED\n', encoding='utf-8')
            digest = hashlib.sha256(vf.read_bytes()).hexdigest()
            events = run_events()
            events[6]['refs'] = {'verdict': 'VERIFIED', 'phase': '4',
                                 'verdictFile': vf.name, 'verdictSha256': digest}
            tp = write_jsonl(st_dir / 'TRACE-LEDGER.jsonl', events)
            # Content declares BLOCKED while trace claims VERIFIED -> BLOCKED.
            mismatch = pt.validate_trace(pt.read_events(tp)[0], evaluator_dir=ev_dir, root=wt_dir, trace_path=tp)
            self.assertEqual(mismatch['status'], 'BLOCKED')
            self.assertTrue(any('EVAL_VERDICT_CONTENT_MISMATCH' in p for p in mismatch['problems']))
            # Evaluator subdir inside stateDir -> BLOCKED.
            sub = pt.validate_trace(pt.read_events(tp)[0], evaluator_dir=ev_sub, root=wt_dir, trace_path=tp)
            self.assertEqual(sub['status'], 'BLOCKED')
            self.assertIn('EVALUATOR_DIR_NOT_SEPARATE', sub['problems'])
        # Closing with BLOCKED verdict or RED batch is BLOCKED.
        blocked_eval = run_events()
        blocked_eval[6]['refs']['verdict'] = 'BLOCKED'
        res_blocked = pt.validate_run_state(self.state(status='CLOSED', verdict='VERIFIED'),
                                            trace_rows=chain(blocked_eval))
        self.assertEqual(res_blocked['status'], 'BLOCKED')
        self.assertIn('CLOSED_WITH_BLOCKED_VERDICT', res_blocked['problems'])
        red_inv = [{'pieceId': 'B1', 'kind': 'BATCH', 'state': 'RED', 'phase': '4',
                    'location': {'kind': 'commit', 'ref': 'a' * 40}, 'evidence': ['fail']}]
        res_red = pt.validate_run_state(self.state(status='CLOSED'), inventory_rows=red_inv, trace_rows=chain(run_events()))
        self.assertEqual(res_red['status'], 'BLOCKED')
        self.assertIn('CLOSED_WITH_RED_BATCH', res_red['problems'])
        # Zero PHASE spans still warns on CLOSED run with placed phase 5.
        no_phases = chain([
            {'ts': T0, 'traceId': 'RUN-1', 'spanId': 'RUN-1', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
            {'ts': T1, 'traceId': 'RUN-1', 'spanId': 'E1', 'event': 'EVAL_VERDICT', 'role': 'evaluator',
             'refs': {'verdict': 'VERIFIED'}},
        ])
        res_zero = pt.validate_run_state(self.state(phase='5', status='CLOSED'), trace_rows=no_phases)
        self.assertIn('PHASE_NOT_IN_TRACE:5', res_zero['warnings'])


if __name__ == '__main__':
    unittest.main()
