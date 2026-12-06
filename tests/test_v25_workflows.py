"""Tests for Teseo v2.5 multi-workflow business-logic, service catalog,
FE/BE strict typing parity, agentic browser-use console-error gate,
missing-resource permission gate, and ISO/IEC 25010 tagging.
"""
from __future__ import annotations
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_CHECK = ROOT / 'scripts' / 'workflow_check.py'
sys.path.insert(0, str(ROOT / 'scripts'))
import workflow_check as wc  # noqa: E402


def _base_registry() -> dict:
    return {
        'version': 'teseo-workflow-registry-v1',
        'governance': {
            'permitted': [
                'Refactorizacion incremental preservando contratos FE/BE y persistencia SQLite local',
                'Ejecucion de pruebas loopback y browser-use sobre entornos aislados',
            ],
            'prohibited': [
                'Modificar esquemas o datos en bases de datos de produccion',
                'Sustituir pruebas browser-use E2E por curl simple',
            ],
            'technicalDebt': [
                {
                    'id': 'TD-001',
                    'area': 'billing-export',
                    'description': 'El exportador CSV sincrono bloquea el hilo principal con >10k filas',
                    'impact': 'Latencia elevada en descargas masivas',
                    'mitigationPlan': 'Migrar a streaming paginado en changeset separado',
                }
            ],
        },
        'services': [
            {
                'id': 'auth-api',
                'name': 'Servicio Interno de Autenticacion',
                'kind': 'internal',
                'protocol': 'http',
                'endpointOrHost': '127.0.0.1',
                'owner': 'platform-team',
                'requiredEnvVars': ['AUTH_SIGNING_MODE'],
            },
            {
                'id': 'billing-web-api',
                'name': 'Servicio Interno de Cobros y UI',
                'kind': 'internal',
                'protocol': 'http',
                'endpointOrHost': '127.0.0.1',
                'owner': 'billing-team',
                'requiredEnvVars': ['BILLING_DB_PATH'],
            },
            {
                'id': 'stripe-gateway',
                'name': 'Pasarela Externa de Pagos',
                'kind': 'external',
                'protocol': 'https',
                'endpointOrHost': 'api.stripe.com',
                'owner': 'external-vendor',
                'isolationPolicy': 'mock-local-sandbox',
                'requiredEnvVars': ['STRIPE_MODE'],
            },
        ],
        'workflows': [
            {
                'id': 'auth-session',
                'name': 'Flujo de autenticacion y validacion de sesion',
                'domain': 'auth',
                'workspace': 'apps/auth',
                'isolation': 'stateless-bearer-token-per-run',
                'preconditions': ['Usuario semilla activo en memoria local'],
                'expectedFinalState': 'Token emitido y perfil autenticado devuelto con HTTP 200',
                'requiresBrowserE2E': False,
                'iso25010Characteristics': ['security', 'functional_suitability', 'testability'],
                'steps': [
                    {
                        'id': 'login',
                        'serviceId': 'auth-api',
                        'kind': 'api',
                        'method': 'POST',
                        'path': '/api/auth/login',
                        'controller': 'auth.controllers.login',
                        'formSchema': {'email': 'string', 'pin': 'integer'},
                        'requestSchema': {'email': 'string', 'pin': 'integer'},
                        'responseSchema': {'access_token': 'string', 'role': 'string', 'active': 'boolean'},
                        'consumerExpectedFields': {'access_token': 'string', 'active': 'boolean'},
                        'sampleRequest': {'email': 'ana@example.local', 'pin': 1234},
                        'extract': {'access_token': 'access_token'},
                        'expectedStatus': 200,
                        'expectedContentType': 'application/json',
                    },
                    {
                        'id': 'me',
                        'serviceId': 'auth-api',
                        'kind': 'api',
                        'method': 'GET',
                        'path': '/api/auth/me',
                        'controller': 'auth.controllers.me',
                        'headers': {'Authorization': 'Bearer {{access_token}}'},
                        'responseSchema': {'email': 'string', 'authenticated': 'boolean'},
                        'consumerExpectedFields': {'email': 'string', 'authenticated': 'boolean'},
                        'expectedStatus': 200,
                        'expectedContentType': 'application/json',
                    },
                ],
            },
            {
                'id': 'billing-charge',
                'name': 'Flujo de cobro UI -> API -> Controlador -> SQLite -> Confirmacion',
                'domain': 'billing',
                'workspace': 'apps/billing',
                'isolation': 'isolated-temp-sqlite-db',
                'preconditions': ['Base SQLite limpia con tabla charges'],
                'expectedFinalState': 'Cobro insertado en SQLite y confirmado por GET 200',
                'requiresBrowserE2E': True,
                'iso25010Characteristics': ['functional_suitability', 'reliability', 'maintainability'],
                'steps': [
                    {
                        'id': 'render-form',
                        'serviceId': 'billing-web-api',
                        'kind': 'ui_form',
                        'method': 'GET',
                        'path': '/cobrar',
                        'expectedStatus': 200,
                        'expectedContentType': 'text/html',
                        'htmlMarkers': ['<form id="charge-form">', 'Cobrar'],
                    },
                    {
                        'id': 'submit-charge',
                        'serviceId': 'billing-web-api',
                        'kind': 'api',
                        'method': 'POST',
                        'path': '/api/charges',
                        'controller': 'billing.controllers.create_charge',
                        'formSchema': {'customer': 'string', 'amount': 'number', 'taxExempt': 'boolean'},
                        'requestSchema': {'customer': 'string', 'amount': 'number', 'taxExempt': 'boolean'},
                        'responseSchema': {'id': 'integer', 'customer': 'string', 'amount': 'number', 'saved': 'boolean'},
                        'consumerExpectedFields': {'id': 'integer', 'saved': 'boolean'},
                        'sampleRequest': {'customer': 'Carlos', 'amount': 250.5, 'taxExempt': False},
                        'extract': {'charge_id': 'id'},
                        'expectedStatus': 200,
                        'expectedContentType': 'application/json',
                    },
                    {
                        'id': 'confirm-charge',
                        'serviceId': 'billing-web-api',
                        'kind': 'persistence',
                        'method': 'GET',
                        'path': '/api/charges/{{charge_id}}',
                        'responseSchema': {'id': 'integer', 'customer': 'string', 'amount': 'number', 'saved': 'boolean'},
                        'consumerExpectedFields': {'id': 'integer', 'amount': 'number'},
                        'expectedStatus': 200,
                        'expectedContentType': 'application/json',
                    },
                ],
            },
        ],
    }


