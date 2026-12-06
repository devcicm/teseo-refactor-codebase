#!/usr/bin/env python3
"""Teseo v2.5: multi-workflow business-logic, service catalog, FE/BE typing,
agentic browser-use console-error verifier, and missing-resource permission gate.

Zero external dependencies (Python stdlib only). Passive by default: makes NO
network calls and installs NO packages.

Capabilities:
  1. Multi-workflow business-logic registry (teseo-workflow-registry-v1):
     - Registers multiple independent workflows (auth, billing, topics, workspaces)
       with preconditions, ordered steps, isolation policy, and expectedFinalState.
     - Validates strict FE <-> BE form, requestSchema, responseSchema, and
       consumerExpectedFields typing parity (boolean != integer, float != integer).
  2. Internal & external service catalog:
     - Every workflow step must reference a declared serviceId (no ghost services).
     - External services must declare an isolationPolicy (mock/sandbox/stub/emulator).
  3. Explicit governance declarations:
     - Requires non-empty permitted[] and prohibited[] boundaries plus structured
       technicalDebt[] entries (id, area, description, impact, mitigationPlan).
  4. Agentic browser-use E2E & mandatory browser console-error validation:
     - Rejects HTTP-only substitutes (curl/urllib) when requiresBrowserE2E=true.
     - Requires consoleCaptureEnabled=true and networkCaptureEnabled=true.
     - Blocks on uncaught consoleErrors, pageErrors, failedRequests, or failed DOM
       assertions.
  5. Missing-resource permission gate (RESOURCE_MISSING_ASK_PERMISSION):
     - Passively checks requiredResources (cli, python_module, file, env_var).
     - If any resource is missing, returns BLOCKED (exit 2) with a structured
       permissionRequest instructing the agent to ask the owner for permission.
  6. Opt-in loopback replay (--base-url):
     - Executes ordered HTTP steps with {{var}} chaining (e.g. login token ->
       protected endpoint -> DB persistence -> GET confirmation), redacting secrets
       in the output report and refusing non-loopback hosts unless --allow-remote.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request

REGISTRY_VERSION = 'teseo-workflow-registry-v1'
HTTP_METHODS = {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'}
JSON_TYPES = {'string', 'integer', 'number', 'boolean', 'array', 'object', 'null'}
SERVICE_KINDS = {'internal', 'external'}
SERVICE_CATEGORIES = {
    'api', 'business_logic', 'billing', 'auth', 'cloud',
    'storage', 'messaging', 'worker', 'ui',
}
SERVICE_PROTOCOLS = {'http', 'https', 'grpc', 'ws', 'wss', 'queue', 'db', 'ipc', 'browser'}
STEP_KINDS = {'ui_form', 'api', 'controller', 'persistence', 'event', 'browser_action'}
RESOURCE_KINDS = {'cli', 'python_module', 'file', 'env_var'}
DEBT_SEVERITIES = {'low', 'medium', 'high', 'critical'}
HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}
REAL_BROWSER_TOOLS = {
    'browser-use', 'playwright', 'puppeteer', 'selenium', 'cypress',
    'chrome-devtools', 'webdriver', 'antigravity-browser',
}
ISO25010_CHARACTERISTICS = {
    'functional_suitability', 'performance_efficiency', 'compatibility',
    'usability', 'reliability', 'security', 'maintainability', 'portability',
    'modularity', 'reusability', 'analyzability', 'modifiability', 'testability',
}
SENSITIVE_KEY_RE = re.compile(r'(token|secret|password|passwd|auth|key|cookie|credential)', re.I)
TEMPLATE_VAR_RE = re.compile(r'\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}')
MAX_BODY_BYTES = 2_000_000


class WorkflowError(ValueError):
    pass


def _strict_json(text: str):
    def reject_dup(pairs):
        seen = set()
        for k, _ in pairs:
            if k in seen:
                raise WorkflowError(f'DUPLICATE_KEY:{k}')
            seen.add(k)
        return dict(pairs)

    def reject_const(name):
        raise WorkflowError(f'NON_FINITE_CONSTANT:{name}')

    return json.loads(text, object_pairs_hook=reject_dup, parse_constant=reject_const)


def _json_type_of(value) -> str:
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'boolean'
    if isinstance(value, int):
        return 'integer'
    if isinstance(value, float):
        return 'number'
    if isinstance(value, str):
        return 'string'
    if isinstance(value, list):
        return 'array'
    if isinstance(value, dict):
        return 'object'
    return 'unknown'


def _type_compatible(expected: str, actual: str) -> bool:
    if expected == actual:
        return True
    if expected == 'number' and actual == 'integer':
        return True
    return False


def _in_set(value, valid: set[str]) -> bool:
    return isinstance(value, str) and value in valid


def _validate_schema_map(schema, label: str, problems: list[str]) -> dict[str, str]:
    if schema is None:
        return {}
    if not isinstance(schema, dict):
        problems.append(f'{label}:BAD_SCHEMA')
        return {}
    out: dict[str, str] = {}
    for field, ftype in schema.items():
        if not isinstance(field, str) or not field.strip() or not _in_set(ftype, JSON_TYPES):
            problems.append(f'{label}:BAD_FIELD_TYPE:{field}')
        else:
            out[field] = ftype
    return out


def _non_empty_str(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _redact_extracted(data: dict) -> dict:
    out = {}
    for k, v in data.items():
        if SENSITIVE_KEY_RE.search(k):
            out[k] = '<REDACTED>'
        else:
            out[k] = v
    return out


def _render_templates(obj, variables: dict[str, str]):
    if isinstance(obj, str):
        def repl(m):
            key = m.group(1)
            if key not in variables:
                raise WorkflowError(f'UNRESOLVED_TEMPLATE_VAR:{key}')
            return str(variables[key])
        return TEMPLATE_VAR_RE.sub(repl, obj)
    if isinstance(obj, list):
        return [_render_templates(item, variables) for item in obj]
    if isinstance(obj, dict):
        return {k: _render_templates(v, variables) for k, v in obj.items()}
    return obj


def check_required_resources(resources: list, *, env_override: dict[str, str] | None = None,
                             which_fn=shutil.which, find_spec_fn=importlib.util.find_spec) -> dict:
    """Passively check required tools/modules/files/env vars. Never installs anything."""
    if not isinstance(resources, list):
        return {'status': 'BLOCKED', 'problems': ['BAD_REQUIRED_RESOURCES'], 'missingResources': []}
    env_map = os.environ if env_override is None else env_override
    checked = []
    missing = []
    problems = []
    for idx, res in enumerate(resources):
        tag = f'resource[{idx}]'
        if not isinstance(res, dict):
            problems.append(f'{tag}:NOT_OBJECT')
            continue
        rid = res.get('id')
        kind = res.get('kind')
        name = res.get('name')
        purpose = res.get('purpose')
        hint = res.get('installHint', '')
        if not _non_empty_str(rid) or kind not in RESOURCE_KINDS or not _non_empty_str(name) or not _non_empty_str(purpose):
            problems.append(f'{tag}:INVALID_RESOURCE_SPEC')
            continue
        present = False
        if kind == 'cli':
            present = which_fn(name) is not None
        elif kind == 'python_module':
            try:
                present = find_spec_fn(name) is not None
            except (ImportError, ValueError):
                present = False
        elif kind == 'file':
            present = Path(name).exists()
        elif kind == 'env_var':
            present = bool(env_map.get(name, ''))
        entry = {'id': rid, 'kind': kind, 'name': name, 'purpose': purpose, 'present': present}
        checked.append(entry)
        if not present:
            missing.append({
                'id': rid,
                'kind': kind,
                'name': name,
                'purpose': purpose,
                'installHint': hint if isinstance(hint, str) else '',
            })
    if problems:
        return {'status': 'BLOCKED', 'problems': sorted(problems), 'checked': checked, 'missingResources': missing}
    if missing:
        names = ', '.join(m['name'] for m in missing)
        return {
            'status': 'BLOCKED',
            'reason': 'RESOURCE_MISSING_ASK_PERMISSION',
            'problems': [f'RESOURCE_MISSING:{m["id"]}:{m["kind"]}:{m["name"]}' for m in missing],
            'checked': checked,
            'missingResources': missing,
            'permissionRequest': {
                'actionRequired': 'ASK_OWNER_PERMISSION',
                'autoInstallAllowed': False,
                'message': (
                    f'Faltan recursos requeridos ({names}). Detener ejecucion y solicitar '
                    'autorizacion explicita al dueno para obtenerlos/instalarlos o pedirle que los instale.'
                ),
                'resources': missing,
            },
        }
    return {'status': 'VERIFIED', 'problems': [], 'checked': checked, 'missingResources': []}


def validate_registry(registry: dict, *, available_env_keys: set[str] | None = None) -> dict:
    """Static validation of services, governance, workflows, FE/BE typing and ISO 25010 tags."""
    if not isinstance(registry, dict):
        raise WorkflowError('REGISTRY_NOT_OBJECT')
    problems: list[str] = []
    warnings: list[str] = []

    if registry.get('version') != REGISTRY_VERSION:
        problems.append('BAD_REGISTRY_VERSION')

    # 1. Governance: permitted, prohibited & technicalDebt
    gov = registry.get('governance')
    if not isinstance(gov, dict):
        problems.append('GOVERNANCE_MISSING')
    else:
        permitted = gov.get('permitted')
        prohibited = gov.get('prohibited')
        debt = gov.get('technicalDebt', [])
        if not isinstance(permitted, list) or not permitted or any(not _non_empty_str(x) for x in permitted):
            problems.append('GOVERNANCE_PERMITTED_EMPTY')
        if not isinstance(prohibited, list) or not prohibited or any(not _non_empty_str(x) for x in prohibited):
            problems.append('GOVERNANCE_PROHIBITED_EMPTY')
        if not isinstance(debt, list):
            problems.append('TECHNICAL_DEBT_BAD_TYPE')
        else:
            seen_debt: set[str] = set()
            for idx, item in enumerate(debt):
                if not isinstance(item, dict):
                    problems.append(f'TECHNICAL_DEBT_INCOMPLETE:item[{idx}]')
                    continue
                did = item.get('id')
                req_keys = ('id', 'area', 'description', 'impact', 'mitigationPlan')
                if any(not _non_empty_str(item.get(k)) for k in req_keys) or did in seen_debt:
                    problems.append(f'TECHNICAL_DEBT_INCOMPLETE:{did or idx}')
                else:
                    seen_debt.add(did)
                    sev = item.get('severity', 'medium')
                    if not _in_set(sev, DEBT_SEVERITIES):
                        problems.append(f'TECHNICAL_DEBT_BAD_SEVERITY:{did}:{sev}')
                    elif sev == 'critical':
                        problems.append(f'TECHNICAL_DEBT_CRITICAL_NOT_ALLOWED:{did}')

    # 2. Internal & External Service Catalog
    services_raw = registry.get('services')
    services_by_id: dict[str, dict] = {}
    if not isinstance(services_raw, list) or not services_raw:
        problems.append('MISSING_SERVICES_CATALOG')
    else:
        for idx, svc in enumerate(services_raw):
            tag = f'service[{idx}]'
            if not isinstance(svc, dict):
                problems.append(f'{tag}:NOT_OBJECT')
                continue
            sid = svc.get('id')
            if not _non_empty_str(sid) or sid in services_by_id:
                problems.append(f'{tag}:BAD_OR_DUPLICATE_ID')
                continue
            kind = svc.get('kind')
            category = svc.get('category', 'api')
            protocol = svc.get('protocol')
            if not _non_empty_str(svc.get('name')):
                problems.append(f'{sid}:MISSING_SERVICE_NAME')
            if not _in_set(kind, SERVICE_KINDS):
                problems.append(f'{sid}:BAD_SERVICE_KIND')
            if not _in_set(category, SERVICE_CATEGORIES):
                problems.append(f'{sid}:BAD_SERVICE_CATEGORY:{category}')
            if not _in_set(protocol, SERVICE_PROTOCOLS):
                problems.append(f'{sid}:BAD_SERVICE_PROTOCOL')
            if not _non_empty_str(svc.get('endpointOrHost')):
                problems.append(f'{sid}:MISSING_ENDPOINT_OR_HOST')
            if not _non_empty_str(svc.get('owner')):
                problems.append(f'{sid}:MISSING_SERVICE_OWNER')
            iso_policy = svc.get('isolationPolicy')
            if (kind == 'external' or category == 'cloud') and not _non_empty_str(iso_policy):
                problems.append(f'{sid}:EXTERNAL_SERVICE_WITHOUT_ISOLATION_POLICY')
            req_env = svc.get('requiredEnvVars', [])
            if not isinstance(req_env, list) or any(not _non_empty_str(k) for k in req_env):
                problems.append(f'{sid}:BAD_REQUIRED_ENV_VARS')
                req_env = []
            if available_env_keys is not None:
                for ek in req_env:
                    if ek not in available_env_keys:
                        problems.append(f'{sid}:MISSING_ENV_VAR:{ek}')
            services_by_id[sid] = {
                'id': sid,
                'name': svc.get('name'),
                'kind': kind,
                'category': category,
                'protocol': protocol,
                'endpointOrHost': svc.get('endpointOrHost'),
                'owner': svc.get('owner'),
                'isolationPolicy': iso_policy or '',
                'requiredEnvVars': req_env,
            }

    # 3. Business-logic workflows
    workflows_raw = registry.get('workflows')
    workflows_by_id: dict[str, dict] = {}
    used_services: set[str] = set()
    if not isinstance(workflows_raw, list) or not workflows_raw:
        problems.append('MISSING_WORKFLOWS')
    else:
        for widx, wf in enumerate(workflows_raw):
            wtag = f'workflow[{widx}]'
            if not isinstance(wf, dict):
                problems.append(f'{wtag}:NOT_OBJECT')
                continue
            wid = wf.get('id')
            if not _non_empty_str(wid) or wid in workflows_by_id:
                problems.append(f'{wtag}:BAD_OR_DUPLICATE_ID')
                continue
            if not _non_empty_str(wf.get('name')):
                problems.append(f'{wid}:MISSING_WORKFLOW_NAME')
            if not _non_empty_str(wf.get('domain')):
                problems.append(f'{wid}:MISSING_DOMAIN')
            if not _non_empty_str(wf.get('workspace')):
                problems.append(f'{wid}:MISSING_WORKSPACE')
            if not _non_empty_str(wf.get('isolation')):
                problems.append(f'{wid}:MISSING_ISOLATION_POLICY')
            if not _non_empty_str(wf.get('expectedFinalState')):
                problems.append(f'{wid}:MISSING_EXPECTED_FINAL_STATE')
            preconds = wf.get('preconditions', [])
            if not isinstance(preconds, list) or any(not _non_empty_str(p) for p in preconds):
                problems.append(f'{wid}:BAD_PRECONDITIONS')
            req_browser = wf.get('requiresBrowserE2E', False)
            if not isinstance(req_browser, bool):
                problems.append(f'{wid}:BAD_REQUIRES_BROWSER_E2E')
                req_browser = False
            iso_tags = wf.get('iso25010Characteristics', [])
            if not isinstance(iso_tags, list) or any(not _in_set(t, ISO25010_CHARACTERISTICS) for t in iso_tags):
                problems.append(f'{wid}:INVALID_ISO25010_CHARACTERISTIC')
            steps_raw = wf.get('steps')
            if not isinstance(steps_raw, list) or not steps_raw:
                problems.append(f'{wid}:EMPTY_WORKFLOW_STEPS')
                steps_raw = []

            norm_steps = []
            seen_steps: set[str] = set()
            for sidx, step in enumerate(steps_raw):
                stag = f'{wid}.step[{sidx}]'
                if not isinstance(step, dict):
                    problems.append(f'{stag}:NOT_OBJECT')
                    continue
                step_id = step.get('id')
                if not _non_empty_str(step_id) or step_id in seen_steps:
                    problems.append(f'{stag}:BAD_OR_DUPLICATE_STEP_ID')
                    continue
                seen_steps.add(step_id)
                sid = step.get('serviceId')
                if not _non_empty_str(sid) or sid not in services_by_id:
                    problems.append(f'{wid}.{step_id}:UNDECLARED_SERVICE:{sid}')
                else:
                    used_services.add(sid)
                skind = step.get('kind')
                if not _in_set(skind, STEP_KINDS):
                    problems.append(f'{wid}.{step_id}:BAD_STEP_KIND:{skind}')
                method = step.get('method')
                path = step.get('path')
                if method is not None and not _in_set(method, HTTP_METHODS):
                    problems.append(f'{wid}.{step_id}:BAD_HTTP_METHOD:{method}')
                if path is not None and (not isinstance(path, str) or not path.startswith('/')):
                    problems.append(f'{wid}.{step_id}:BAD_PATH:{path}')
                if skind in ('api', 'controller') and not _non_empty_str(step.get('controller')):
                    problems.append(f'{wid}.{step_id}:MISSING_CONTROLLER')
                if skind == 'api' and (not method or not path):
                    problems.append(f'{wid}.{step_id}:API_STEP_MISSING_METHOD_OR_PATH')
                if 'expectedStatus' in step and step['expectedStatus'] is None and method:
                    problems.append(f'{wid}.{step_id}:BAD_EXPECTED_STATUS')
                exp_status = step.get('expectedStatus', 200 if method else None)
                if exp_status is not None and (isinstance(exp_status, bool) or not isinstance(exp_status, int) or not 100 <= exp_status <= 599):
                    problems.append(f'{wid}.{step_id}:BAD_EXPECTED_STATUS')
                exp_ct = step.get('expectedContentType')
                if exp_ct is not None and not _non_empty_str(exp_ct):
                    problems.append(f'{wid}.{step_id}:BAD_EXPECTED_CONTENT_TYPE')
                html_markers = step.get('htmlMarkers', [])
                if not isinstance(html_markers, list) or any(not _non_empty_str(m) for m in html_markers):
                    problems.append(f'{wid}.{step_id}:BAD_HTML_MARKERS')
                    html_markers = []
                if isinstance(exp_ct, str) and 'text/html' in exp_ct.lower() and not html_markers:
                    problems.append(f'{wid}.{step_id}:HTML_ROUTE_WITHOUT_MARKERS')

                # Strict FE <-> BE form, request & response typing parity
                form_schema = _validate_schema_map(step.get('formSchema'), f'{wid}.{step_id}:form', problems)
                req_schema = _validate_schema_map(step.get('requestSchema'), f'{wid}.{step_id}:request', problems)
                resp_schema = _validate_schema_map(step.get('responseSchema'), f'{wid}.{step_id}:response', problems)
                cons_schema = _validate_schema_map(step.get('consumerExpectedFields'), f'{wid}.{step_id}:consumer', problems)

                if form_schema and req_schema:
                    for field, need_type in req_schema.items():
                        if field not in form_schema:
                            problems.append(f'{wid}.{step_id}:FORM_MISSING_REQUEST_FIELD:{field}')
                        elif not _type_compatible(need_type, form_schema[field]):
                            problems.append(
                                f'{wid}.{step_id}:FORM_TYPE_MISMATCH:{field}:be={need_type},fe={form_schema[field]}'
                            )
                    for field in form_schema:
                        if field not in req_schema:
                            problems.append(f'{wid}.{step_id}:FORM_EXTRA_UNDECLARED_FIELD:{field}')
                elif req_schema and skind == 'ui_form' and not form_schema:
                    problems.append(f'{wid}.{step_id}:UI_FORM_WITHOUT_FORM_SCHEMA')

                if cons_schema:
                    for field, want_type in cons_schema.items():
                        if field not in resp_schema:
                            problems.append(f'{wid}.{step_id}:CONSUMER_FIELD_MISSING_IN_RESPONSE:{field}')
                        elif not _type_compatible(want_type, resp_schema[field]):
                            problems.append(
                                f'{wid}.{step_id}:CONSUMER_TYPE_MISMATCH:{field}:fe={want_type},be={resp_schema[field]}'
                            )

                step_env = step.get('requiredEnvVars', [])
                if not isinstance(step_env, list) or any(not _non_empty_str(k) for k in step_env):
                    problems.append(f'{wid}.{step_id}:BAD_REQUIRED_ENV_VARS')
                    step_env = []
                if available_env_keys is not None:
                    for ek in step_env:
                        if ek not in available_env_keys:
                            problems.append(f'{wid}.{step_id}:MISSING_ENV_VAR:{ek}')

                extract = step.get('extract', {})
                if not isinstance(extract, dict) or any(not _non_empty_str(k) or not _non_empty_str(v) for k, v in extract.items()):
                    problems.append(f'{wid}.{step_id}:BAD_EXTRACT_MAP')
                    extract = {}

                norm_steps.append({
                    'id': step_id,
                    'serviceId': sid,
                    'kind': skind,
                    'method': method,
                    'path': path,
                    'controller': step.get('controller'),
                    'expectedStatus': exp_status,
                    'expectedContentType': exp_ct,
                    'htmlMarkers': html_markers,
                    'formSchema': form_schema,
                    'requestSchema': req_schema,
                    'responseSchema': resp_schema,
                    'consumerExpectedFields': cons_schema,
                    'sampleRequest': step.get('sampleRequest'),
                    'headers': step.get('headers', {}),
                    'extract': extract,
                })

            workflows_by_id[wid] = {
                'id': wid,
                'name': wf.get('name'),
                'domain': wf.get('domain'),
                'workspace': wf.get('workspace'),
                'isolation': wf.get('isolation'),
                'expectedFinalState': wf.get('expectedFinalState'),
                'requiresBrowserE2E': req_browser,
                'iso25010Characteristics': iso_tags,
                'steps': norm_steps,
            }

    for sid in sorted(services_by_id):
        if sid not in used_services:
            warnings.append(f'UNUSED_DECLARED_SERVICE:{sid}')

    problems.sort()
    warnings.sort()
    status = 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED'
    return {
        'status': status,
        'scope': 'STATIC_WORKFLOW_REGISTRY',
        'services': len(services_by_id),
        'internalServices': sum(1 for s in services_by_id.values() if s['kind'] == 'internal'),
        'externalServices': sum(1 for s in services_by_id.values() if s['kind'] == 'external'),
        'workflows': len(workflows_by_id),
        'problems': problems,
        'warnings': warnings,
        '_services_by_id': services_by_id,
        '_workflows_by_id': workflows_by_id,
    }


def validate_browser_evidence(workflows_by_id: dict[str, dict], browser_evidence: dict | None) -> dict:
    """Validate agentic browser-use E2E evidence and mandatory browser console-error capture."""
    required_wfs = [wid for wid, wf in sorted(workflows_by_id.items()) if wf['requiresBrowserE2E']]
    if not required_wfs and not browser_evidence:
        return {'status': 'VERIFIED', 'checked': 0, 'problems': [], 'results': []}
    if browser_evidence is None:
        return {
            'status': 'BLOCKED',
            'checked': 0,
            'problems': [f'{wid}:BROWSER_EVIDENCE_MISSING' for wid in required_wfs],
            'results': [],
        }
    if not isinstance(browser_evidence, dict):
        return {'status': 'BLOCKED', 'checked': 0, 'problems': ['BROWSER_EVIDENCE_NOT_OBJECT'], 'results': []}

    problems: list[str] = []
    results = []
    target_wfs = sorted(set(required_wfs) | set(browser_evidence.keys()))
    for wid in target_wfs:
        if wid not in workflows_by_id:
            problems.append(f'{wid}:UNKNOWN_WORKFLOW_IN_BROWSER_EVIDENCE')
            continue
        ev = browser_evidence.get(wid)
        if not isinstance(ev, dict):
            problems.append(f'{wid}:BROWSER_EVIDENCE_MISSING')
            results.append({'workflowId': wid, 'result': 'FAIL', 'problems': ['BROWSER_EVIDENCE_MISSING']})
            continue
        local: list[str] = []
        tool = str(ev.get('tool', '')).strip().lower()
        if tool not in REAL_BROWSER_TOOLS:
            local.append(f'BROWSER_TOOL_NOT_REAL_BROWSER:{tool or "missing"}')
        if ev.get('consoleCaptureEnabled') is not True:
            local.append('BROWSER_CONSOLE_CAPTURE_DISABLED')
        if ev.get('networkCaptureEnabled') is not True:
            local.append('BROWSER_NETWORK_CAPTURE_DISABLED')
        visited = ev.get('visitedUrls')
        actions = ev.get('actions')
        if not isinstance(visited, list) or not visited:
            local.append('BROWSER_VISITED_URLS_EMPTY')
        if not isinstance(actions, list) or not actions:
            local.append('BROWSER_ACTIONS_EMPTY')

        allowed_patterns = []
        raw_allowed = ev.get('allowedConsolePatterns', [])
        if not isinstance(raw_allowed, list):
            local.append('BAD_ALLOWED_CONSOLE_PATTERNS')
        else:
            for pat in raw_allowed:
                if isinstance(pat, dict) and _non_empty_str(pat.get('pattern')) and _non_empty_str(pat.get('reason')):
                    p_str = pat['pattern'].strip()
                    if len(p_str) < 8 or p_str in ('.*', '.+', '*'):
                        local.append('OVERBROAD_ALLOWED_CONSOLE_PATTERN')
                    else:
                        allowed_patterns.append(pat['pattern'])
                else:
                    local.append('BAD_ALLOWED_CONSOLE_PATTERN')

        console_errors = ev.get('consoleErrors')
        if not isinstance(console_errors, list):
            local.append('BAD_CONSOLE_ERRORS_FIELD')
        else:
            unmatched = [
                err for err in console_errors
                if not any(p in str(err) for p in allowed_patterns)
            ]
            if unmatched:
                local.append(f'BROWSER_CONSOLE_ERRORS:{len(unmatched)}')

        page_errors = ev.get('pageErrors')
        if not isinstance(page_errors, list):
            local.append('BAD_PAGE_ERRORS_FIELD')
        elif page_errors:
            local.append(f'BROWSER_PAGE_ERRORS:{len(page_errors)}')

        failed_reqs = ev.get('failedRequests')
        if not isinstance(failed_reqs, list):
            local.append('BAD_FAILED_REQUESTS_FIELD')
        elif failed_reqs:
            local.append(f'BROWSER_NETWORK_ERRORS:{len(failed_reqs)}')

        dom_asserts = ev.get('domAssertions', [])
        if not isinstance(dom_asserts, list):
            local.append('BAD_DOM_ASSERTIONS')
        else:
            for idx, da in enumerate(dom_asserts):
                if not isinstance(da, dict) or da.get('passed') is not True:
                    local.append(f'BROWSER_DOM_ASSERTION_FAILED:{idx}')

        # Optional page-fingerprint replay check: reference vs observed must be distinct objects
        ref_fp = ev.get('referenceFingerprints')
        obs_fp = ev.get('observedFingerprints')
        if ref_fp is not None or obs_fp is not None:
            if not isinstance(ref_fp, list) or not isinstance(obs_fp, list) or not ref_fp or not obs_fp:
                local.append('BAD_BROWSER_FINGERPRINTS')
            elif ev.get('referenceSource') and ev.get('referenceSource') == ev.get('observedSource'):
                local.append('BROWSER_FINGERPRINT_SELF_COMPARISON')
            elif ref_fp != obs_fp:
                local.append('BROWSER_FINGERPRINT_MISMATCH')

        for p in local:
            problems.append(f'{wid}:{p}')
        results.append({
            'workflowId': wid,
            'tool': tool,
            'consoleErrorCount': len(console_errors) if isinstance(console_errors, list) else -1,
            'pageErrorCount': len(page_errors) if isinstance(page_errors, list) else -1,
            'failedRequestCount': len(failed_reqs) if isinstance(failed_reqs, list) else -1,
            'result': 'FAIL' if local else 'PASS',
            'problems': local,
        })

    return {
        'status': 'BLOCKED' if problems else 'VERIFIED',
        'checked': len(results),
        'problems': sorted(problems),
        'results': results,
    }


def _check_step_observation(wid: str, step: dict, obs: dict, problems: list[str]) -> dict:
    sid = step['id']
    local: list[str] = []
    if not isinstance(obs, dict):
        problems.append(f'{wid}.{sid}:BAD_OBSERVATION')
        return {'stepId': sid, 'result': 'FAIL', 'problems': ['BAD_OBSERVATION']}

    if step['expectedStatus'] is not None:
        actual_status = obs.get('status')
        if actual_status != step['expectedStatus']:
            local.append(f'HTTP_STATUS_MISMATCH:expected={step["expectedStatus"]},actual={actual_status}')
        if isinstance(actual_status, int) and actual_status >= 400 and step['expectedStatus'] < 400:
            local.append(f'HTTP_ERROR_STATUS:{actual_status}')

    if step['expectedContentType']:
        actual_ct = str(obs.get('contentType', ''))
        if step['expectedContentType'].lower() not in actual_ct.lower():
            local.append(f'CONTENT_TYPE_MISMATCH:expected={step["expectedContentType"]},actual={actual_ct}')

    # Validate sent payload against strict requestSchema if captured
    if step['requestSchema'] and 'sentPayload' in obs:
        sent = obs.get('sentPayload')
        if not isinstance(sent, dict):
            local.append('SENT_PAYLOAD_NOT_OBJECT')
        else:
            for field, need_type in step['requestSchema'].items():
                if field not in sent:
                    local.append(f'MISSING_SENT_FIELD:{field}')
                else:
                    at = _json_type_of(sent[field])
                    if not _type_compatible(need_type, at):
                        local.append(f'SENT_FIELD_TYPE_MISMATCH:{field}:want={need_type},got={at}')

    body = obs.get('body')
    if step['responseSchema']:
        parsed = body
        if isinstance(body, str):
            try:
                parsed = _strict_json(body)
            except (ValueError, WorkflowError):
                local.append('INVALID_JSON_BODY')
                parsed = None
        if not isinstance(parsed, dict):
            if 'INVALID_JSON_BODY' not in local:
                local.append('JSON_BODY_NOT_OBJECT')
        else:
            for field, want_type in step['responseSchema'].items():
                if field not in parsed:
                    local.append(f'MISSING_RESPONSE_FIELD:{field}')
                else:
                    at = _json_type_of(parsed[field])
                    if not _type_compatible(want_type, at):
                        local.append(f'RESPONSE_FIELD_TYPE_MISMATCH:{field}:want={want_type},got={at}')

    if step['htmlMarkers']:
        html = body if isinstance(body, str) else ''
        if not html.strip():
            local.append('EMPTY_HTML_BODY')
        for marker in step['htmlMarkers']:
            if marker not in html:
                local.append(f'HTML_MARKER_MISSING:{marker}')

    for p in local:
        problems.append(f'{wid}.{sid}:{p}')
    return {'stepId': sid, 'result': 'FAIL' if local else 'PASS', 'problems': local}


def verify_workflow_observations(registry: dict, observations: dict, *,
                                 browser_evidence: dict | None = None,
                                 available_env_keys: set[str] | None = None) -> dict:
    static = validate_registry(registry, available_env_keys=available_env_keys)
    workflows = static.pop('_workflows_by_id', {})
    static.pop('_services_by_id', None)
    if static['status'] == 'BLOCKED':
        return {'status': 'BLOCKED', 'static': static, 'checkedWorkflows': 0, 'results': [],
                'problems': static['problems'], 'warnings': static['warnings']}
    if not isinstance(observations, dict):
        raise WorkflowError('OBSERVATIONS_NOT_OBJECT')

    problems: list[str] = []
    warnings: list[str] = list(static['warnings'])
    results = []
    missing_wfs = []
    checked_steps = 0

    for wid, wf in sorted(workflows.items()):
        wf_obs = observations.get(wid)
        if not isinstance(wf_obs, dict):
            missing_wfs.append(wid)
            results.append({'workflowId': wid, 'result': 'UNVERIFIED', 'steps': []})
            continue
        step_results = []
        wf_failed = False
        wf_missing_step = False
        for step in wf['steps']:
            sobs = wf_obs.get(step['id'])
            if sobs is None:
                wf_missing_step = True
                step_results.append({'stepId': step['id'], 'result': 'UNVERIFIED', 'problems': ['MISSING_OBSERVATION']})
                continue
            checked_steps += 1
            sr = _check_step_observation(wid, step, sobs, problems)
            if sr['result'] == 'FAIL':
                wf_failed = True
            step_results.append(sr)
        wf_status = 'FAIL' if wf_failed else 'PARTIAL' if wf_missing_step else 'PASS'
        if wf_missing_step:
            warnings.append(f'{wid}:PARTIAL_STEP_OBSERVATIONS')
        results.append({'workflowId': wid, 'domain': wf['domain'], 'result': wf_status, 'steps': step_results})

    browser_report = validate_browser_evidence(workflows, browser_evidence)
    problems.extend(browser_report['problems'])

    if problems:
        status = 'BLOCKED'
        if checked_steps == 0:
            warnings.append('ZERO_WORKFLOW_STEPS_CHECKED')
    elif checked_steps == 0:
        status = 'UNVERIFIED'
        warnings.append('ZERO_WORKFLOW_STEPS_CHECKED')
    elif missing_wfs or warnings:
        status = 'PARTIAL'
        if missing_wfs:
            warnings.append('MISSING_WORKFLOW_OBSERVATIONS:' + ','.join(sorted(missing_wfs)))
    else:
        status = 'VERIFIED'

    return {
        'status': status,
        'scope': 'MULTI_WORKFLOW_BUSINESS_LOGIC',
        'static': static,
        'checkedWorkflows': sum(1 for r in results if r['result'] in ('PASS', 'FAIL', 'PARTIAL')),
        'checkedSteps': checked_steps,
        'browserE2E': browser_report,
        'results': results,
        'problems': sorted(set(problems)),
        'warnings': sorted(set(warnings)),
    }


def replay_live_workflows(registry: dict, base_url: str, *, timeout: int = 10,
                          allow_remote: bool = False, allow_external: bool = False,
                          browser_evidence: dict | None = None,
                          available_env_keys: set[str] | None = None) -> dict:
    """Opt-in live loopback replay of ordered multi-step workflows with {{var}} chaining."""
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise WorkflowError('INVALID_BASE_URL')
    if not allow_remote and parsed.hostname not in LOOPBACK_HOSTS:
        raise WorkflowError(f'NON_LOOPBACK_HOST_REFUSED:{parsed.hostname}')

    static = validate_registry(registry, available_env_keys=available_env_keys)
    workflows = static.pop('_workflows_by_id', {})
    services = static.pop('_services_by_id', {})
    if static['status'] == 'BLOCKED':
        return {'status': 'BLOCKED', 'static': static, 'checkedWorkflows': 0, 'results': [],
                'problems': static['problems'], 'warnings': static['warnings']}

    base = base_url.rstrip('/')
    observations: dict[str, dict] = {}
    extracted_summary: dict[str, dict] = {}

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect)

    for wid, wf in workflows.items():
        wf_vars: dict[str, str] = {}
        wf_obs: dict[str, dict] = {}
        for step in wf['steps']:
            svc = services[step['serviceId']]
            if (svc['kind'] == 'external' or svc.get('category') == 'cloud') and not allow_external:
                raise WorkflowError(f'EXTERNAL_SERVICE_LIVE_CALL_REFUSED:{wid}.{step["id"]}:{svc["id"]}')
            if not step['method'] or not step['path']:
                continue
            try:
                rendered_path = _render_templates(step['path'], wf_vars)
                rendered_headers = _render_templates(step.get('headers', {}), wf_vars) if isinstance(step.get('headers'), dict) else {}
                rendered_payload = _render_templates(step['sampleRequest'], wf_vars) if step.get('sampleRequest') is not None else None
            except WorkflowError as exc:
                wf_obs[step['id']] = {'status': None, 'contentType': '', 'body': '', 'error': str(exc)}
                continue
            data_bytes = None
            if rendered_payload is not None:
                data_bytes = json.dumps(rendered_payload).encode('utf-8')
                if not any(k.lower() == 'content-type' for k in rendered_headers):
                    rendered_headers['Content-Type'] = 'application/json'
            req = urllib.request.Request(base + rendered_path, data=data_bytes, headers=rendered_headers, method=step['method'])
            try:
                with opener.open(req, timeout=timeout) as resp:
                    raw = resp.read(MAX_BODY_BYTES + 1)
                    body_text = '' if len(raw) > MAX_BODY_BYTES else raw.decode('utf-8', errors='replace')
                    entry = {
                        'status': resp.status,
                        'contentType': resp.headers.get('Content-Type', ''),
                        'body': body_text,
                    }
            except urllib.error.HTTPError as err:
                raw = err.read(MAX_BODY_BYTES) if err.fp else b''
                entry = {
                    'status': err.code,
                    'contentType': err.headers.get('Content-Type', '') if err.headers else '',
                    'body': raw.decode('utf-8', errors='replace'),
                }
            except (urllib.error.URLError, OSError) as exc:
                entry = {'status': None, 'contentType': '', 'body': '', 'error': str(exc)}
            if rendered_payload is not None:
                entry['sentPayload'] = rendered_payload
            wf_obs[step['id']] = entry

            # Extract variables for subsequent steps in the same workflow (isolated per workflow)
            if step['extract'] and isinstance(entry.get('body'), str) and entry['body'].strip():
                try:
                    parsed_body = _strict_json(entry['body'])
                except (ValueError, WorkflowError):
                    parsed_body = None
                if isinstance(parsed_body, dict):
                    for var_name, field_name in step['extract'].items():
                        if field_name in parsed_body and parsed_body[field_name] is not None:
                            wf_vars[var_name] = str(parsed_body[field_name])
        observations[wid] = wf_obs
        extracted_summary[wid] = _redact_extracted(wf_vars)

    report = verify_workflow_observations(
        registry, observations, browser_evidence=browser_evidence, available_env_keys=available_env_keys
    )
    report['extractedVarsRedacted'] = extracted_summary
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--registry', required=True, type=Path, help='workflow registry JSON (teseo-workflow-registry-v1)')
    ap.add_argument('--observations', type=Path, help='captured workflow step observations JSON')
    ap.add_argument('--browser-evidence', type=Path, help='captured agentic browser-use E2E & console evidence JSON')
    ap.add_argument('--browser-evidence-sha256', help='expected 64-hex SHA-256 of --browser-evidence for anti-spoofing corroboration')
    ap.add_argument('--base-url', help='opt-in live loopback HTTP replay URL')
    ap.add_argument('--check-resources', action='store_true', help='passively check requiredResources[] and ask permission if missing')
    ap.add_argument('--env-keys', help='comma-separated available env var names for passive validation (values never passed)')
    ap.add_argument('--timeout', type=int, default=10)
    ap.add_argument('--allow-remote', action='store_true', help='allow non-loopback host for --base-url')
    ap.add_argument('--allow-external', action='store_true', help='allow live calls on external services during --base-url')
    a = ap.parse_args(argv)
    if a.observations and a.base_url:
        ap.error('specify either --observations or --base-url, not both')

    try:
        registry = _strict_json(a.registry.read_text(encoding='utf-8-sig'))
        env_keys = None
        if a.env_keys is not None:
            env_keys = {k.strip() for k in a.env_keys.split(',') if k.strip()}

        # 1. Missing-resource permission gate first if requested
        if a.check_resources and 'requiredResources' in registry:
            res_report = check_required_resources(registry['requiredResources'])
            if res_report['status'] == 'BLOCKED':
                print(json.dumps(res_report, ensure_ascii=False, indent=2))
                return 2

        browser_ev = None
        if a.browser_evidence:
            raw_browser = a.browser_evidence.read_bytes()
            if a.browser_evidence_sha256 is not None:
                expected_hex = a.browser_evidence_sha256.strip().lower()
                if not HEX64_RE.fullmatch(expected_hex):
                    raise WorkflowError('INVALID_BROWSER_EVIDENCE_SHA256')
                actual_hex = hashlib.sha256(raw_browser).hexdigest()
                if actual_hex != expected_hex:
                    raise WorkflowError(f'BROWSER_EVIDENCE_SHA256_MISMATCH:expected={expected_hex},actual={actual_hex}')
            browser_ev = _strict_json(raw_browser.decode('utf-8-sig'))
        elif a.browser_evidence_sha256 is not None:
            raise WorkflowError('BROWSER_EVIDENCE_SHA256_WITHOUT_FILE')

        if a.base_url:
            report = replay_live_workflows(
                registry, a.base_url, timeout=a.timeout,
                allow_remote=a.allow_remote, allow_external=a.allow_external,
                browser_evidence=browser_ev, available_env_keys=env_keys,
            )
        elif a.observations:
            obs = _strict_json(a.observations.read_text(encoding='utf-8-sig'))
            report = verify_workflow_observations(
                registry, obs, browser_evidence=browser_ev, available_env_keys=env_keys,
            )
        else:
            report = validate_registry(registry, available_env_keys=env_keys)
            workflows = report.pop('_workflows_by_id', {})
            report.pop('_services_by_id', None)
            if browser_ev is not None:
                br = validate_browser_evidence(workflows, browser_ev)
                report['browserE2E'] = br
                if br['status'] == 'BLOCKED':
                    report['problems'] = sorted(set(report['problems']) | set(br['problems']))
                    report['status'] = 'BLOCKED'
    except (WorkflowError, ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report['status'] == 'VERIFIED':
        return 0
    if report['status'] == 'BLOCKED':
        return 2
    return 1


if __name__ == '__main__':
    sys.exit(main())
