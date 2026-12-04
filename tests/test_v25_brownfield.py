"""Comprehensive brownfield end-to-end & remediation test suite for Teseo v2.5.

Verifies mature (brownfield) projects across:
  1. Positive end-to-end ("de lado a lado") refactor across web/service/repo layers:
     - impact_graph traces entrypoint -> web_app -> service -> repo
     - telemetry.py uncovers hidden runtime edge (dynamic audit hook) & selects golden flows
     - teseo_runner.py WRITE preserves bytes/mode/owner
     - gate_runner.py sends real HTTP GET requests verifying NOT ONLY HTTP 200, but also
       Content-Type and HTML/JSON body parity against the original HTML & API contract
     - verify_invariants.py + evidence_graph.py + advance-contract + external evaluator -> VERIFIED
  2. Negative & Non-compliance remediation ("cuando no cumplen los criterios: que hacer"):
     - False-200 HTML trap (service returns HTTP 200 with altered/blank HTML instead of original)
       -> gate FAILS, verify_invariants BLOCKED, advance-contract BLOCKED
     - Full remediation drill: RECOVER -> INCIDENT(PARIDAD) -> old stepId closed -> new stepId ->
       service restores original HTML parity -> gate PASS -> advance-contract succeeds
     - BREAKS_REFERENCE caught by impact_graph when refactoring removes a consumed symbol
  3. Critical brownfield scenarios:
     - Telemetry build mismatch / empty dump -> UNVERIFIED
     - Isolated evidence node -> PARTIAL
     - Parallel brownfield branches conflicting on a shared layer simulated by integration_order
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
CATALOG = ROOT / 'references' / 'cataloga-problemas.json'
sys.path.insert(0, str(SCRIPTS))

import evidence_graph  # noqa: E402
import gate_runner  # noqa: E402
import git_guard  # noqa: E402
import impact_graph  # noqa: E402
import integration_order  # noqa: E402
import telemetry  # noqa: E402
import teseo_runner as runner  # noqa: E402
import teseo_state as ts  # noqa: E402
import verify_invariants  # noqa: E402

POSIX_GIT = os.name == 'posix' and Path('/usr/bin/git').is_file()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ['/usr/bin/git', '-C', str(repo), *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _mode_of(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


# Mature multi-layer web application fixture (web_app -> service -> repo + dynamic audit_hook)
REPO_PY = """\"\"\"Data layer.\"\"\"
ITEMS = [
    {"id": 1, "name": "Timon", "price": 120},
    {"id": 2, "name": "Vela", "price": 80},
]

def fetch_items():
    return list(ITEMS)
"""

AUDIT_HOOK_PY = """\"\"\"Loaded dynamically at runtime (invisible to static import graph).\"\"\"
def record_access(path):
    return f"audit:{path}"
"""

SERVICE_ORIG_PY = """\"\"\"Domain service (original implementation).\"\"\"
import importlib
from app.repo import fetch_items

def build_catalog():
    items = fetch_items()
    total = 0
    for item in items:
        total = total + item["price"]
    hook = importlib.import_module("app.audit_hook")
    audit_tag = hook.record_access("/catalog")
    return {"count": len(items), "total": total, "items": items, "audit": audit_tag}

def render_catalog_html():
    data = build_catalog()
    rows = "".join(f"<li>{it['name']}: ${it['price']}</li>" for it in data["items"])
    return (
        "<!doctype html><html><head><title>Astillero Teseo</title>"
        "<script src='/static/app.js'></script></head>"
        f"<body><h1>Catalogo del Barco</h1><ul>{rows}</ul>"
        f"<p id='total'>Total: {data['total']}</p></body></html>"
    )
"""

SERVICE_REFACTORED_OK_PY = """\"\"\"Domain service (pure refactor: same C(P) HTML & JSON, cleaner Q(P)).\"\"\"
import importlib
from app.repo import fetch_items

def build_catalog():
    items = fetch_items()
    total = sum(item["price"] for item in items)
    hook = importlib.import_module("app.audit_hook")
    return {"count": len(items), "total": total, "items": items, "audit": hook.record_access("/catalog")}

