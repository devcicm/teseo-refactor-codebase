"""Runtime span import: edges, flow coverage, build pin. Synthetic dumps only."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import telemetry  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


def span(span_id, name, parent=None, filepath=None, function=None, build=None, extra=None):
    attributes = {}
    if filepath:
        attributes['code.filepath'] = filepath
    if function:
        attributes['code.function'] = function
    if build:
        attributes['build.id'] = build
    if extra:
        attributes.update(extra)
    span = {'spanId': span_id, 'name': name, 'attributes': attributes}
    if parent:
        span['parentSpanId'] = parent
    return span


def dump(spans):
    return json.dumps({'spans': spans})


class TelemetryTests(unittest.TestCase):
    def dump_file(self, td, spans):
        path = Path(td) / 'spans.json'
        path.write_text(dump(spans), encoding='utf-8')
        return path

    def test_edges_flows_and_coverage(self):
        spans = [span('root', 'GET /orders', filepath='api.py', function='handler', build='b1'),
                 span('child', 'db.query', parent='root', filepath='orders.py', function='query', build='b1'),
                 span('leaf', 'render', parent='child', filepath='view.py', function='render', build='b1'),
                 span('root2', 'GET /health', filepath='api.py', function='health', build='b1')]
        report = telemetry.derive({s['spanId']: s for s in spans})
        # edges are tuples internally: a filepath containing ' -> ' cannot corrupt them
        self.assertEqual(report['edges'], {('api.py', 'orders.py'): 1, ('orders.py', 'view.py'): 1})
        self.assertEqual(report['coverage']['api.py'], ['GET /health', 'GET /orders'])
        self.assertEqual(report['coverage']['view.py'], ['GET /orders'])  # the flow reaches every file of its trace
        self.assertEqual(report['builds'], ['b1'])
        self.assertIsNone(report['unverified_build'])
        self.assertEqual(report['orphaned_spans'], [])
        self.assertEqual(telemetry.flows_for(report['coverage'], ['orders.py']), ['GET /orders'])
        self.assertEqual(telemetry.flows_for(report['coverage'], ['view.py']), ['GET /orders'])

    def test_deep_chains_cycles_and_corrupt_shapes(self):
        # 2000-span chain: memoised resolution stays linear and the flow reaches
        # the deepest file. A cycle never reaches a root: PARTIAL, no invented flows.
        chain_spans = [span('s0', 'flow-x', filepath='a.py', build='b1')]
        chain_spans += [span(f's{i}', 'step', parent=f's{i-1}', filepath='a.py', build='b1')
                        for i in range(1, 2000)]
        report = telemetry.derive({s['spanId']: s for s in chain_spans})
        self.assertEqual((report['coverage']['a.py'], report['orphaned_spans']), (['flow-x'], []))
        cyc = [span('c1', 'x', parent='c2', filepath='a.py', build='b1'),
               span('c2', 'y', parent='c1', filepath='b.py', build='b1')]
        report = telemetry.derive({s['spanId']: s for s in cyc})
        self.assertEqual((sorted(report['orphaned_spans']), report['coverage']), (['c1', 'c2'], {}))
        # a non-dict context degraded to empty instead of AttributeError (p01)
        self.assertEqual(telemetry.derive({'a': {'spanId': 'a', 'name': 'f', 'context': 'corrupto'}})['files'], [])
        self.assertEqual(telemetry.derive({'a': {'spanId': 'a', 'name': 'f', 'context': None}})['files'], [])
        # a non-string root name falls back to the span id instead of a TypeError (p06)
        report = telemetry.derive({'r': {'spanId': 'r', 'name': 123, 'attributes': {'code.filepath': 'a.py'}}})
        self.assertEqual(report['coverage']['a.py'], ['r'])

    def test_windows_separators_and_arrow_paths(self):
        # A tracer on Windows emits backslashes: without normalization a real
        # edge looked runtime-only and the gate skipped its golden flows (p03).
        spans = [span('r', 'checkout', filepath='src\\main.py', build='b1'),
                 span('c', 'q', parent='r', filepath='src\\orders.py', build='b1')]
        report = telemetry.derive({s['spanId']: s for s in spans})
        self.assertEqual(report['edges'], {('src/main.py', 'src/orders.py'): 1})
        self.assertEqual(telemetry.runtime_only(report['edges'], [('src/main.py', 'src/orders.py')]), {})
        self.assertEqual(telemetry.flows_for(report['coverage'], ['src/orders.py']), ['checkout'])
        # a filepath containing ' -> ' must not corrupt the edge comparison (p04)
        weird = [span('w', 'f', filepath='weird -> name.py', build='b1'),
                 span('t', 'g', parent='w', filepath='real.py', build='b1')]
        report = telemetry.derive({s['spanId']: s for s in weird})
        self.assertEqual(telemetry.runtime_only(report['edges'], [('weird -> name.py', 'real.py')]), {})

    def test_empty_dump_is_unverified(self):
        # no evidence, no green (p05)
        report = telemetry.derive({})
        self.assertIn('no evidence', report['unverified_build'])
        self.assertEqual('UNVERIFIED' if report['unverified_build'] else 'VERIFIED', 'UNVERIFIED')

    def test_duplicate_json_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'dup.json'
            raw = '{"spans": [{"spanId": "a", "attributes": {"code.filepath": "BAD"}}], "spans": [{"spanId": "a"}]}'
            path.write_text(raw, encoding='utf-8')
            with self.assertRaisesRegex(telemetry.ContractError, 'DUPLICATE_KEY'):
                telemetry.load_spans(path)

    def test_mixed_builds_are_unverified(self):
        spans = [span('a', 'f', filepath='x.py', build='b1'),
                 span('b', 'g', filepath='x.py', build='b2'),
                 span('c', 'h', filepath='x.py')]
        report = telemetry.derive({s['spanId']: s for s in spans})
        self.assertIn('2 build id(s)', report['unverified_build'])

    def test_spans_without_code_contribute_nothing_and_secrets_are_untouched(self):
        spans = [span('a', 'f', build='b1', extra={'user.token': 'secret', 'db.statement': 'select 1'}),
                 span('b', 'g', parent='a')]
        report = telemetry.derive({s['spanId']: s for s in spans})
        self.assertEqual((report['edges'], report['files'], report['coverage']), ({}, [], {}))
        report_json = json.dumps(report)
        self.assertNotIn('secret', report_json)
        self.assertNotIn('select 1', report_json)

    def test_bad_dumps_are_blocked(self):
        for label, text in (('not a dump', '{"spans": {"a": {}}}'), ('duplicate id', '[{"spanId": "a"}, {"spanId": "a"}]'),
                            ('span without id', '[{"name": "f"}]')):
            with self.subTest(label), tempfile.TemporaryDirectory() as td:
                path = Path(td) / 'spans.json'
                path.write_text(text, encoding='utf-8')
                with self.assertRaises(telemetry.ContractError):
                    telemetry.load_spans(path)

    def test_cli_reports_edges_and_flows(self):
        with tempfile.TemporaryDirectory() as td:
            spans = self.dump_file(td, [span('r', 'GET /orders', filepath='api.py', function='h', build='b1'),
                                        span('c', 'db.query', parent='r', filepath='orders.py', build='b1')])
            static = Path(td) / 'static.json'
            static.write_text(json.dumps([['api.py', 'orders.py']]), encoding='utf-8')
            process = subprocess.run([sys.executable, str(SCRIPTS / 'telemetry.py'), '--spans', str(spans),
                                      '--static', str(static), '--change', 'orders.py'],
                                     capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            report = json.loads(process.stdout)
            self.assertEqual(report['status'], 'VERIFIED')
            self.assertEqual(report['runtime_only'], {})
            self.assertEqual(report['flows_for_changes'], ['GET /orders'])
            runtime_only = Path(td) / 'static2.json'
            runtime_only.write_text(json.dumps([]), encoding='utf-8')
            process = subprocess.run([sys.executable, str(SCRIPTS / 'telemetry.py'), '--spans', str(spans),
                                      '--static', str(runtime_only), '--change', 'orders.py'],
                                     capture_output=True, text=True)
            self.assertEqual(json.loads(process.stdout)['runtime_only'], {'api.py -> orders.py': 1})

    def test_deep_dump_and_recursion_end_in_blocked_or_linear(self):
        with tempfile.TemporaryDirectory() as td:
            # deep JSON in an ignored attribute: BLOCKED JSON, never a traceback (p12).
            # the recursion limit differs per interpreter: 5000 passes on 3.14, 100k does not.
            depth = 5000 if sys.version_info >= (3, 14) else 5000
            deep = '{"spans": [{"spanId": "a", "attributes": {"note": ' + '[' * depth + ']' * depth + '}}]}'
            path = Path(td) / 'deep.json'
            path.write_text(deep, encoding='utf-8')
            process = subprocess.run([sys.executable, '-I', str(SCRIPTS / 'telemetry.py'), '--spans', str(path)],
                                     capture_output=True, text=True)
            self.assertIn(json.loads(process.stdout or process.stderr).get('status'), ('VERIFIED', 'UNVERIFIED', 'BLOCKED'))
            # 100k levels must be BLOCKED JSON on every interpreter, never a traceback
            deeper = '{"spans": [{"spanId": "a", "attributes": {"note": ' + '[' * 100000 + ']' * 100000 + '}}]}'
            path.write_text(deeper, encoding='utf-8')
            process = subprocess.run([sys.executable, '-I', str(SCRIPTS / 'telemetry.py'), '--spans', str(path)],
                                     capture_output=True, text=True)
            self.assertEqual(process.returncode, 2, (process.stdout + process.stderr)[-300:])
            self.assertEqual(json.loads(process.stdout)['status'], 'BLOCKED')


if __name__ == '__main__':
    unittest.main()
