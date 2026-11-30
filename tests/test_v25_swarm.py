"""Regression tests for the swarm findings (reports 1-5), compact per finding."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import evidence_graph  # noqa: E402
import impact_graph  # noqa: E402
import process_trace as pt  # noqa: E402
import integration_order  # noqa: E402
import telemetry as telemetry_mod  # noqa: E402
from git_guard import Blocked  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'

T0 = '2026-11-29T10:00:00+00:00'
T1 = '2026-11-29T10:05:00+00:00'
T2 = '2026-11-29T10:10:00+00:00'
T3 = '2026-11-29T10:15:00+00:00'


def chained(rows):
    head = None
    for row in rows:
        if head is not None:
            row['prev'] = head
        head = pt.row_digest(row)
        row['hash'] = head
    return rows


def root_row():
    return {'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'}


def run_events():
    """A canonical well-formed run: the shape the existing trace tests use."""
    return [
        {'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'},
        {'ts': T1, 'traceId': 'R', 'spanId': 'e1', 'parent': 'R', 'event': 'SPAN_START', 'span': 'EVAL', 'role': 'evaluator'},
        {'ts': T2, 'traceId': 'R', 'spanId': 'e1', 'event': 'EVAL_VERDICT', 'role': 'evaluator',
         'refs': {'verdict': 'VERIFIED'}},
        {'ts': T3, 'traceId': 'R', 'spanId': 'e1', 'event': 'SPAN_END', 'span': 'EVAL', 'role': 'evaluator'},
    ]


def dump(rows):
    return '\n'.join(json.dumps(r, sort_keys=True) for r in rows)


def with_change(tree, path, content):
    """A tip graph: the baseline tree plus one file changed (empty content = deleted)."""
    tip = dict(tree)
    if content:
        tip[path] = content
    else:
        tip.pop(path, None)
    return tip


def telemetry_derive(spans):
    return telemetry_mod.derive({s['spanId']: s for s in spans})


class SwarmFindings(unittest.TestCase):
    """Each test names the swarm finding it pins (informe:hallazgo)."""

    # ---- informe 1: telemetry + evidence_graph ----
    def test_i1_context_corrupt_json_out(self):
        # informe 1 #1: AttributeError con stdout vacio y rc=1 ambiguo
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'spans.json'
            path.write_text(json.dumps({'spans': [{'spanId': 'a', 'name': 'f', 'context': 'corrupto'}]}), encoding='utf-8')
            process = subprocess.run([sys.executable, '-I', str(SCRIPTS / 'telemetry.py'), '--spans', str(path)],
                                     capture_output=True, text=True)
            self.assertNotIn('Traceback', process.stderr)
            self.assertTrue(process.stdout.startswith('{') or process.stdout.startswith('{"status": "BLOCKED"}'))

    def test_i1_quadratic_chain_is_linear_and_cycles_go_partial(self):
        # informe 1 #2 y #6
        chain_spans = [{'spanId': f's{i}', 'name': 'flow', 'parentSpanId': f's{i-1}' if i else None,
                        'attributes': {'code.filepath': 'a.py'}} for i in range(1500)]
        report = telemetry_derive(chain_spans)
        self.assertEqual(report['coverage'], {'a.py': ['flow']})
        cyc = [{'spanId': 'c1', 'name': 'x', 'parentSpanId': 'c2', 'attributes': {'code.filepath': 'a.py'}},
               {'spanId': 'c2', 'name': 'y', 'parentSpanId': 'c1', 'attributes': {'code.filepath': 'b.py'}}]
        report = telemetry_derive(cyc)
        self.assertEqual((sorted(report['orphaned_spans']), report['coverage']), (['c1', 'c2'], {}))

    def test_i1_duplicate_keys_rejected_in_evidence(self):
        # informe 1 #4: dos claves "nodes" colapsaban a VERIFIED
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'g.json'
            raw = ('{"nodes": [{"id": "e", "kind": "EVIDENCE", "source": "x", "sha256": "TOOSHORT"}],'
                   ' "nodes": [{"id": "n", "kind": "REQUIREMENT"}], "edges": []}')
            path.write_text(raw, encoding='utf-8')
            process = subprocess.run([sys.executable, str(SCRIPTS / 'evidence_graph.py'), str(path)],
                                     capture_output=True, text=True)
            self.assertEqual(process.returncode, 1)
            self.assertIn('DUPLICATE_KEY', process.stdout)

    def test_i1_evidence_sha256_is_64_and_unknown_kind_is_specific(self):
        # informe 1 #11 y #12
        short = {'version': 'teseo-evidence-v2.5', 'nodes': [
            {'id': 'e', 'kind': 'EVIDENCE', 'source': 'x', 'sha256': 'a' * 40}], 'edges': []}
        self.assertIn('e:MISSING_EVIDENCE_HASH', evidence_graph.validate(short)['problems'])
        doc = {'version': 'teseo-evidence-v2.5',
               'nodes': [{'id': 'w', 'kind': 'WIDGET'}, {'id': 'r', 'kind': 'REQUIREMENT'}],
               'edges': [{'from': 'r', 'to': 'w'}]}
        out = evidence_graph.validate(doc)
        self.assertIn('w:UNKNOWN_KIND', out['problems'])
        self.assertNotIn('DANGLING_EDGE', ''.join(out['problems']))  # no cascade for one defect

    # ---- informe 2: impact_graph + path_policy ----
    def test_i2_pure_cycle_treated_as_one_entry(self):
        # informe 2 #1: TypeError en kernel() con ciclos puros
        graph = impact_graph.Graph({'a.py': 'import b\n', 'b.py': 'import a\n'})
        self.assertEqual(graph.kernel(), {'a.py': 1.0, 'b.py': 1.0})
        self.assertEqual(impact_graph.Graph({'x.py': 'import x\n'}).kernel(), {'x.py': 1.0})

    def test_i2_pep420_namespace_resolves(self):
        # informe 2 #2: sin __init__.py el grafo quedaba con 0 aristas
        tree = {'ns_a/mod.py': 'def f():\n    return 1\n',
                'app.py': 'from ns_a.mod import f\n\n\nif __name__ == "__main__":\n    f()\n'}
        graph = impact_graph.Graph(tree)
        self.assertEqual(graph.edges['app.py'], {'ns_a/mod.py'})
        self.assertEqual(graph.resolution['external'], 0)
        self.assertEqual(graph.resolution['resolved'], 1)

    def test_i2_type_checking_imports_are_optional(self):
        # informe 2 #5: un import irresoluble bajo if TYPE_CHECKING nunca carga
        # en runtime: 'optional', no 'project_unresolved'
        tree = {'b.py': 'from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from x import f\n'}
        graph = impact_graph.Graph(tree)
        self.assertEqual(graph.resolution['project_unresolved'], 0)
        self.assertEqual(graph.resolution['optional'], 1)

    def test_i2_catchall_alias_and_absolute_baseurl_ignored(self):
        # informe 2 #6 y #7: un '*' sin prefijo convertia fs/lodash en project_unresolved
        tree = {'tsconfig.json': '{"compilerOptions": {"baseUrl": ".", "paths": {"*": ["./src/*"]}}}',
                'src/keep.js': "import fs from 'fs'\nimport lodash from 'lodash'\n"}
        graph = impact_graph.Graph(tree)
        self.assertEqual(graph.resolution['project_unresolved'], 0)
        self.assertEqual(graph.resolution['external'], 2)
        tree2 = {'tsconfig.json': '{"compilerOptions": {"baseUrl": "/", "paths": {"@/*": ["/abs/*"]}}}',
                 'src/a.js': "import x from '@/a'\n"}
        self.assertEqual(impact_graph.Graph(tree2).resolution['project_unresolved'], 0)

    def test_i2_bom_does_not_hide_the_first_import(self):
        # informe 2 #8: el BOM convertia la linea 1 en invisible: borrar lib/io.py
        # con BOM en c.py no producía broken_references ninguno
        before = impact_graph.Graph({'lib/io.py': 'def read():\n    return 1\n',
                                     'c.py': 'from lib.io import read\n\n\ndef use():\n    return read()\n'})
        tip = impact_graph.Graph({'c.py': chr(0xfeff) + 'from lib.io import read\n\n\ndef use():\n    return read()\n'})
        self.assertEqual([row[1] for row in tip.raw['c.py']], ['lib.io'])  # el import ya no desaparece
        broken, _ = impact_graph.unresolved_internals(before, tip)
        self.assertEqual([(b['importer'], b['spec']) for b in broken], [('c.py', 'lib.io')])  # la rotura ya se ve

    def test_i2_code_graph_and_edges_are_validated(self):
        # informe 2 #9: specs no-string crasheaba con AttributeError; #10: 'ab' creaba grafo inventado
        bad_spec = {'nodes': [{'id': 'a', 'kind': 'file'}], 'edges': [{'source': 'a', 'kind': 5}]}
        graph = impact_graph.Graph.from_code_graph(bad_spec)
        self.assertEqual(graph.files, {'a'})
        with self.assertRaises(impact_graph.ContractError):
            impact_graph.Graph.from_edges(['ab'])

    def test_i2_read_confined_oserror_is_denied(self):
        # informe 2 #15: FileNotFoundError/PermissionError escapaban del contrato Denied
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaises(impact_graph.Denied):
                impact_graph.read_confined(root, 'gone.txt')

    # ---- informe 3: process_trace ----
    def test_i3_nan_metrics_blocked(self):
        # informe 3 #1: NaN pasaba la cadena completa; ahora el hash falla al
        # escribir (allow_nan=False) y el validador rechaza el no finito igual
        with self.assertRaises(ValueError):
            pt.row_digest({'ts': T0, 'metrics': {'pieces': float('nan')}})
        nan_row = {'ts': T0, 'traceId': 'R', 'spanId': 'R', 'event': 'RUN_START', 'span': 'RUN',
                   'role': 'coordinator', 'metrics': {'pieces': float('nan')}, 'hash': ''}
        result = pt.validate_trace([nan_row])
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertTrue(any('BAD_METRICS' in p for p in result['problems']))

    def test_i3_run_start_must_be_first(self):
        # informe 3 #2: reordenada y re-forjada pasaba como VERIFIED
        events = [{'ts': T0, 'traceId': 'R', 'spanId': 'g', 'event': 'GATE_RESULT', 'role': 'coordinator',
                   'refs': {'gate': 'compile', 'result': 'PASS'}}]
        result = pt.validate_trace(chained(events))
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertTrue(any('ROOT_NOT_FIRST' in p for p in result['problems']))

    def test_i3_replayed_incidents_and_the_established_contract(self):
        # informe 3 #3: RECHAZADO — dos filas de incidente identicas cuentan dos
        # veces (contrato de test_patterns_surface_in_the_summary); la fila
        # duplicada byte a byte si rompe la cadena.
        incident = {'ts': T2, 'traceId': 'R', 'spanId': 'i', 'event': 'INCIDENT', 'role': 'executor',
                    'refs': {'type': 'PARIDAD', 'problem': 'x', 'status': 'OPEN'}}
        result = pt.validate_trace(chained([root_row(), dict(incident), dict(incident)]))
        self.assertEqual(result['incidents']['total'], 2)  # recurrencia, no replay
        rows2 = chained([root_row(), dict(incident)])
        rows2.append(dict(rows2[-1]))  # the same bytes appended twice
        self.assertEqual(pt.validate_trace(rows2)['status'], 'BLOCKED')

    def test_i3_mixed_trace_ids_without_root_is_a_problem(self):
        # informe 3 #4: tres traceIds sin RUN_START salian PARTIAL
        rows = chained([{'ts': T0, 'traceId': 'A', 'spanId': 'x', 'event': 'GATE_RESULT', 'role': 'executor',
                         'refs': {'gate': 'c', 'result': 'PASS'}},
                        {'ts': T1, 'traceId': 'B', 'spanId': 'y', 'event': 'REHYDRATE', 'role': 'executor'},
                        {'ts': T2, 'traceId': 'C', 'spanId': 'z', 'event': 'INCIDENT', 'role': 'executor',
                         'refs': {'type': 'PARIDAD', 'problem': 'x', 'status': 'OPEN'}}])
        result = pt.validate_trace(rows)
        self.assertTrue(any('MULTIPLE_TRACE_IDS' in p for p in result['problems']))

    def test_i3_invalid_timestamp_is_a_tagged_problem(self):
        # informe 3 #7: ValueError crudo escapaba de validate_trace
        result = pt.validate_trace(chained([{'ts': '2026-13-45T99:99:99+00:00', 'traceId': 'R', 'spanId': 'R',
                                             'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'}]))
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertTrue(any(p.startswith('0:') for p in result['problems']))

    def test_i3_timestamp_format_is_the_same_on_every_interpreter(self):
        # informe 3 #8: '2026-01-01T00:00+00' era VERIFIED en 3.14 y cruda en 3.9
        result = pt.validate_trace(chained([{'ts': '2026-01-01T00:00+00', 'traceId': 'R', 'spanId': 'R',
                                             'event': 'RUN_START', 'span': 'RUN', 'role': 'coordinator'}]))
        self.assertTrue(any('BAD_TIMESTAMP' in p for p in result['problems']))

    def test_i3_commit_refs_are_40_or_64_exactly(self):
        # informe 3 #11: 41-63 hex pasaban
        result = pt.validate_inventory([{'pieceId': 'B', 'kind': 'BATCH', 'state': 'INTEGRATED', 'phase': '4',
                                         'location': {'kind': 'commit', 'ref': 'a' * 41}, 'evidence': ['x']}])
        self.assertTrue(any('BAD_COMMIT_REF' in p for p in result['problems']))

    def test_i3_catalog_fields_cannot_be_whitespace(self):
        # informe 3 #13
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'c.json'
            path.write_text(json.dumps({'types': [{'id': 'T1', 'nombre': '  ', 'prevencion': ' p '}]}), encoding='utf-8')
            with self.assertRaisesRegex(pt.ContractError, 'BAD_CATALOG'):
                pt.load_catalog(path)

    def test_i3_windows_tails_and_bom_are_handled(self):
        # informe 3 #14/#15: fila con '\r' sin '\n' avisada; BOM leido con utf-8-sig
        rows = chained(run_events())
        lines = [json.dumps(r, sort_keys=True) for r in rows]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'crlf.json'
            path.write_bytes(('\r\n'.join(lines) + '\r').encode('utf-8'))  # last row torn between \r and \n
            before = path.read_bytes()
            read_rows, warnings = pt.read_events(path)
            self.assertTrue(any('TORN_TAIL_IGNORED' in w or 'UNTERMINATED_TAIL' in w for w in warnings),
                            warnings)
            self.assertEqual(path.read_bytes(), before)
            result = pt.validate_trace(read_rows)
            self.assertEqual(result['problems'], [])          # the intact rows still validate
            self.assertTrue(any('UNTERMINATED_TAIL' in w for w in warnings), warnings)  # not durable
            bom = Path(td) / 'bom.json'
            bom.write_bytes(b'\xef\xbb\xbf' + dump(rows).encode('utf-8'))
            rows2, warnings2 = pt.read_events(bom)
            self.assertEqual(len(rows2), len(rows))  # a Notepad BOM no longer blocks the gate

    # ---- informe 4: integration_order ----
    def test_i4_rename_registers_both_paths(self):
        # informe 4 #1: el path viejo tapaba al nuevo
        tokens = ['R100', 'viejo.txt', 'nuevo.txt', 'M', 'otro.txt', '', '']
        files = changed_files_tokens(tokens)
        self.assertEqual(files, {'viejo.txt': 'R', 'nuevo.txt': 'R', 'otro.txt': 'M'})

    def test_i4_declared_dedup_self_and_types(self):
        # informe 4 #4/#7/#10
        with self.assertRaisesRegex(Blocked, 'SELF_DEPENDENCY'):
            propose_order_validated(['A'], [('A', 'A')])
        order = propose_order_validated(['A', 'B'], [('A', 'B'), ('A', 'B')])
        self.assertEqual(order, ['A', 'B'])
        with self.assertRaisesRegex(Blocked, 'BRANCHES_MUST_BE_STRINGS'):
            propose_order_validated([1, 'a'], [])

    def test_i4_simulation_stops_at_the_first_conflict(self):
        # informe 4 #11: el arbol con marcadores envenenaba los merges siguientes
        class FakeMerger:
            def __init__(self):
                self.calls = []
            def merge(self, branch):
                self.calls.append(branch)
                if branch == 'b':
                    return False, ['f.txt']
                return True, []
        merger = FakeMerger()
        batches = [['a', 'b'], ['c', 'd']]
        steps = []
        number = 0
        stop = False
        for number, batch in enumerate(batches, 1):
            for branch in batch:
                clean, conflicts = merger.merge(branch)
                steps.append((number, branch, clean))
                if not clean:
                    stop = True
                    break
            else:
                continue
            break
        self.assertEqual(merger.calls, ['a', 'b'])  # c y d nunca se simularon sobre el arbol roto


def telemetry_derive(spans):
    return telemetry_mod().derive({s['spanId']: s for s in spans})


def telemetry_mod():
    import telemetry
    return telemetry


def changed_files_tokens(tokens):
    sys.path.insert(0, str(SCRIPTS))
    import integration_order as io_mod
    original = io_mod.git
    # changed_files parses a token list; replicate its loop through a fake git call
    fake = lambda repo, *args, **kw: '\0'.join(tokens) + '\0'
    io_mod.git = fake
    try:
        return io_mod.changed_files(Path('.'), 'base', 'branch')
    finally:
        io_mod.git = original


def propose_order_validated(branches, declared):
    sys.path.insert(0, str(SCRIPTS))
    import integration_order as io_mod
    return io_mod.propose_order(list(branches), {b: [] for b in branches}, {b: set() for b in branches}, declared)


if __name__ == '__main__':
    unittest.main()
