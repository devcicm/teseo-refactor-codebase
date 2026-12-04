"""Tests for scripts/contract_check.py: producer-consumer API, endpoint & HTML contracts."""
from __future__ import annotations
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import contract_check as cc  # noqa: E402


def sample_contract() -> dict:
    return {
        'version': 'teseo-service-contract-v1',
        'producers': [
            {
                'id': 'web-home',
                'method': 'GET',
                'path': '/',
                'controller': 'app/web_app.py:Handler.do_GET',
                'status': 200,
                'contentType': 'text/html',
                'htmlMarkers': ['<title>Astillero Teseo</title>', '<h1>Catalogo del Barco</h1>'],
                'referencedAssets': ['/static/app.js'],
            },
            {
                'id': 'static-app-js',
                'method': 'GET',
                'path': '/static/app.js',
                'controller': 'app/web_app.py:Handler.do_GET',
                'status': 200,
                'contentType': 'application/javascript',
            },
            {
                'id': 'api-catalog',
                'method': 'GET',
                'path': '/api/catalog',
                'controller': 'app/web_app.py:Handler.do_GET',
                'status': 200,
                'contentType': 'application/json',
                'responseSchema': {'count': 'integer', 'total': 'integer', 'items': 'array'},
            },
        ],
        'consumers': [
            {
                'id': 'fe-navigation',
                'consumer': 'frontend/browser',
                'method': 'GET',
                'path': '/',
                'expectedStatus': 200,
                'expectedContentType': 'text/html',
                'requiredHtmlMarkers': ['<title>Astillero Teseo</title>', '<h1>Catalogo del Barco</h1>'],
            },
            {
                'id': 'fe-catalog-widget',
                'consumer': 'frontend/static/app.js',
                'method': 'GET',
                'path': '/api/catalog',
                'expectedStatus': 200,
                'expectedContentType': 'application/json',
                'requiredFields': {'count': 'integer', 'total': 'integer', 'items': 'array'},
            },
        ],
    }


