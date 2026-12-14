#!/usr/bin/env python3
"""Teseo v2.5: static source-code contract extractor and reconciler.

Extracts real backend routes/controllers (Python AST for Flask/FastAPI/BaseHTTPRequestHandler
and regex for JS/TS Express/Fastify) and frontend forms/fields/fetch calls (HTML/JSX/TS)
without executing any project code.

Reconciles extracted code artifacts against a declared service contract
(teseo-service-contract-v1) or workflow registry (teseo-workflow-registry-v1)
to detect code <-> contract drift.

Honest limitation: static extraction sees literal route paths, HTML forms and
literal fetch/axios URLs; dynamically computed routes require runtime/loopback
verification.
"""
from __future__ import annotations
import argparse
import ast
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys

SKIP_DIRS = {
    '.git', '.hg', '.svn', 'node_modules', 'vendor', 'dist', 'build', 'target',
    '.venv', 'venv', '__pycache__', '.next', '.cache', '.pytest_cache',
    'tests', 'test', '__tests__',
}
MAX_FILE_BYTES = 500_000
MAX_FILES = 1000

JS_ROUTE_RE = re.compile(
    r'\b(?:app|router|server|fastify)\.(get|post|put|patch|delete|head|options)\s*\(\s*[\'"](/[^\'"]*)[\'"]\s*(?:,\s*([A-Za-z_$][A-Za-z0-9_$.]*))?',
    re.I,
)
FETCH_RE = re.compile(
    r'\bfetch\s*\(\s*([\'"`])(/[^\'"`]+)\1(?:\s*,\s*\{(?:[^{}]|\{[^{}]*\})*?method\s*:\s*([\'"`])(GET|POST|PUT|PATCH|DELETE)\3)?',
    re.I | re.S,
)
AXIOS_RE = re.compile(
    r'\baxios\.(get|post|put|patch|delete)\s*\(\s*([\'"`])(/[^\'"`]+)\2',
    re.I,
)
HTML_INPUT_TYPE_MAP = {
    'number': 'number',
    'range': 'number',
    'checkbox': 'boolean',
}
PY_HTTP_DECORATORS = {'get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'route'}


class ExtractError(ValueError):
    pass


def _strict_json(text: str):
    def reject_dup(pairs):
        seen = set()
        for k, _ in pairs:
            if k in seen:
                raise ExtractError(f'DUPLICATE_KEY:{k}')
            seen.add(k)
        return dict(pairs)

    def reject_const(name):
        raise ExtractError(f'NON_FINITE_CONSTANT:{name}')

    return json.loads(text, object_pairs_hook=reject_dup, parse_constant=reject_const)


class _FormParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms: list[dict] = []
        self._cur: dict | None = None

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        amap = {k.lower(): (v or '') for k, v in attrs}
        if t == 'form':
            self._cur = {
                'action': amap.get('action', ''),
                'method': (amap.get('method') or 'GET').upper(),
                'fields': {},
            }
        elif self._cur is not None and t in ('input', 'select', 'textarea'):
            name = amap.get('name', '').strip()
            if name:
                itype = amap.get('type', 'text').lower() if t == 'input' else 'text'
                self._cur['fields'][name] = HTML_INPUT_TYPE_MAP.get(itype, 'string')

    def handle_endtag(self, tag):
        if tag.lower() == 'form' and self._cur is not None:
            self.forms.append(self._cur)
            self._cur = None


def _extract_python(rel: str, text: str, routes: list[dict], parse_errors: list[str]):
    if '\x00' in text:
        parse_errors.append(f'BINARY_OR_NUL_BYTES:{rel}')
        return
    try:
        tree = ast.parse(text, filename=rel)
    except (SyntaxError, ValueError) as exc:
        parse_errors.append(f'PYTHON_PARSE_ERROR:{rel}:{type(exc).__name__}')
        return
    # Detect router/blueprint prefixes: router = APIRouter(prefix='/api') or Blueprint(..., url_prefix='/api')
    router_prefixes: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            for kw in node.value.keywords:
                if kw.arg in ('prefix', 'url_prefix') and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    pref = kw.value.value.rstrip('/')
                    if pref.startswith('/'):
                        for tgt in node.targets:
                            if isinstance(tgt, ast.Name):
                                router_prefixes[tgt.id] = pref
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # 1. Flask / FastAPI style decorators
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call):
                    continue
                func = dec.func
                attr = func.attr.lower() if isinstance(func, ast.Attribute) else None
                if attr not in PY_HTTP_DECORATORS:
                    continue
                if not dec.args or not isinstance(dec.args[0], ast.Constant) or not isinstance(dec.args[0].value, str):
                    continue
                path = dec.args[0].value
                if not path.startswith('/'):
                    continue
                if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                    pref = router_prefixes.get(func.value.id, '')
                    if pref and not path.startswith(pref + '/') and path != pref:
                        path = pref + path
                methods = [attr.upper()] if attr != 'route' else ['GET']
                if attr == 'route':
                    for kw in dec.keywords:
                        if kw.arg == 'methods' and isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)):
                            parsed = [
                                elt.value.upper() for elt in kw.value.elts
                                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                            ]
                            if parsed:
                                methods = parsed
                for m in methods:
                    routes.append({
                        'method': m, 'path': path, 'controller': node.name,
                        'file': rel, 'line': node.lineno, 'lang': 'python',
                    })
            # 2. stdlib BaseHTTPRequestHandler do_GET / do_POST / etc.
            if node.name.startswith('do_'):
                method = node.name[3:].upper()
                if method in {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'}:
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Compare):
                            for comp in sub.comparators:
                                if isinstance(comp, ast.Constant) and isinstance(comp.value, str) and comp.value.startswith('/'):
                                    routes.append({
                                        'method': method, 'path': comp.value, 'controller': node.name,
                                        'file': rel, 'line': sub.lineno, 'lang': 'python',
                                    })
                        elif isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == 'startswith':
                            if sub.args and isinstance(sub.args[0], ast.Constant) and isinstance(sub.args[0].value, str) and sub.args[0].value.startswith('/'):
                                routes.append({
                                    'method': method, 'path': sub.args[0].value, 'controller': node.name,
                                    'file': rel, 'line': sub.lineno, 'lang': 'python',
                                })