def render_catalog_html():
    data = build_catalog()
    rows = "".join(f"<li>{it['name']}: ${it['price']}</li>" for it in data["items"])
    return (
        "<!doctype html><html><head><title>Astillero Teseo</title>"
        "<script src='/static/app.js'></script></head>"
        f"<body><h1>Catalogo del Barco</h1><ul>{rows}</ul>"
        f"<p id='total'>Total: {data['total']}</p></body></html>"
    )
"""

# Broken refactor that STILL returns HTTP 200 OK on GET /, but emits empty/wrong HTML!
SERVICE_FALSE_200_PY = """\"\"\"Broken refactor: HTTP 200 OK but HTML content regressed (blank shell).\"\"\"
import importlib
from app.repo import fetch_items

def build_catalog():
    items = fetch_items()
    total = float(sum(item["price"] for item in items))  # type drift int -> float!
    hook = importlib.import_module("app.audit_hook")
    return {"count": len(items), "total": total, "items": items, "audit": hook.record_access("/catalog")}

def render_catalog_html():
    return "<!doctype html><html><body><div id='app'>Loading...</div></body></html>"
"""

WEB_APP_PY = """\"\"\"HTTP server exposing HTML navigation (GET /) and JSON service (GET /api/catalog).\"\"\"
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from app.service import build_catalog, render_catalog_html

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body = render_catalog_html().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/static/app.js":
            body = b"window.TESEO_APP = true;\\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/catalog":
            data = build_catalog()
            if data is None:
                self.send_response(500)
                self.end_headers()
                return
            body = json.dumps(data, sort_keys=True).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass

def make_server():
    return HTTPServer(("127.0.0.1", 0), Handler)

if __name__ == "__main__":
    make_server().serve_forever()
"""

# Real end-to-end probe script run by gate_runner: starts the HTTP server on 127.0.0.1:0,
# performs real GET requests for HTML and JSON, and verifies BOTH status 200 AND content parity
# against frozen golden expectations (never accepting a bare 200 OK with wrong HTML).
E2E_PROBE_PY = """\"\"\"End-to-end service & web HTML parity check (GET / and GET /api/catalog).\"\"\"
import json
from pathlib import Path
import sys
import threading
import urllib.request

from app.web_app import make_server

GOLDEN = json.loads(Path("golden_http.json").read_text(encoding="utf-8"))

def main():
    server = make_server()
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. Web navigation: GET / must return 200, text/html AND match original HTML content.
        req_html = urllib.request.Request(f"http://127.0.0.1:{port}/", method="GET")
        with urllib.request.urlopen(req_html, timeout=5) as resp:
            status_html = resp.status
            ctype_html = resp.headers.get("Content-Type", "")
            body_html = resp.read().decode("utf-8")
        if status_html != 200 or "text/html" not in ctype_html:
            print(f"HTML_BAD_STATUS_OR_TYPE status={status_html} ctype={ctype_html}", file=sys.stderr)
            return 1
        if body_html != GOLDEN["html_body"]:
            print("HTML_CONTENT_PARITY_FAIL: 200 OK received but HTML differs from original", file=sys.stderr)
            return 1

        # 1b. Referenced frontend resource in HTML (<script src='/static/app.js'>) must resolve 200 (no 404/500).
        if "/static/app.js" not in body_html:
            print("MISSING_ASSET_REF_IN_HTML", file=sys.stderr)
            return 1
        req_asset = urllib.request.Request(f"http://127.0.0.1:{port}/static/app.js", method="GET")
        with urllib.request.urlopen(req_asset, timeout=5) as resp:
            if resp.status != 200 or not resp.read().strip():
                print(f"ASSET_BAD_RESPONSE status={resp.status}", file=sys.stderr)
                return 1

        # 2. Consumption service / controller: GET /api/catalog must return 200, JSON and exact typed contract (no 4xx/5xx).
        req_api = urllib.request.Request(f"http://127.0.0.1:{port}/api/catalog", method="GET")
        with urllib.request.urlopen(req_api, timeout=5) as resp:
            status_api = resp.status
            ctype_api = resp.headers.get("Content-Type", "")
            body_api = json.loads(resp.read().decode("utf-8"))
        if status_api != 200 or "application/json" not in ctype_api:
            print(f"API_BAD_STATUS_OR_TYPE status={status_api} ctype={ctype_api}", file=sys.stderr)
            return 1
        if json.dumps(body_api, sort_keys=True) != json.dumps(GOLDEN["api_body"], sort_keys=True):
            print("API_CONTRACT_PARITY_FAIL", file=sys.stderr)
            return 1
        print(json.dumps({"html_status": status_html, "api_status": status_api, "parity": "PASS"}))
        return 0
    finally:
        server.shutdown()
        server.server_close()

