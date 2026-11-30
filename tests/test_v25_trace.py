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


if __name__ == '__main__':
    unittest.main()
