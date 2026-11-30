"""Runtime span import: edges, flow coverage, build pin. Synthetic dumps only."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import telemetry  # noqa: E402
from git_guard import Blocked  # noqa: E402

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
        report = telemetry.derive(telemetry.load_spans.__wrapped__(spans)) if False else telemetry.derive(
            {s['spanId']: s for s in spans})
        self.assertEqual(report['edges'], {'api.py -> orders.py': 1, 'orders.py -> view.py': 1})
        self.assertEqual(report['coverage']['api.py'], ['GET /health', 'GET /orders'])
        self.assertEqual(report['builds'], ['b1'])
        self.assertIsNone(report['unverified_build'])
        self.assertEqual(telemetry.flows_for(report['coverage'], ['orders.py']), ['GET /orders'])
        self.assertEqual(telemetry.flows_for(report['coverage'], ['view.py']), ['GET /orders'])

    def test_runtime_only_edges_against_the_static_graph(self):
        runtime = {'api.py -> orders.py': 1, 'orders.py -> billing.py': 3}  # billing: wired at runtime
        static = [('api.py', 'orders.py')]
        self.assertEqual(telemetry.runtime_only(runtime, static), {'orders.py -> billing.py': 3})

    def test_mixed_builds_are_unverified(self):
        spans = [span('a', 'f', filepath='x.py', build='b1'),
                 span('b', 'g', filepath='x.py', build='b2'),
                 span('c', 'h', filepath='x.py')]
        report = telemetry.derive({s['spanId']: s for s in spans})
        self.assertEqual(report['status'] if 'status' in report else None, None)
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
                with self.assertRaises(pt := telemetry.ContractError):
                    telemetry.load_spans(path)
        _ = pt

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


if __name__ == '__main__':
    unittest.main()