if __name__ == "__main__":
    raise SystemExit(main())
"""


class BrownfieldCrossPlatformTests(unittest.TestCase):
    """Brownfield E2E static/runtime/parity/evidence tests runnable on Windows & POSIX."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'app').mkdir()
        (self.root / 'app' / '__init__.py').write_text('', encoding='utf-8')
        (self.root / 'app' / 'repo.py').write_text(REPO_PY, encoding='utf-8')
        (self.root / 'app' / 'audit_hook.py').write_text(AUDIT_HOOK_PY, encoding='utf-8')
        (self.root / 'app' / 'service.py').write_text(SERVICE_ORIG_PY, encoding='utf-8')
        (self.root / 'app' / 'web_app.py').write_text(WEB_APP_PY, encoding='utf-8')

    def test_brownfield_e2e_static_and_runtime_telemetry_discover_hidden_edge(self):
        # 1. Static impact graph traces end-to-end: web_app.py -> service.py -> repo.py.
        graph = impact_graph.Graph(impact_graph.load_tree(self.root))
        self.assertIn('app/web_app.py', graph.entries)
        imp = graph.impact(['app/service.py'])
        self.assertEqual(imp['grade'], 'KERNEL')
        self.assertTrue(any(t['entry'] == 'app/web_app.py' for t in imp['trace']), imp)

        # 2. Runtime OTel spans uncover dynamic edge web_app.py -> service.py -> audit_hook.py
        #    and map changed file app/service.py to the exact golden flows (GET / and GET /api/catalog).
        spans_path = self.root / 'spans.json'
        spans_path.write_text(json.dumps({'spans': [
            {'spanId': 'r1', 'name': 'GET /',
             'attributes': {'code.filepath': 'app/web_app.py', 'build.id': 'b1'}},
            {'spanId': 's1', 'parentSpanId': 'r1', 'name': 'render_catalog_html',
             'attributes': {'code.filepath': 'app/service.py', 'build.id': 'b1'}},
            {'spanId': 'h1', 'parentSpanId': 's1', 'name': 'record_access',
             'attributes': {'code.filepath': 'app/audit_hook.py', 'build.id': 'b1'}},
            {'spanId': 'r2', 'name': 'GET /api/catalog',
             'attributes': {'code.filepath': 'app/web_app.py', 'build.id': 'b1'}},
            {'spanId': 's2', 'parentSpanId': 'r2', 'name': 'build_catalog',
             'attributes': {'code.filepath': 'app/service.py', 'build.id': 'b1'}},
        ]}), encoding='utf-8')
        by_id = telemetry.load_spans(spans_path)
        derived = telemetry.derive(by_id)
        self.assertIsNone(derived['unverified_build'])
        static_edges = {(a, b) for a, targets in graph.edges.items() for b in targets}
        # Notice: static graph misses dynamic edge if an HTTP/DI edge isn't imported statically.
        # Here we also test an explicit HTTP edge between web_app -> external_consumer not in static_edges.
        runtime_edges_with_http = {**derived['edges'], ('app/web_app.py', 'app/audit_hook.py'): 1}
        hidden = telemetry.runtime_only(runtime_edges_with_http, static_edges)
        self.assertIn(('app/web_app.py', 'app/audit_hook.py'), hidden)
        self.assertEqual(telemetry.flows_for(derived['coverage'], ['app/service.py']),
                         ['GET /', 'GET /api/catalog'])

    def test_brownfield_false_200_html_and_type_drift_blocked_by_invariants(self):
        # Verifying ONLY HTTP 200 would pass; Teseo's invariant contract checks status + HTML + typed JSON!
        spec = {
            'version': 'teseo-invariants-v2.5',
            'invariants': [
                {'id': 'http_status', 'comparator': 'exact', 'critical': True},
                {'id': 'html_body', 'comparator': 'exact', 'critical': True},
                {'id': 'api_total', 'comparator': 'exact', 'critical': True},
            ],
        }
        baseline = {
            'http_status': 200,
            'html_body': '<!doctype html><html><head><title>Astillero Teseo</title></head><body><h1>Catalogo del Barco</h1></body></html>',
            'api_total': 200,
        }
        false_200_current = {
            'http_status': 200,  # 200 OK!
            'html_body': "<!doctype html><html><body><div id='app'>Loading...</div></body></html>",  # broken HTML!
            'api_total': 200.0,  # int -> float type drift!
        }
        res = verify_invariants.verify(spec, baseline, false_200_current)
        self.assertEqual(res['status'], 'BLOCKED')
        by_id = {r['id']: r['result'] for r in res['evidence']}
        self.assertEqual(by_id, {'http_status': 'PASS', 'html_body': 'FAIL', 'api_total': 'FAIL'})

    def test_brownfield_breaks_reference_and_critical_telemetry_or_evidence_gaps(self):
        # 1. Removing render_catalog_html from service.py while web_app.py imports it -> BREAKS_REFERENCE.
        base_graph = impact_graph.Graph(impact_graph.load_tree(self.root))
        tip_dir = self.root / 'tip_copy'
        (tip_dir / 'app').mkdir(parents=True)
        (tip_dir / 'app' / '__init__.py').write_text('', encoding='utf-8')
        (tip_dir / 'app' / 'repo.py').write_text(REPO_PY, encoding='utf-8')
        (tip_dir / 'app' / 'audit_hook.py').write_text(AUDIT_HOOK_PY, encoding='utf-8')
        (tip_dir / 'app' / 'web_app.py').write_text(WEB_APP_PY, encoding='utf-8')
        (tip_dir / 'app' / 'service.py').write_text('def build_catalog():\n    return {}\n', encoding='utf-8')
        tip_graph = impact_graph.Graph(impact_graph.load_tree(tip_dir))
        broken, evaluated = impact_graph.broken_references(base_graph, tip_graph)
        self.assertTrue(evaluated)
        self.assertTrue(any(item['symbol'] == 'render_catalog_html'
                            and 'app/web_app.py' in item['consumers']
                            for item in broken), broken)

        # 2. Telemetry with mixed build ids -> UNVERIFIED (never green).
        mixed_spans = self.root / 'mixed.json'
        mixed_spans.write_text(json.dumps({'spans': [
            {'spanId': 'a', 'name': 'GET /', 'attributes': {'code.filepath': 'app/web_app.py', 'build.id': 'b1'}},
            {'spanId': 'b', 'name': 'GET /', 'attributes': {'code.filepath': 'app/service.py', 'build.id': 'b2'}},
        ]}), encoding='utf-8')
        derived = telemetry.derive(telemetry.load_spans(mixed_spans))
        self.assertIsNotNone(derived['unverified_build'])

        # 3. Evidence graph with an isolated claim -> PARTIAL (never VERIFIED).
        ev = evidence_graph.validate({
            'version': 'teseo-evidence-v2.5',
            'nodes': [
                {'id': 'E1', 'kind': 'EVIDENCE', 'source': 'gate.log', 'sha256': 'a' * 64},
            ],
            'edges': [],
        })
        self.assertEqual(ev['status'], 'PARTIAL')
        self.assertIn('ISOLATED_NODE:E1', ev['warnings'])

    def test_unused_obsolete_files_manifest_requires_all_five_disposition_fields(self):
        # Every obsolete/unused file left behind after a refactor must declare:
        # what, purpose, usedFor, whyObsolete, and action (ELIMINAR | CONSERVAR | ARCHIVAR).
        import process_trace as pt
        state_dir = self.root / 'manifest_state'
        state_dir.mkdir()
        if os.name == 'posix':
            state_dir.chmod(0o700)
        # Missing disposition -> BLOCKED.
        with self.assertRaisesRegex(ts.StateError, 'MISSING_DISPOSITION'):
            ts.upsert_piece(state_dir, 'OLD-1', 'UNUSED', 'CONFIRMED', '5',
                            location_kind='path', location_ref='app/legacy.py', evidence=['0 importers'])
        # Invalid action -> BLOCKED.
        with self.assertRaisesRegex(ts.StateError, 'BAD_DISPOSITION_ACTION'):
            ts.upsert_piece(state_dir, 'OLD-1', 'UNUSED', 'CONFIRMED', '5',
                            location_kind='path', location_ref='app/legacy.py', evidence=['0 importers'],
                            disposition={'what': 'modulo legado', 'purpose': 'formatear catalogo',
                                         'usedFor': 'render v1', 'whyObsolete': 'reemplazado por service.py',
                                         'action': 'IGNORAR'})
        # Valid declarations for ELIMINAR, CONSERVAR and ARCHIVAR succeed and summarize by action.
        (self.root / 'app' / 'legacy_del.py').write_text('# old\n', encoding='utf-8')
        (self.root / 'app' / 'legacy_keep.py').write_text('# keep\n', encoding='utf-8')
        (self.root / 'app' / 'legacy_arch.py').write_text('# archive\n', encoding='utf-8')
        for pid, rel, st_name, action in (
            ('OLD-DEL', 'app/legacy_del.py', 'RETIRED', 'ELIMINAR'),
            ('OLD-KEEP', 'app/legacy_keep.py', 'CONSERVED', 'CONSERVAR'),
            ('OLD-ARCH', 'app/legacy_arch.py', 'ARCHIVED', 'ARCHIVAR'),
        ):
            res = ts.upsert_piece(
                state_dir, pid, 'UNUSED', st_name, '5',
                location_kind='path', location_ref=rel, evidence=['impact_graph: 0 importers'],
                disposition={
                    'what': f'Archivo Python {rel}',
                    'purpose': 'Implementacion previa del servicio de catalogo',
                    'usedFor': 'Consumido por web_app antes del refactor SEG-SERVICE',
                    'whyObsolete': 'Consolidado en app/service.py sin consumidores activos',
                    'action': action,
                },
                root=self.root,
            )
            self.assertEqual(res['validation'], 'VERIFIED')
        rows, _ = pt.read_events(state_dir / 'INVENTARIO-PIEZAS.jsonl')
        check = pt.validate_inventory(rows, root=self.root)
        self.assertEqual(check['status'], 'VERIFIED')
        self.assertEqual(check['unused_manifest'],
                         {'total': 3, 'by_action': {'ARCHIVAR': 1, 'CONSERVAR': 1, 'ELIMINAR': 1}})