def _clean_browser_evidence() -> dict:
    return {
        'billing-charge': {
            'tool': 'browser-use',
            'consoleCaptureEnabled': True,
            'networkCaptureEnabled': True,
            'visitedUrls': ['http://127.0.0.1/cobrar'],
            'actions': ['navigate:/cobrar', 'fill:customer', 'fill:amount', 'click:submit'],
            'consoleErrors': [],
            'pageErrors': [],
            'failedRequests': [],
            'domAssertions': [{'selector': '#charge-form', 'passed': True}],
        }
    }


def _start_live_server(db_path: Path):
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute('CREATE TABLE charges (id INTEGER PRIMARY KEY AUTOINCREMENT, customer TEXT, amount REAL)')
    conn.commit()
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send_json(self, code: int, payload: dict):
            raw = json.dumps(payload).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == '/api/auth/me':
                if self.headers.get('Authorization') == 'Bearer tok-demo-999':
                    self._send_json(200, {'email': 'ana@example.local', 'authenticated': True})
                else:
                    self._send_json(401, {'error': 'unauthorized'})
                return
            if self.path == '/cobrar':
                html = '<!doctype html><html><body><form id="charge-form"><button>Cobrar</button></form></body></html>'
                raw = html.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path.startswith('/api/charges/'):
                cid = int(self.path.rsplit('/', 1)[-1])
                with lock:
                    row = conn.execute('SELECT id, customer, amount FROM charges WHERE id=?', (cid,)).fetchone()
                if not row:
                    self._send_json(404, {'error': 'not_found'})
                    return
                self._send_json(200, {'id': row[0], 'customer': row[1], 'amount': row[2], 'saved': True})
                return
            self._send_json(404, {'error': 'unknown'})

        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0'))
            body = json.loads(self.rfile.read(length).decode('utf-8')) if length else {}
            if self.path == '/api/auth/login':
                if body.get('email') == 'ana@example.local' and body.get('pin') == 1234:
                    self._send_json(200, {'access_token': 'tok-demo-999', 'role': 'admin', 'active': True})
                else:
                    self._send_json(401, {'error': 'bad_credentials'})
                return
            if self.path == '/api/charges':
                with lock:
                    cur = conn.execute(
                        'INSERT INTO charges (customer, amount) VALUES (?, ?)',
                        (body['customer'], float(body['amount'])),
                    )
                    conn.commit()
                    cid = cur.lastrowid
                self._send_json(200, {'id': cid, 'customer': body['customer'], 'amount': body['amount'], 'saved': True})
                return
            self._send_json(404, {'error': 'unknown'})

    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, conn