class ContractCheckTests(unittest.TestCase):
    def test_static_alignment_verifies_connected_producers_and_consumers(self):
        res = cc.validate_contract_alignment(sample_contract())
        self.assertEqual(res['status'], 'VERIFIED', res)
        self.assertEqual((res['producers'], res['consumers']), (3, 2))

    def test_static_alignment_blocks_missing_endpoint_asset_type_drift_and_bare_html(self):
        # 1. Consumer expects endpoint not exposed by any producer -> BLOCKED.
        c1 = sample_contract()
        c1['consumers'].append({
            'id': 'fe-orders', 'consumer': 'frontend/orders.js',
            'method': 'GET', 'path': '/api/orders', 'expectedStatus': 200,
        })
        r1 = cc.validate_contract_alignment(c1)
        self.assertEqual(r1['status'], 'BLOCKED')
        self.assertIn('fe-orders:CONSUMER_ENDPOINT_MISSING:GET:/api/orders', r1['problems'])

        # 2. HTML producer references an asset that no producer serves -> BLOCKED.
        c2 = sample_contract()
        c2['producers'][0]['referencedAssets'] = ['/static/missing.css']
        r2 = cc.validate_contract_alignment(c2)
        self.assertEqual(r2['status'], 'BLOCKED')
        self.assertIn('web-home:MISSING_REFERENCED_ASSET:/static/missing.css', r2['problems'])

        # 3. Consumer expects integer 'total' while producer declares string -> BLOCKED.
        c3 = sample_contract()
        c3['producers'][2]['responseSchema']['total'] = 'string'
        r3 = cc.validate_contract_alignment(c3)
        self.assertEqual(r3['status'], 'BLOCKED')
        self.assertTrue(any('CONSUMER_FIELD_TYPE_MISMATCH:total' in p for p in r3['problems']))

        # 4. HTML route declaring no htmlMarkers ("200 porque si") -> BLOCKED.
        c4 = sample_contract()
        c4['producers'][0]['htmlMarkers'] = []
        r4 = cc.validate_contract_alignment(c4)
        self.assertEqual(r4['status'], 'BLOCKED')
        self.assertIn('web-home:HTML_ROUTE_WITHOUT_MARKERS', r4['problems'])

    def test_observations_reject_false_200_html_type_drift_and_400_500_errors(self):
        c = sample_contract()
        # Zero observations -> UNVERIFIED (degraded oracle never green).
        empty = cc.verify_observations(c, {})
        self.assertEqual(empty['status'], 'UNVERIFIED')

        # False-200 blank HTML + int->float type drift + 500 on asset -> BLOCKED.
        bad = cc.verify_observations(c, {
            'web-home': {'status': 200, 'contentType': 'text/html',
                         'body': '<!doctype html><html><body>Loading...</body></html>'},
            'static-app-js': {'status': 500, 'contentType': 'text/plain', 'body': 'internal error'},
            'api-catalog': {'status': 200, 'contentType': 'application/json',
                            'body': {'count': True, 'total': 200.0, 'items': []}},
        })
        self.assertEqual(bad['status'], 'BLOCKED')
        probs = ' '.join(bad['problems'])
        self.assertIn('web-home:HTML_MARKER_MISSING:<title>Astillero Teseo</title>', probs)
        self.assertIn('web-home:ASSET_REF_MISSING_IN_HTML:/static/app.js', probs)
        self.assertIn('static-app-js:HTTP_ERROR_STATUS:500', probs)
        self.assertIn('api-catalog:FIELD_TYPE_MISMATCH:count:want=integer,got=boolean', probs)
        self.assertIn('api-catalog:FIELD_TYPE_MISMATCH:total:want=integer,got=number', probs)

        # Controller returning 400 Bad Request -> BLOCKED.
        bad400 = cc.verify_observations(c, {
            'web-home': {'status': 200, 'contentType': 'text/html; charset=utf-8',
                         'body': '<html><head><title>Astillero Teseo</title><script src="/static/app.js"></script></head><body><h1>Catalogo del Barco</h1></body></html>'},
            'static-app-js': {'status': 200, 'contentType': 'application/javascript', 'body': 'window.OK=1;'},
            'api-catalog': {'status': 400, 'contentType': 'application/json', 'body': '{"error":"bad"}'},
        })
        self.assertEqual(bad400['status'], 'BLOCKED')
        self.assertTrue(any('HTTP_ERROR_STATUS:400' in p for p in bad400['problems']))

    def test_live_loopback_http_verification_pass_and_refuses_remote_by_default(self):
        c = sample_contract()
        # Non-loopback host is refused by default.
        with self.assertRaisesRegex(cc.ContractError, 'NON_LOOPBACK_HOST_REFUSED'):
            cc.fetch_live_observations(c, 'https://example.com')

        # Spin up a real loopback HTTP server serving valid HTML, JS asset and typed JSON.
        class GoodHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/':
                    body = (b'<!doctype html><html><head><title>Astillero Teseo</title>'
                            b'<script src="/static/app.js"></script></head>'
                            b'<body><h1>Catalogo del Barco</h1></body></html>')
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == '/static/app.js':
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/javascript')
                    self.end_headers()
                    self.wfile.write(b'window.APP = true;\n')
                elif self.path == '/api/catalog':
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'count': 2, 'total': 200, 'items': []}).encode('utf-8'))
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), GoodHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cpath = Path(td) / 'service-contract.json'
                cpath.write_text(json.dumps(c), encoding='utf-8')
                proc = subprocess.run(
                    [sys.executable, str(SCRIPTS / 'contract_check.py'),
                     '--contract', str(cpath), '--base-url', f'http://127.0.0.1:{port}'],
                    capture_output=True, text=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                report = json.loads(proc.stdout)
                self.assertEqual((report['status'], report['checked'], report['total']), ('VERIFIED', 3, 3))
        finally:
            server.shutdown()
            server.server_close()

    def test_full_payment_contract_flow_form_post_controller_sqlite_db_and_confirm(self):
        # Mirrors the owner's concrete flow:
        # Frontend form (person + amount + "Cobrar" button) -> POST /api/payments ->
        # Controller validates & inserts into SQLite DB -> API 200 confirmation ->
        # GET /api/payments verifies persisted row.
        import sqlite3
        db = sqlite3.connect(':memory:', check_same_thread=False)
        db.execute('CREATE TABLE payments (id INTEGER PRIMARY KEY AUTOINCREMENT, person TEXT NOT NULL, amount REAL NOT NULL)')
        db.commit()

        contract = {
            'version': 'teseo-service-contract-v1',
            'producers': [
                {
                    'id': 'web-pay-form',
                    'method': 'GET',
                    'path': '/pay',
                    'controller': 'payments/web.py:PaymentHandler.do_GET',
                    'status': 200,
                    'contentType': 'text/html',
                    'htmlMarkers': ['<form', 'name="person"', 'name="amount"', '>Cobrar</button>'],
                    'referencedAssets': ['/static/pay.js'],
                },
                {
                    'id': 'static-pay-js',
                    'method': 'GET',
                    'path': '/static/pay.js',
                    'controller': 'payments/web.py:PaymentHandler.do_GET',
                    'status': 200,
                    'contentType': 'application/javascript',
                },
                {
                    'id': 'api-create-payment',
                    'method': 'POST',
                    'path': '/api/payments',
                    'controller': 'payments/controller.py:create_payment',
                    'status': 200,
                    'contentType': 'application/json',
                    'requestSchema': {'person': 'string', 'amount': 'number'},
                    'sampleRequest': {'person': 'Ana', 'amount': 150.5},
                    'responseSchema': {'ok': 'boolean', 'paymentId': 'integer', 'person': 'string', 'amount': 'number'},
                    'persistence': {'store': 'sqlite:payments', 'operation': 'INSERT', 'verifyEndpoint': 'api-list-payments'},
                },
                {
                    'id': 'api-list-payments',
                    'method': 'GET',
                    'path': '/api/payments',
                    'controller': 'payments/controller.py:list_payments',
                    'status': 200,
                    'contentType': 'application/json',
                    'responseSchema': {'count': 'integer', 'payments': 'array'},
                },
            ],
            'consumers': [
                {
                    'id': 'fe-pay-page',
                    'consumer': 'frontend/pay.html',
                    'method': 'GET',
                    'path': '/pay',
                    'expectedStatus': 200,
                    'expectedContentType': 'text/html',
                    'requiredHtmlMarkers': ['<form', '>Cobrar</button>'],
                },
                {
                    'id': 'fe-pay-submit',
                    'consumer': 'frontend/static/pay.js',
                    'method': 'POST',
                    'path': '/api/payments',
                    'expectedStatus': 200,
                    'expectedContentType': 'application/json',
                    'sentFields': {'person': 'string', 'amount': 'number'},
                    'requiredFields': {'ok': 'boolean', 'paymentId': 'integer'},
                },
                {
                    'id': 'fe-pay-history',
                    'consumer': 'frontend/static/pay.js',
                    'method': 'GET',
                    'path': '/api/payments',
                    'expectedStatus': 200,
                    'expectedContentType': 'application/json',
                    'requiredFields': {'count': 'integer', 'payments': 'array'},
                },
            ],
        }

        # Negative static check: consumer omits required 'amount' request field -> BLOCKED before running!
        broken_req = json.loads(json.dumps(contract))
        del broken_req['consumers'][1]['sentFields']['amount']
        bad_align = cc.validate_contract_alignment(broken_req)
        self.assertEqual(bad_align['status'], 'BLOCKED')
        self.assertIn('fe-pay-submit:CONSUMER_REQUEST_FIELD_MISSING:amount', bad_align['problems'])

        class PaymentHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/pay':
                    html = (b'<!doctype html><html><head><script src="/static/pay.js"></script></head>'
                            b'<body><form><input name="person"><input name="amount">'
                            b'<button type="submit">Cobrar</button></form></body></html>')
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.end_headers()
                    self.wfile.write(html)
                elif self.path == '/static/pay.js':
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/javascript')
                    self.end_headers()
                    self.wfile.write(b'async function cobrar(){}\n')
                elif self.path == '/api/payments':
                    rows = db.execute('SELECT id, person, amount FROM payments ORDER BY id').fetchall()
                    payload = {'count': len(rows),
                               'payments': [{'id': r[0], 'person': r[1], 'amount': r[2]} for r in rows]}
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps(payload).encode('utf-8'))
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                if self.path == '/api/payments':
                    length = int(self.headers.get('Content-Length', '0'))
                    data = json.loads(self.rfile.read(length).decode('utf-8'))
                    cur = db.execute('INSERT INTO payments (person, amount) VALUES (?, ?)',
                                     (data['person'], data['amount']))
                    db.commit()
                    reply = {'ok': True, 'paymentId': cur.lastrowid,
                             'person': data['person'], 'amount': data['amount']}
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps(reply).encode('utf-8'))
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), PaymentHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            report = cc.fetch_live_observations(contract, f'http://127.0.0.1:{port}')
            self.assertEqual(report['status'], 'VERIFIED', report)
            self.assertEqual(report['checked'], 4)
            # Confirm the row truly reached SQLite through the live POST -> Controller -> DB chain!
            rows = db.execute('SELECT person, amount FROM payments').fetchall()
            self.assertEqual(rows, [('Ana', 150.5)])
        finally:
            server.shutdown()
            server.server_close()
            db.close()

    def test_environment_probe_checks_db_origin_and_env_vars_without_leaking_secrets(self):
        # 1. Safe local development .env + local sqlite DB -> passes --check-safe-env (exit 0).
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / '.env').write_text(
                'NODE_ENV=development\nDATABASE_URL=sqlite:///local.db\nAPI_SECRET=TOP_SECRET_LOCAL\n',
                encoding='utf-8',
            )
            env_clean = {k: v for k, v in dict(__import__('os').environ).items()
                         if k not in {'NODE_ENV', 'APP_ENV', 'ENV', 'ENVIRONMENT', 'ASPNETCORE_ENVIRONMENT', 'DATABASE_URL'}}
            proc_ok = subprocess.run(
                [sys.executable, str(SCRIPTS / 'environment_probe.py'), str(d), '--check-safe-env'],
                capture_output=True, text=True, env=env_clean,
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
            out_ok = json.loads(proc_ok.stdout)
            self.assertEqual(out_ok['env_and_database']['safety_status'], 'LOCAL_ISOLATED')
            self.assertNotIn('TOP_SECRET_LOCAL', proc_ok.stdout)

        # 2. Production env + remote/prod DB with credentials -> BLOCKED (exit 2) & credentials REDACTED!
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / '.env').write_text(
                'NODE_ENV=production\n'
                'DATABASE_URL=postgres://admin:SUPER_SECRET_PASS_999@db.prod.rds.amazonaws.com:5432/ventas_prod\n',
                encoding='utf-8',
            )
            proc_bad = subprocess.run(
                [sys.executable, str(SCRIPTS / 'environment_probe.py'), str(d), '--check-safe-env'],
                capture_output=True, text=True, env=env_clean,
            )
            self.assertEqual(proc_bad.returncode, 2, proc_bad.stdout + proc_bad.stderr)
            self.assertNotIn('SUPER_SECRET_PASS_999', proc_bad.stdout)
            self.assertNotIn('admin', proc_bad.stdout)
            out_bad = json.loads(proc_bad.stdout)
            self.assertEqual(out_bad['env_and_database']['safety_status'], 'BLOCKED_PRODUCTION_OR_REMOTE_TARGET')
            risks = ' '.join(out_bad['env_and_database']['risks'])
            self.assertIn('PRODUCTION_ENV:.env:NODE_ENV=production', risks)
            self.assertIn('UNISOLATED_DB_ORIGIN:.env:DATABASE_URL:PRODUCTION_NAMED', risks)

        # 3. Missing required env keys declared in .env.example -> INCOMPLETE_CONFIG_ASK_OWNER.
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / '.env.example').write_text('NODE_ENV=development\nTESEO_REQUIRED_KEY_XYZ=change_me\n', encoding='utf-8')
            (d / '.env').write_text('NODE_ENV=development\n', encoding='utf-8')
            proc_inc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'environment_probe.py'), str(d)],
                capture_output=True, text=True, env=env_clean,
            )
            self.assertEqual(proc_inc.returncode, 0, proc_inc.stderr)
            out_inc = json.loads(proc_inc.stdout)
            self.assertEqual(out_inc['env_and_database']['safety_status'], 'INCOMPLETE_CONFIG_ASK_OWNER')
            self.assertIn('TESEO_REQUIRED_KEY_XYZ', out_inc['env_and_database']['missing_required_env_keys'])


if __name__ == '__main__':
    unittest.main()