def _extract_js_ts(rel: str, text: str, routes: list[dict], client_calls: list[dict]):
    for m in JS_ROUTE_RE.finditer(text):
        line = text.count('\n', 0, m.start()) + 1
        routes.append({
            'method': m.group(1).upper(), 'path': m.group(2),
            'controller': m.group(3) or '<anonymous>',
            'file': rel, 'line': line, 'lang': 'js_ts',
        })
    for m in FETCH_RE.finditer(text):
        line = text.count('\n', 0, m.start()) + 1
        client_calls.append({
            'method': (m.group(4) or 'GET').upper(), 'path': m.group(2),
            'file': rel, 'line': line, 'via': 'fetch',
        })
    for m in AXIOS_RE.finditer(text):
        line = text.count('\n', 0, m.start()) + 1
        client_calls.append({
            'method': m.group(1).upper(), 'path': m.group(3),
            'file': rel, 'line': line, 'via': 'axios',
        })


def _extract_html(rel: str, text: str, forms: list[dict], client_calls: list[dict]):
    parser = _FormParser()
    try:
        parser.feed(text)
    except Exception:
        return
    for form in parser.forms:
        form['file'] = rel
        forms.append(form)
    # Also scan inline <script> fetch/axios calls
    for m in FETCH_RE.finditer(text):
        line = text.count('\n', 0, m.start()) + 1
        client_calls.append({
            'method': (m.group(4) or 'GET').upper(), 'path': m.group(2),
            'file': rel, 'line': line, 'via': 'fetch',
        })