class WorkflowCheckTests(unittest.TestCase):
    def test_live_multi_workflow_replay_with_sqlite_token_redaction_and_browser_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            server, conn = _start_live_server(t / 'billing.sqlite')
            try:
                reg = _base_registry()
                # Remove unused external service so static warnings stay empty (strict VERIFIED).
                reg['services'] = [s for s in reg['services'] if s['id'] != 'stripe-gateway']
                reg_p = t / 'registry.json'
                br_p = t / 'browser.json'
                reg_p.write_text(json.dumps(reg), encoding='utf-8')
                br_p.write_text(json.dumps(_clean_browser_evidence()), encoding='utf-8')

                proc = subprocess.run(
                    [
                        sys.executable, str(WORKFLOW_CHECK),
                        '--registry', str(reg_p),
                        '--base-url', f'http://127.0.0.1:{server.server_port}',
                        '--browser-evidence', str(br_p),
                        '--env-keys', 'AUTH_SIGNING_MODE,BILLING_DB_PATH',
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                out = json.loads(proc.stdout)
                self.assertEqual(out['status'], 'VERIFIED')
                self.assertEqual(out['checkedWorkflows'], 2)
                self.assertEqual(out['checkedSteps'], 5)
                # Sensitive token must be redacted in the output report.
                self.assertEqual(out['extractedVarsRedacted']['auth-session']['access_token'], '<REDACTED>')
                self.assertNotIn('tok-demo-999', proc.stdout)
                self.assertEqual(out['browserE2E']['status'], 'VERIFIED')
            finally:
                server.shutdown()
                server.server_close()
                conn.close()

    def test_fe_be_form_and_schema_typing_mismatches_block(self):
        reg = _base_registry()
        step = reg['workflows'][1]['steps'][1]
        step['formSchema'] = {'customer': 'string', 'amount': 'string', 'extraField': 'boolean'}
        res = wc.validate_registry(reg)
        self.assertEqual(res['status'], 'BLOCKED')
        self.assertTrue(any('FORM_TYPE_MISMATCH:amount' in p for p in res['problems']))
        self.assertTrue(any('FORM_MISSING_REQUEST_FIELD:taxExempt' in p for p in res['problems']))
        self.assertTrue(any('FORM_EXTRA_UNDECLARED_FIELD:extraField' in p for p in res['problems']))

    def test_runtime_bool_is_not_accepted_as_integer(self):
        reg = _base_registry()
        reg['services'] = [s for s in reg['services'] if s['id'] != 'stripe-gateway']
        obs = {
            'auth-session': {
                'login': {'status': 200, 'contentType': 'application/json',
                          'body': {'access_token': 'x', 'role': 'u', 'active': True}},
                'me': {'status': 200, 'contentType': 'application/json',
                       'body': {'email': 'a@b', 'authenticated': True}},
            },
            'billing-charge': {
                'render-form': {'status': 200, 'contentType': 'text/html', 'body': '<form id="charge-form">Cobrar</form>'},
                'submit-charge': {'status': 200, 'contentType': 'application/json',
                                  'body': {'id': True, 'customer': 'C', 'amount': 10, 'saved': True}},
                'confirm-charge': {'status': 200, 'contentType': 'application/json',
                                   'body': {'id': 1, 'customer': 'C', 'amount': 10, 'saved': True}},
            },
        }
        res = wc.verify_workflow_observations(reg, obs, browser_evidence=_clean_browser_evidence())
        self.assertEqual(res['status'], 'BLOCKED')
        self.assertTrue(any('RESPONSE_FIELD_TYPE_MISMATCH:id:want=integer,got=boolean' in p for p in res['problems']))

    def test_service_catalog_blocks_undeclared_and_unisolated_external(self):
        reg = _base_registry()
        reg['services'][2].pop('isolationPolicy')
        reg['workflows'][0]['steps'][0]['serviceId'] = 'ghost-service'
        res = wc.validate_registry(reg)
        self.assertEqual(res['status'], 'BLOCKED')
        self.assertIn('stripe-gateway:EXTERNAL_SERVICE_WITHOUT_ISOLATION_POLICY', res['problems'])
        self.assertTrue(any('UNDECLARED_SERVICE:ghost-service' in p for p in res['problems']))

    def test_live_replay_refuses_external_service_and_non_loopback_host(self):
        reg = _base_registry()
        with self.assertRaises(wc.WorkflowError) as ctx:
            wc.replay_live_workflows(reg, 'https://prod.example.com')
        self.assertIn('NON_LOOPBACK_HOST_REFUSED', str(ctx.exception))

        reg['workflows'][0]['steps'][0]['serviceId'] = 'stripe-gateway'
        with self.assertRaises(wc.WorkflowError) as ctx2:
            wc.replay_live_workflows(reg, 'http://127.0.0.1:9999')
        self.assertIn('EXTERNAL_SERVICE_LIVE_CALL_REFUSED', str(ctx2.exception))

    def test_governance_permitted_prohibited_and_technical_debt_enforced(self):
        reg = _base_registry()
        reg['governance'] = {'permitted': [], 'prohibited': [], 'technicalDebt': [{'id': 'TD-1'}]}
        res = wc.validate_registry(reg)
        self.assertEqual(res['status'], 'BLOCKED')
        self.assertIn('GOVERNANCE_PERMITTED_EMPTY', res['problems'])
        self.assertIn('GOVERNANCE_PROHIBITED_EMPTY', res['problems'])
        self.assertTrue(any('TECHNICAL_DEBT_INCOMPLETE' in p for p in res['problems']))

    def test_browser_e2e_blocks_missing_curl_disabled_console_and_runtime_errors(self):
        reg = _base_registry()
        static = wc.validate_registry(reg)
        wfs = static['_workflows_by_id']

        # Missing evidence when requiresBrowserE2E=True
        missing = wc.validate_browser_evidence(wfs, None)
        self.assertEqual(missing['status'], 'BLOCKED')
        self.assertIn('billing-charge:BROWSER_EVIDENCE_MISSING', missing['problems'])

        # Substituting curl for real browser-use + consoleCaptureEnabled=False
        fake = {
            'billing-charge': {
                'tool': 'curl',
                'consoleCaptureEnabled': False,
                'networkCaptureEnabled': False,
                'visitedUrls': [],
                'actions': [],
                'consoleErrors': [],
                'pageErrors': [],
                'failedRequests': [],
            }
        }
        r_fake = wc.validate_browser_evidence(wfs, fake)
        self.assertEqual(r_fake['status'], 'BLOCKED')
        self.assertIn('billing-charge:BROWSER_TOOL_NOT_REAL_BROWSER:curl', r_fake['problems'])
        self.assertIn('billing-charge:BROWSER_CONSOLE_CAPTURE_DISABLED', r_fake['problems'])
        self.assertIn('billing-charge:BROWSER_NETWORK_CAPTURE_DISABLED', r_fake['problems'])

        # Real browser-use capturing console error, pageError and 500 failedRequest
        noisy = _clean_browser_evidence()
        noisy['billing-charge']['consoleErrors'] = ['TypeError: Cannot read properties of undefined']
        noisy['billing-charge']['pageErrors'] = ['Uncaught ReferenceError: chargeTotal is not defined']
        noisy['billing-charge']['failedRequests'] = [{'url': '/static/app.js', 'status': 404}]
        r_noisy = wc.validate_browser_evidence(wfs, noisy)
        self.assertEqual(r_noisy['status'], 'BLOCKED')
        self.assertIn('billing-charge:BROWSER_CONSOLE_ERRORS:1', r_noisy['problems'])
        self.assertIn('billing-charge:BROWSER_PAGE_ERRORS:1', r_noisy['problems'])
        self.assertIn('billing-charge:BROWSER_NETWORK_ERRORS:1', r_noisy['problems'])

        # Explicitly justified allowedConsolePatterns only filters the declared pattern
        noisy['billing-charge']['pageErrors'] = []
        noisy['billing-charge']['failedRequests'] = []
        noisy['billing-charge']['allowedConsolePatterns'] = [
            {'pattern': 'Cannot read properties of undefined', 'reason': 'Known third-party widget issue TD-002'}
        ]
        r_allowed = wc.validate_browser_evidence(wfs, noisy)
        self.assertEqual(r_allowed['status'], 'VERIFIED')

    def test_missing_resource_permission_gate_blocks_and_asks_owner(self):
        resources = [
            {
                'id': 'browser-use-cli',
                'kind': 'cli',
                'name': 'teseo-nonexistent-browser-use-bin',
                'purpose': 'Ejecutar verificacion E2E agentica con captura de consola',
                'installHint': 'pip install browser-use && playwright install chromium',
            },
            {
                'id': 'playwright-mod',
                'kind': 'python_module',
                'name': 'teseo_nonexistent_playwright_pkg',
                'purpose': 'Controlar Chromium headless y escuchar console/pageerror',
                'installHint': 'pip install playwright',
            },
        ]
        report = wc.check_required_resources(resources)
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertEqual(report['reason'], 'RESOURCE_MISSING_ASK_PERMISSION')
        self.assertEqual(report['permissionRequest']['actionRequired'], 'ASK_OWNER_PERMISSION')
        self.assertFalse(report['permissionRequest']['autoInstallAllowed'])
        self.assertEqual(len(report['missingResources']), 2)

        # CLI exit code 2 on missing resource
        with tempfile.TemporaryDirectory() as tmp:
            reg = _base_registry()
            reg['requiredResources'] = resources
            p = Path(tmp) / 'reg.json'
            p.write_text(json.dumps(reg), encoding='utf-8')
            proc = subprocess.run(
                [sys.executable, str(WORKFLOW_CHECK), '--registry', str(p), '--check-resources'],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 2)
            out = json.loads(proc.stdout)
            self.assertEqual(out['reason'], 'RESOURCE_MISSING_ASK_PERMISSION')

        # Present resources pass cleanly
        ok = wc.check_required_resources(
            [
                {'id': 'py-json', 'kind': 'python_module', 'name': 'json', 'purpose': 'stdlib'},
                {'id': 'env-ok', 'kind': 'env_var', 'name': 'TESEO_TEST_FLAG', 'purpose': 'flag'},
            ],
            env_override={'TESEO_TEST_FLAG': '1'},
        )
        self.assertEqual(ok['status'], 'VERIFIED')

    def test_missing_env_keys_invalid_iso25010_and_zero_checked_unverified(self):
        reg = _base_registry()
        reg['workflows'][0]['iso25010Characteristics'] = ['not_an_iso_metric']
        res = wc.validate_registry(reg, available_env_keys={'AUTH_SIGNING_MODE'})
        self.assertEqual(res['status'], 'BLOCKED')
        self.assertIn('auth-session:INVALID_ISO25010_CHARACTERISTIC', res['problems'])
        self.assertIn('billing-web-api:MISSING_ENV_VAR:BILLING_DB_PATH', res['problems'])

        # Zero observations => UNVERIFIED (degraded oracle)
        reg2 = _base_registry()
        reg2['workflows'][1]['requiresBrowserE2E'] = False
        reg2['services'] = [s for s in reg2['services'] if s['id'] != 'stripe-gateway']
        unv = wc.verify_workflow_observations(reg2, {})
        self.assertEqual(unv['status'], 'UNVERIFIED')
        self.assertIn('ZERO_WORKFLOW_STEPS_CHECKED', unv['warnings'])

    def test_critical_technical_debt_blocked_and_browser_evidence_sha256_enforced(self):
        import hashlib
        reg = _base_registry()
        reg['services'] = [s for s in reg['services'] if s['id'] != 'stripe-gateway']
        reg['governance']['technicalDebt'][0]['severity'] = 'critical'
        blocked = wc.validate_registry(reg)
        self.assertEqual(blocked['status'], 'BLOCKED')
        self.assertIn('TECHNICAL_DEBT_CRITICAL_NOT_ALLOWED:TD-001', blocked['problems'])

        # SHA-256 corroboration on --browser-evidence prevents spoofing/tampering
        reg['governance']['technicalDebt'][0]['severity'] = 'medium'
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            reg_p = t / 'reg.json'
            br_p = t / 'browser.json'
            reg_p.write_text(json.dumps(reg), encoding='utf-8')
            br_bytes = json.dumps(_clean_browser_evidence()).encode('utf-8')
            br_p.write_bytes(br_bytes)
            good_sha = hashlib.sha256(br_bytes).hexdigest()

            ok = subprocess.run(
                [sys.executable, str(WORKFLOW_CHECK), '--registry', str(reg_p),
                 '--browser-evidence', str(br_p), '--browser-evidence-sha256', good_sha],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

            bad = subprocess.run(
                [sys.executable, str(WORKFLOW_CHECK), '--registry', str(reg_p),
                 '--browser-evidence', str(br_p), '--browser-evidence-sha256', '0' * 64],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(bad.returncode, 2)
            self.assertIn('BROWSER_EVIDENCE_SHA256_MISMATCH', bad.stderr)

    def test_api_step_requires_method_path_and_blocks_overbroad_console_pattern(self):
        reg = _base_registry()
        reg['workflows'][0]['steps'][0].pop('method')
        res = wc.validate_registry(reg)
        self.assertEqual(res['status'], 'BLOCKED')
        self.assertIn('auth-session.login:API_STEP_MISSING_METHOD_OR_PATH', res['problems'])

        wfs = wc.validate_registry(_base_registry())['_workflows_by_id']
        ev = _clean_browser_evidence()
        ev['billing-charge']['allowedConsolePatterns'] = [{'pattern': 'e', 'reason': 'too short'}]
        br = wc.validate_browser_evidence(wfs, ev)
        self.assertEqual(br['status'], 'BLOCKED')
        self.assertIn('billing-charge:OVERBROAD_ALLOWED_CONSOLE_PATTERN', br['problems'])

    def test_service_categories_cloud_isolation_browser_fingerprints_and_utf8_bom(self):
        reg = _base_registry()
        reg['services'][0]['category'] = 'auth'
        reg['services'][1]['category'] = 'billing'
        reg['services'][2]['category'] = 'cloud'
        # Cloud service without isolationPolicy must BLOCK even if kind='internal'
        reg['services'][2]['kind'] = 'internal'
        reg['services'][2].pop('isolationPolicy')
        res = wc.validate_registry(reg)
        self.assertEqual(res['status'], 'BLOCKED')
        self.assertIn('stripe-gateway:EXTERNAL_SERVICE_WITHOUT_ISOLATION_POLICY', res['problems'])

        # Browser page-fingerprint self-comparison and mismatch detection
        reg['services'][2]['isolationPolicy'] = 'local-cloud-emulator'
        wfs = wc.validate_registry(reg)['_workflows_by_id']
        ev = _clean_browser_evidence()
        ev['billing-charge']['referenceSource'] = 'run-1'
        ev['billing-charge']['observedSource'] = 'run-1'
        ev['billing-charge']['referenceFingerprints'] = ['a1b2c3d4']
        ev['billing-charge']['observedFingerprints'] = ['a1b2c3d4']
        self_cmp = wc.validate_browser_evidence(wfs, ev)
        self.assertEqual(self_cmp['status'], 'BLOCKED')
        self.assertIn('billing-charge:BROWSER_FINGERPRINT_SELF_COMPARISON', self_cmp['problems'])

        ev['billing-charge']['observedSource'] = 'run-2'
        ev['billing-charge']['observedFingerprints'] = ['deadbeef']
        mismatch = wc.validate_browser_evidence(wfs, ev)
        self.assertEqual(mismatch['status'], 'BLOCKED')
        self.assertIn('billing-charge:BROWSER_FINGERPRINT_MISMATCH', mismatch['problems'])

        # UTF-8 BOM tolerance on CLI JSON input (Windows PowerShell E23 regression)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'bom_reg.json'
            reg['services'] = [s for s in reg['services'] if s['id'] != 'stripe-gateway']
            p.write_bytes(b'\xef\xbb\xbf' + json.dumps(reg).encode('utf-8'))
            proc = subprocess.run(
                [sys.executable, str(WORKFLOW_CHECK), '--registry', str(p)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == '__main__':
    unittest.main()