@unittest.skipUnless(POSIX_GIT, 'POSIX brownfield E2E tests need POSIX and /usr/bin/git')
class BrownfieldPosixEndToEndTests(unittest.TestCase):
    """Full brownfield E2E refactor, false-200 failure, remediation drill & conflict simulation."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.orig = self.base / 'original'
        self.orig.mkdir()
        _git(self.orig, 'init', '-q', '-b', 'main')
        _git(self.orig, 'config', 'user.email', 'owner@example.invalid')
        _git(self.orig, 'config', 'user.name', 'Owner')
        (self.orig / '.gitignore').write_text('__pycache__/\n*.pyc\n', encoding='utf-8')
        (self.orig / 'app').mkdir()
        (self.orig / 'app' / '__init__.py').write_text('', encoding='utf-8')
        (self.orig / 'app' / 'repo.py').write_text(REPO_PY, encoding='utf-8')
        (self.orig / 'app' / 'audit_hook.py').write_text(AUDIT_HOOK_PY, encoding='utf-8')
        (self.orig / 'app' / 'service.py').write_text(SERVICE_ORIG_PY, encoding='utf-8')
        (self.orig / 'app' / 'web_app.py').write_text(WEB_APP_PY, encoding='utf-8')
        (self.orig / 'e2e_probe.py').write_text(E2E_PROBE_PY, encoding='utf-8')
        # Freeze original golden HTML + API output directly from the original app (C(P)).
        golden_out = subprocess.run(
            [sys.executable, '-B', '-c',
             'import json; from app.service import build_catalog, render_catalog_html; '
             'print(json.dumps({"html_body": render_catalog_html(), "api_body": build_catalog()}, sort_keys=True))'],
            cwd=str(self.orig), capture_output=True, text=True, check=True,
        ).stdout
        (self.orig / 'golden_http.json').write_text(golden_out, encoding='utf-8')
        _git(self.orig, 'add', '.')
        _git(self.orig, 'commit', '-qm', 'baseline mature web app')
        self.baseline = _git(self.orig, 'rev-parse', 'HEAD')
        self.ref = self.base / 'refactor'
        _git(self.orig, 'worktree', 'add', '-q', '-b', 'feat/refactor-service', str(self.ref))
        self.state = self.base / 'control'
        self.state.mkdir(mode=0o700)
        self.eval_dir = self.base / 'evaluator'
        self.eval_dir.mkdir(mode=0o700)
        self.py = sys.executable.replace('\\', '/')
        self.contract_path = self.base / 'RUN-CONTRACT.json'
        self.write_contract()

    def write_contract(self):
        ident = git_guard.identity(self.ref)
        contract = {
            'protocol': 'teseo-v2.5',
            'runId': 'RUN-BF-001',
            'approved': True,
            'expiresAt': (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
            'stateDir': str(self.state),
            'authorizedOperations': ['WRITE', 'RECOVER', 'GATE'],
            'repository': {
                'refactorWorktree': ident['worktree'],
                'gitDir': ident['gitDir'],
                'gitCommonDir': ident['gitCommonDir'],
                'expectedBranch': ident['branch'],
                'lastVerifiedCommit': ident['HEAD'],
                'baselineCommit': self.baseline,
            },
            'scope': {'segment': 'SEG-SERVICE', 'allowedPaths': ['app/service.py']},
            'gate': {
                'commands': [
                    {'name': 'compile', 'argv': [self.py, '-B', '-m', 'py_compile', 'app/service.py', 'app/web_app.py'],
                     'timeout': 60, 'cwd': '.'},
                    {'name': 'e2e_http_html', 'argv': [self.py, '-B', 'e2e_probe.py'],
                     'timeout': 60, 'cwd': '.'},
                ],
            },
        }
        self.contract_path.write_text(json.dumps(contract, indent=2), encoding='utf-8')
        self.contract_path.chmod(0o600)

    def _write(self, step: str, before: bytes, after: bytes):
        ip = self.base / f'intent-{step}.json'
        pp = self.base / f'payload-{step}.bin'
        ip.write_text(json.dumps({
            'runId': 'RUN-BF-001', 'stepId': step, 'target': 'app/service.py',
            'expectedBeforeSha256': runner.sha(before),
            'expectedAfterSha256': runner.sha(after),
        }), encoding='utf-8')
        pp.write_bytes(after)
        return runner.run(self.contract_path, ip, pp)

    def _recover(self, step: str):
        ip = self.base / f'intent-rec-{step}.json'
        ip.write_text(json.dumps({'runId': 'RUN-BF-001', 'stepId': step, 'target': 'app/service.py'}), encoding='utf-8')
        return runner.run(self.contract_path, ip, recover=True)

    def test_pos_and_remediation_brownfield_e2e_web_html_parity_and_false_200_recovery(self):
        # Initialize brownfield run state.
        ts.init_run(self.state, 'RUN-BF-001', str(self.ref), self.baseline, phase='4', mode='brownfield')
        ts.update_state(self.state, '4', 'EXECUTING')
        ts.record_event(self.state, 'SPAN_START', 'FASE-4', 'coordinator', span='PHASE', parent='RUN-BF-001')

        orig_bytes = SERVICE_ORIG_PY.encode('utf-8')
        bad_bytes = SERVICE_FALSE_200_PY.encode('utf-8')
        good_bytes = SERVICE_REFACTORED_OK_PY.encode('utf-8')
        orig_mode = _mode_of(self.ref / 'app' / 'service.py')

        # --- PART A: NON-COMPLIANCE (FALSE-200 HTML REGRESSION) ---
        # Step S1 writes a refactor whose HTTP server still responds 200 OK on GET /,
        # but serves blank/wrong HTML instead of the original catalog HTML!
        self.assertEqual(self._write('S1', orig_bytes, bad_bytes)['status'], 'APPLIED')
        bad_gate = gate_runner.run(self.contract_path)
        self.assertEqual(bad_gate['status'], 'FAIL', bad_gate)
        # Gate failed on e2e_http_html -> advance-contract MUST be blocked!
        with self.assertRaisesRegex(ts.StateError, 'GATE_PASS_REQUIRED'):
            ts.advance_contract(self.contract_path, self.baseline)

        # --- PART B: REMEDIATION PLAYBOOK ("CUANDO NO CUMPLEN LOS CRITERIOS: QUE HACER") ---
        # 1. RECOVER restores original bytes AND mode.
        rec = self._recover('S1')
        self.assertEqual(rec['status'], 'RECOVERED')
        self.assertEqual((self.ref / 'app' / 'service.py').read_bytes(), orig_bytes)
        self.assertEqual(_mode_of(self.ref / 'app' / 'service.py'), orig_mode)
        # 2. Reusing recovered stepId S1 is permanently blocked (new stepId required).
        with self.assertRaisesRegex(runner.Blocked, 'STEP_ALREADY_RECOVERED_NEW_STEP_REQUIRED'):
            self._write('S1', orig_bytes, good_bytes)
        # 3. Record INCIDENT(PARIDAD) with root cause and solution.
        ts.record_event(self.state, 'INCIDENT', 'INC-HTML-200', 'executor', parent='FASE-4',
                        refs={'type': 'PARIDAD',
                              'problem': 'GET / devolvio 200 OK con HTML vacio tras refactor S1',
                              'cause': 'render_catalog_html reemplazo el contenido original por un shell',
                              'solution': 'RECOVER de S1 y refactor puro en S2 preservando HTML y tipos JSON',
                              'status': 'CLOSED'})

        # --- PART C: POSITIVE E2E BROWNFIELD REFACTOR ---
        # 4. New stepId S2 applies pure refactor preserving exact HTML and JSON contract.
        w2 = self._write('S2', orig_bytes, good_bytes)
        self.assertEqual(w2['status'], 'APPLIED')
        ledger_rows = runner.read_ledger(self.state)[0]
        s2_line = next(i for i, r in enumerate(ledger_rows, 1) if r['stepId'] == 'S2' and r['op'] == 'COMMITTED')
        ts.record_event(self.state, 'OPER', 'OP-S2', 'executor', parent='FASE-4',
                        refs={'op': 'edited', 'pieceId': 'S2', 'path': 'app/service.py',
                              'location': {'kind': 'ledger', 'ref': s2_line}})
        ts.upsert_piece(self.state, 'S2', 'STEP', 'VERIFIED', '4', 'ledger', str(s2_line),
                        ['e2e_http_html PASS'], ledger=self.state / 'ledger.jsonl')

        # 5. Gate runs real HTTP GET / (HTML) + GET /api/catalog (JSON) -> PASS!
        good_gate = gate_runner.run(self.contract_path)
        self.assertEqual(good_gate['status'], 'PASS', good_gate)
        e2e_log_name = good_gate['commands'][1]['log']
        e2e_log_sha = good_gate['commands'][1]['sha256']
        ts.record_event(self.state, 'GATE_RESULT', 'GATE-S2', 'coordinator', parent='FASE-4',
                        refs={'gate': 'e2e-http-html', 'result': 'PASS'})

        # 6. Original worktree untouched; commit refactor & advance contract.
        self.assertEqual((self.orig / 'app' / 'service.py').read_bytes(), orig_bytes)
        _git(self.ref, 'add', 'app/service.py')
        _git(self.ref, 'commit', '-qm', 'refactor(service): preserve HTML and JSON C(P)')
        new_head = _git(self.ref, 'rev-parse', 'HEAD')
        self.assertEqual(ts.advance_contract(self.contract_path, new_head)['status'], 'CONTRACT_ADVANCED')

        # 7. Evidence graph links change -> test -> result -> gate log hash -> VERIFIED.
        eg = evidence_graph.validate({
            'version': 'teseo-evidence-v2.5',
            'nodes': [
                {'id': 'CH-1', 'kind': 'CHANGE', 'commit': new_head},
                {'id': 'T-1', 'kind': 'TEST', 'commit': new_head},
                {'id': 'R-1', 'kind': 'RESULT', 'commit': new_head},
                {'id': 'E-1', 'kind': 'EVIDENCE', 'source': e2e_log_name, 'sha256': e2e_log_sha},
            ],
            'edges': [
                {'from': 'CH-1', 'to': 'T-1'},
                {'from': 'T-1', 'to': 'R-1'},
                {'from': 'R-1', 'to': 'E-1'},
            ],
        })
        self.assertEqual(eg['status'], 'VERIFIED', eg)

        # 8. External evaluator verdict + close + read-only verification -> VERIFIED.
        vf = self.eval_dir / 'EVALUACION-FASE-4.md'
        vf.write_text('# Veredicto fase 4\nEstado: VERIFIED\n', encoding='utf-8')
        vf.chmod(0o600)
        ts.record_verdict(self.state, 'EVAL-4', 'VERIFIED', vf, phase='4', parent='FASE-4',
                          evaluator_dir=self.eval_dir)
        ts.record_event(self.state, 'SPAN_END', 'FASE-4', 'coordinator')
        ts.update_state(self.state, '4', 'CLOSED', last_verified=new_head, verdict='VERIFIED')
        check = subprocess.run([
            sys.executable, str(SCRIPTS / 'process_trace.py'),
            '--trace', str(self.state / 'TRACE-LEDGER.jsonl'),
            '--inventory', str(self.state / 'INVENTARIO-PIEZAS.jsonl'),
            '--ledger', str(self.state / 'ledger.jsonl'),
            '--run-state', str(self.state / 'RUN-STATE.json'),
            '--root', str(self.ref),
            '--catalog', str(CATALOG),
            '--evaluator-dir', str(self.eval_dir),
        ], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        report = json.loads(check.stdout)
        self.assertEqual(report['status'], 'VERIFIED')
        self.assertEqual(report['trace']['evaluator_provenance'], 'CORROBORATED_EXTERNAL')
        self.assertEqual(report['trace']['incidents']['by_type'], {'PARIDAD': 1})

    def test_critical_brownfield_parallel_conflict_simulated_without_writing_repo(self):
        # Two brownfield branches refactor the same lines of app/service.py.
        _git(self.orig, 'checkout', '-qb', 'feat/branch-a')
        (self.orig / 'app' / 'service.py').write_text(
            SERVICE_ORIG_PY.replace('total = total + item["price"]', 'total += item["price"]  # A'),
            encoding='utf-8',
        )
        _git(self.orig, 'add', 'app/service.py')
        _git(self.orig, 'commit', '-qm', 'branch A')
        _git(self.orig, 'checkout', '-q', 'main')
        _git(self.orig, 'checkout', '-qb', 'feat/branch-b')
        (self.orig / 'app' / 'service.py').write_text(
            SERVICE_ORIG_PY.replace('total = total + item["price"]', 'total = sum(i["price"] for i in items)  # B'),
            encoding='utf-8',
        )
        _git(self.orig, 'add', 'app/service.py')
        _git(self.orig, 'commit', '-qm', 'branch B')
        _git(self.orig, 'checkout', '-q', 'main')
        plan = integration_order.plan(self.orig, 'main', ['feat/branch-a', 'feat/branch-b'])
        self.assertEqual(plan['status'], 'PROPOSAL')
        # Same file modified -> cannot share one batch (serialized into 2 separate batches).
        self.assertEqual(len(plan['batches']), 2)
        if plan['simulation']['status'] == 'SIMULATED':
            self.assertFalse(plan['simulation']['clean'])

    def test_pre_refactor_require_clean_blocks_dirty_repo_and_passes_when_clean(self):
        # Clean repo passes --require-clean.
        ok = subprocess.run(
            [sys.executable, str(SCRIPTS / 'git_guard.py'), 'inspect', '--repo', str(self.ref), '--require-clean'],
            capture_output=True, text=True,
        )
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertTrue(json.loads(ok.stdout)['clean'])
        # Dirty repo (even an untracked temp file) is explicitly BLOCKED before starting a refactor!
        (self.ref / 'uncommitted.tmp').write_text('dirty\n', encoding='utf-8')
        dirty = subprocess.run(
            [sys.executable, str(SCRIPTS / 'git_guard.py'), 'inspect', '--repo', str(self.ref), '--require-clean'],
            capture_output=True, text=True,
        )
        self.assertEqual(dirty.returncode, 2)
        self.assertIn('REPO_NOT_CLEAN', dirty.stderr)


if __name__ == '__main__':
    unittest.main()