def extract_project(root: Path) -> dict:
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ExtractError('ROOT_NOT_DIRECTORY')
    routes: list[dict] = []
    forms: list[dict] = []
    client_calls: list[dict] = []
    parse_errors: list[str] = []
    files_scanned = 0
    truncated = False

    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (Path(base) / d).is_symlink())
        for name in sorted(files):
            p = Path(base) / name
            if p.is_symlink() or not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext not in {'.py', '.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.html', '.htm'}:
                continue
            if files_scanned >= MAX_FILES:
                truncated = True
                break
            try:
                if p.stat().st_size > MAX_FILE_BYTES:
                    continue
                text = p.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            files_scanned += 1
            rel = p.relative_to(root).as_posix()
            if ext == '.py':
                _extract_python(rel, text, routes, parse_errors)
            elif ext in {'.html', '.htm'}:
                _extract_html(rel, text, forms, client_calls)
            else:
                _extract_js_ts(rel, text, routes, client_calls)
                if '<form' in text.lower():
                    _extract_html(rel, text, forms, [])
        if truncated:
            break

    status = (
        'UNVERIFIED' if files_scanned == 0 or (parse_errors and len(parse_errors) >= files_scanned)
        else 'PARTIAL' if parse_errors or truncated
        else 'VERIFIED'
    )
    return {
        'status': status,
        'root': str(root),
        'filesScanned': files_scanned,
        'truncated': truncated,
        'parseErrors': sorted(parse_errors),
        'routes': routes,
        'forms': forms,
        'clientCalls': client_calls,
        'limitations': [
            'Static extraction only: sees literal route paths, HTML forms and literal fetch/axios calls.',
            'Dynamically built routes or runtime-only schemas require loopback/runtime verification.',
        ],
    }


def _normalize_route_path(path: str) -> str:
    # Normalize /api/charges/{{charge_id}}, /api/charges/{id}, /api/charges/${id}, or /api/charges/:id
    p = re.sub(r'\$\{[^}]+\}|\{\{[^}]+\}\}|\{[^}]+\}|:[A-Za-z_][A-Za-z0-9_]*', '*', path)
    return p


def _route_matches(declared_method: str, declared_path: str, extracted_routes: list[dict]) -> bool:
    norm_decl = _normalize_route_path(declared_path)
    for r in extracted_routes:
        if r['method'] != declared_method:
            continue
        rp = _normalize_route_path(r['path'])
        if rp == norm_decl:
            return True
        if rp.endswith('/') and norm_decl.startswith(rp):
            return True
    return False


def reconcile_with_contract(extracted: dict, contract: dict, *, strict_undeclared: bool = False) -> dict:
    """Reconcile extracted source routes/forms against service contract or workflow registry."""
    if extracted.get('parseErrors'):
        return {
            'status': 'UNVERIFIED',
            'problems': [],
            'warnings': ['EXTRACTION_PARSE_ERRORS:' + str(len(extracted['parseErrors']))],
            'extracted': extracted,
        }
    if extracted['filesScanned'] == 0:
        return {'status': 'UNVERIFIED', 'problems': [], 'warnings': ['ZERO_SOURCE_FILES_SCANNED'], 'extracted': extracted}
    if not isinstance(contract, dict):
        raise ExtractError('CONTRACT_NOT_OBJECT')

    version = contract.get('version')
    declared_routes: list[tuple[str, str, str, dict | None]] = []  # (id, method, path, formSchema)
    if version == 'teseo-service-contract-v1':
        for prod in contract.get('producers', []):
            if isinstance(prod, dict) and isinstance(prod.get('method'), str) and isinstance(prod.get('path'), str):
                declared_routes.append((str(prod.get('id', '?')), prod['method'], prod['path'], prod.get('requestSchema')))
    elif version == 'teseo-workflow-registry-v1':
        for wf in contract.get('workflows', []):
            if not isinstance(wf, dict):
                continue
            wid = str(wf.get('id', '?'))
            for step in wf.get('steps', []):
                if isinstance(step, dict) and isinstance(step.get('method'), str) and isinstance(step.get('path'), str):
                    declared_routes.append((f'{wid}.{step.get("id", "?")}', step['method'], step['path'], step.get('formSchema')))
    else:
        raise ExtractError(f'UNSUPPORTED_CONTRACT_VERSION:{version}')

    problems: list[str] = []
    warnings: list[str] = []
    ext_routes = extracted['routes']
    ext_forms = extracted['forms']

    # Pre-index extracted routes and forms for O(D + E + F) reconciliation.
    ext_exact: set[tuple[str, str]] = set()
    ext_prefixes: dict[str, list[str]] = {}
    for r in ext_routes:
        rp = _normalize_route_path(r['path'])
        ext_exact.add((r['method'], rp))
        # Never treat bare "/" as a catch-all prefix that would mask all missing routes.
        if len(rp) > 1 and rp.endswith('/'):
            ext_prefixes.setdefault(r['method'], []).append(rp)

    forms_by_key: dict[tuple[str, str], list[dict]] = {}
    for f in ext_forms:
        if isinstance(f.get('action'), str) and f['action']:
            clean_action = f['action'].split('?', 1)[0]
            forms_by_key.setdefault((f['method'], _normalize_route_path(clean_action)), []).append(f)

    # 1. Every declared route must exist in source code
    decl_exact: set[tuple[str, str]] = set()
    decl_by_method: dict[str, list[str]] = {}
    for item_id, method, path, form_schema in declared_routes:
        norm_decl = _normalize_route_path(path)
        decl_exact.add((method, norm_decl))
        decl_by_method.setdefault(method, []).append(norm_decl)
        matched_code = (method, norm_decl) in ext_exact or any(
            norm_decl.startswith(pref) for pref in ext_prefixes.get(method, ())
        )
        if not matched_code:
            problems.append(f'{item_id}:CONTRACT_ROUTE_MISSING_IN_CODE:{method}:{path}')
        # 2. If a matching HTML form exists for this route, verify form fields against declared formSchema
        if isinstance(form_schema, dict) and form_schema:
            for form in forms_by_key.get((method, norm_decl), ()):
                for field, expected_type in form_schema.items():
                    if field not in form['fields']:
                        problems.append(f'{item_id}:FORM_FIELD_MISSING_IN_CODE:{field}:{form["file"]}')
                    else:
                        actual_t = form['fields'][field]
                        if expected_type != actual_t and not (expected_type == 'integer' and actual_t == 'number'):
                            problems.append(
                                f'{item_id}:FORM_FIELD_TYPE_DRIFT_CODE_VS_CONTRACT:{field}:contract={expected_type},code={actual_t}'
                            )

    # 3. Code routes not declared in contract
    for r in ext_routes:
        rp = _normalize_route_path(r['path'])
        matched = (r['method'], rp) in decl_exact or (
            len(rp) > 1 and rp.endswith('/') and any(dp.startswith(rp) for dp in decl_by_method.get(r['method'], ()))
        )
        if not matched:
            msg = f'CODE_ROUTE_UNDECLARED_IN_CONTRACT:{r["method"]}:{r["path"]}:{r["file"]}:{r["line"]}'
            if strict_undeclared:
                problems.append(msg)
            else:
                warnings.append(msg)

    # 4. Extracted clientCalls (fetch/axios) must match declared contract routes
    ext_calls = extracted.get('clientCalls', [])
    for c in ext_calls:
        if not isinstance(c, dict) or not isinstance(c.get('method'), str) or not isinstance(c.get('path'), str):
            continue
        cp = _normalize_route_path(c['path'])
        matched_call = (c['method'], cp) in decl_exact or any(
            cp.startswith(dp) for dp in decl_by_method.get(c['method'], ()) if len(dp) > 1 and dp.endswith('/')
        )
        if not matched_call:
            msg = f'CLIENT_CALL_UNDECLARED_IN_CONTRACT:{c["method"]}:{c["path"]}:{c.get("file", "?")}:{c.get("line", 0)}'
            if strict_undeclared:
                problems.append(msg)
            else:
                warnings.append(msg)

    problems = sorted(set(problems))
    warnings = sorted(set(warnings))
    status = 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED'
    return {
        'status': status,
        'scope': 'SOURCE_TO_CONTRACT_RECONCILIATION',
        'declaredRoutes': len(declared_routes),
        'extractedRoutes': len(ext_routes),
        'extractedForms': len(ext_forms),
        'extractedClientCalls': len(ext_calls),
        'problems': problems,
        'warnings': warnings,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', '--repo', dest='root', required=True, type=Path, help='project source directory to scan statically')
    ap.add_argument('--reconcile', type=Path, help='service contract or workflow registry JSON to reconcile against code')
    ap.add_argument('--strict-undeclared', action='store_true', help='treat undeclared code routes as BLOCKED instead of PARTIAL')
    a = ap.parse_args(argv)
    try:
        extracted = extract_project(a.root)
        if a.reconcile:
            contract = _strict_json(a.reconcile.read_text(encoding='utf-8'))
            report = reconcile_with_contract(extracted, contract, strict_undeclared=a.strict_undeclared)
        else:
            report = extracted
    except (ExtractError, OSError, ValueError) as exc:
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
