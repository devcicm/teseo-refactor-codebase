#!/usr/bin/env python3
"""Teseo v2.5: producer-consumer API, endpoint, controller & web HTML contract verifier.

Verifies two layers with zero external dependencies:
  1. Static contract alignment (producer <-> consumer):
     - Every consumer endpoint (method + path) must be exposed by a producer with a
       declared controller reference, compatible status code, compatible Content-Type,
       every required JSON field with strict matching type, and every required HTML marker.
     - Every asset referenced by an HTML producer (e.g. /static/app.js) must be served
       by a declared producer so the frontend cannot hit 404/500 on load.
  2. Observed or live HTTP verification (--observations JSON or opt-in --base-url):
     - Never accepts a bare HTTP 200 ("200 porque si"): checks status, Content-Type,
       absence of 4xx/5xx errors, strict JSON field types (bool != integer, float != integer),
       HTML content markers matching the original/expected HTML, and referenced assets.
     - Zero checked endpoints returns UNVERIFIED (degraded oracle).

Passive by default: makes NO network calls unless --base-url is explicitly provided.
By default --base-url only allows loopback hosts (127.0.0.1, localhost, ::1) unless
--allow-remote is passed explicitly by the coordinator.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request

CONTRACT_VERSION = 'teseo-service-contract-v1'
HTTP_METHODS = {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'}
JSON_TYPES = {'string', 'integer', 'number', 'boolean', 'array', 'object', 'null'}
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}
MAX_BODY_BYTES = 2_000_000


class ContractError(ValueError):
    pass


def _strict_json(text: str):
    def reject_dup(pairs):
        seen = set()
        for k, _ in pairs:
            if k in seen:
                raise ContractError(f'DUPLICATE_KEY:{k}')
            seen.add(k)
        return dict(pairs)

    def reject_const(name):
        raise ContractError(f'NON_FINITE_CONSTANT:{name}')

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
    # Strict JSON typing: boolean is NEVER integer/number; float is NEVER integer.
    if expected == actual:
        return True
    if expected == 'number' and actual == 'integer':
        return True
    return False


def _validate_schema_map(schema, label: str, problems: list[str]) -> dict[str, str]:
    if schema is None:
        return {}
    if not isinstance(schema, dict):
        problems.append(f'{label}:BAD_SCHEMA')
        return {}
    out = {}
    for field, ftype in schema.items():
        if not isinstance(field, str) or not field.strip() or not isinstance(ftype, str) or ftype not in JSON_TYPES:
            problems.append(f'{label}:BAD_FIELD_TYPE:{field}')
        else:
            out[field] = ftype
    return out


def validate_contract_alignment(contract: dict) -> dict:
    """Static producer <-> consumer reconciliation: verifies parts connect before runtime."""
    if not isinstance(contract, dict):
        raise ContractError('CONTRACT_NOT_OBJECT')
    problems: list[str] = []
    warnings: list[str] = []
    if contract.get('version') != CONTRACT_VERSION:
        problems.append('BAD_CONTRACT_VERSION')
    producers_raw = contract.get('producers')
    consumers_raw = contract.get('consumers')
    if not isinstance(producers_raw, list) or not producers_raw:
        problems.append('MISSING_PRODUCERS')
        return {'status': 'BLOCKED', 'problems': problems, 'warnings': warnings,
                'producers': 0, 'consumers': 0}
    if not isinstance(consumers_raw, list):
        problems.append('BAD_CONSUMERS')
        consumers_raw = []

    by_id: dict[str, dict] = {}
    by_route: dict[tuple[str, str], dict] = {}
    for idx, prod in enumerate(producers_raw):
        tag = f'producer[{idx}]'
        if not isinstance(prod, dict):
            problems.append(f'{tag}:NOT_OBJECT')
            continue
        pid = prod.get('id')
        method = prod.get('method')
        path = prod.get('path')
        controller = prod.get('controller')
        status = prod.get('status')
        ctype = prod.get('contentType')
        if not isinstance(pid, str) or not pid.strip() or pid in by_id:
            problems.append(f'{tag}:BAD_OR_DUPLICATE_ID')
            continue
        if not isinstance(method, str) or method not in HTTP_METHODS:
            problems.append(f'{pid}:BAD_METHOD')
        if not isinstance(path, str) or not path.startswith('/'):
            problems.append(f'{pid}:BAD_PATH')
        if not isinstance(controller, str) or not controller.strip():
            problems.append(f'{pid}:MISSING_CONTROLLER')
        if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599:
            problems.append(f'{pid}:BAD_STATUS')
        if not isinstance(ctype, str) or not ctype.strip():
            problems.append(f'{pid}:MISSING_CONTENT_TYPE')
        req_schema = _validate_schema_map(prod.get('requestSchema'), f'{pid}:request', problems)
        schema = _validate_schema_map(prod.get('responseSchema'), pid, problems)
        sample_req = prod.get('sampleRequest')
        if sample_req is not None and not isinstance(sample_req, dict):
            problems.append(f'{pid}:BAD_SAMPLE_REQUEST')
            sample_req = None
        persistence = prod.get('persistence')
        if persistence is not None:
            if (not isinstance(persistence, dict)
                    or not isinstance(persistence.get('store'), str) or not persistence['store'].strip()
                    or not isinstance(persistence.get('operation'), str) or not persistence['operation'].strip()):
                problems.append(f'{pid}:BAD_PERSISTENCE_CONTRACT')
                persistence = None
        html_markers = prod.get('htmlMarkers', [])
        if not isinstance(html_markers, list) or any(not isinstance(m, str) or not m.strip() for m in html_markers):
            problems.append(f'{pid}:BAD_HTML_MARKERS')
            html_markers = []
        if isinstance(ctype, str) and 'text/html' in ctype.lower() and not html_markers:
            # Never allow "200 porque si" for HTML routes: HTML producers must declare content markers.
            problems.append(f'{pid}:HTML_ROUTE_WITHOUT_MARKERS')
        assets = prod.get('referencedAssets', [])
        if not isinstance(assets, list) or any(not isinstance(a, str) or not a.startswith('/') for a in assets):
            problems.append(f'{pid}:BAD_REFERENCED_ASSETS')
            assets = []
        norm = {
            'id': pid, 'method': method, 'path': path, 'controller': controller,
            'status': status, 'contentType': ctype, 'requestSchema': req_schema,
            'sampleRequest': sample_req, 'persistence': persistence,
            'responseSchema': schema,
            'htmlMarkers': html_markers, 'referencedAssets': assets,
        }
        by_id[pid] = norm
        if isinstance(method, str) and isinstance(path, str):
            key = (method, path)
            if key in by_route:
                problems.append(f'{pid}:DUPLICATE_ROUTE:{method}:{path}')
            else:
                by_route[key] = norm

        # Verify every asset referenced by an HTML producer is actually exposed as a GET producer.
    consumed_routes: set[tuple[str, str]] = set()
    for pid, prod in by_id.items():
        for asset in prod['referencedAssets']:
            asset_key = ('GET', asset)
            if asset_key not in by_route:
                problems.append(f'{pid}:MISSING_REFERENCED_ASSET:{asset}')
            else:
                consumed_routes.add(asset_key)
        pers = prod.get('persistence')
        if isinstance(pers, dict) and pers.get('verifyEndpoint'):
            ve = pers['verifyEndpoint']
            if not isinstance(ve, str) or ve not in by_id:
                problems.append(f'{pid}:MISSING_PERSISTENCE_VERIFY_ENDPOINT:{ve}')

    seen_consumers: set[str] = set()
    for idx, cons in enumerate(consumers_raw):
        tag = f'consumer[{idx}]'
        if not isinstance(cons, dict):
            problems.append(f'{tag}:NOT_OBJECT')
            continue
        cid = cons.get('id')
        consumer_name = cons.get('consumer')
        method = cons.get('method')
        path = cons.get('path')
        if not isinstance(cid, str) or not cid.strip() or cid in seen_consumers:
            problems.append(f'{tag}:BAD_OR_DUPLICATE_ID')
            continue
        seen_consumers.add(cid)
        if not isinstance(consumer_name, str) or not consumer_name.strip():
            problems.append(f'{cid}:MISSING_CONSUMER_NAME')
        if not isinstance(method, str) or method not in HTTP_METHODS or not isinstance(path, str) or not path.startswith('/'):
            problems.append(f'{cid}:BAD_ROUTE')
            continue
        key = (method, path)
        if key not in by_route:
            problems.append(f'{cid}:CONSUMER_ENDPOINT_MISSING:{method}:{path}')
            continue
        consumed_routes.add(key)
        prod = by_route[key]
        exp_status = cons.get('expectedStatus', prod['status'])
        if exp_status != prod['status']:
            problems.append(f'{cid}:STATUS_MISMATCH:consumer={exp_status},producer={prod["status"]}')
        exp_ct = cons.get('expectedContentType')
        if exp_ct is not None:
            if not isinstance(exp_ct, str) or not exp_ct.strip() or exp_ct.lower() not in str(prod['contentType']).lower():
                problems.append(f'{cid}:CONTENT_TYPE_MISMATCH:{exp_ct}')
        sent_fields = _validate_schema_map(cons.get('sentFields'), f'{cid}:sent', problems)
        if prod['requestSchema']:
            for field, need_type in prod['requestSchema'].items():
                if field not in sent_fields:
                    problems.append(f'{cid}:CONSUMER_REQUEST_FIELD_MISSING:{field}')
                elif not _type_compatible(need_type, sent_fields[field]):
                    problems.append(
                        f'{cid}:CONSUMER_REQUEST_FIELD_TYPE_MISMATCH:{field}:need={need_type},sent={sent_fields[field]}'
                    )
        req_fields = _validate_schema_map(cons.get('requiredFields'), cid, problems)
        for field, want_type in req_fields.items():
            if field not in prod['responseSchema']:
                problems.append(f'{cid}:CONSUMER_FIELD_MISSING:{field}')
            elif not _type_compatible(want_type, prod['responseSchema'][field]):
                problems.append(
                    f'{cid}:CONSUMER_FIELD_TYPE_MISMATCH:{field}:want={want_type},got={prod["responseSchema"][field]}'
                )
        req_markers = cons.get('requiredHtmlMarkers', [])
        if not isinstance(req_markers, list) or any(not isinstance(m, str) or not m.strip() for m in req_markers):
            problems.append(f'{cid}:BAD_REQUIRED_HTML_MARKERS')
        else:
            for marker in req_markers:
                if marker not in prod['htmlMarkers']:
                    problems.append(f'{cid}:CONSUMER_HTML_MARKER_MISSING:{marker}')

    for route, prod in by_route.items():
        if route not in consumed_routes:
            warnings.append(f'UNCONSUMED_PRODUCER:{prod["id"]}')

    problems.sort()
    warnings.sort()
    status = 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED'
    return {
        'status': status,
        'producers': len(by_id),
        'consumers': len(seen_consumers),
        'problems': problems,
        'warnings': warnings,
        '_producers_by_id': by_id,
    }


def _check_single_response(prod: dict, obs: dict, problems: list[str]) -> dict:
    pid = prod['id']
    local_problems: list[str] = []
    if not isinstance(obs, dict):
        problems.append(f'{pid}:BAD_OBSERVATION')
        return {'id': pid, 'result': 'FAIL', 'problems': ['BAD_OBSERVATION']}
    status = obs.get('status')
    ctype = str(obs.get('contentType', ''))
    body = obs.get('body')
    if status != prod['status']:
        local_problems.append(f'HTTP_STATUS_MISMATCH:expected={prod["status"]},actual={status}')
    if isinstance(status, int) and status >= 400 and prod['status'] < 400:
        local_problems.append(f'HTTP_ERROR_STATUS:{status}')
    if prod['contentType'].lower() not in ctype.lower():
        local_problems.append(f'CONTENT_TYPE_MISMATCH:expected={prod["contentType"]},actual={ctype}')

    # JSON response schema verification (strict types: bool != int, float != int).
    if prod['responseSchema']:
        parsed = body
        if isinstance(body, str):
            try:
                parsed = _strict_json(body)
            except (ValueError, ContractError):
                local_problems.append('INVALID_JSON_BODY')
                parsed = None
        if not isinstance(parsed, dict):
            if 'INVALID_JSON_BODY' not in local_problems:
                local_problems.append('JSON_BODY_NOT_OBJECT')
        else:
            for field, want_type in prod['responseSchema'].items():
                if field not in parsed:
                    local_problems.append(f'MISSING_RESPONSE_FIELD:{field}')
                else:
                    actual_type = _json_type_of(parsed[field])
                    if not _type_compatible(want_type, actual_type):
                        local_problems.append(f'FIELD_TYPE_MISMATCH:{field}:want={want_type},got={actual_type}')

    # HTML content & asset reference verification (never accept bare 200 OK with blank/wrong HTML).
    if prod['htmlMarkers'] or prod['referencedAssets']:
        html = body if isinstance(body, str) else ''
        if not html.strip():
            local_problems.append('EMPTY_HTML_BODY')
        for marker in prod['htmlMarkers']:
            if marker not in html:
                local_problems.append(f'HTML_MARKER_MISSING:{marker}')
        for asset in prod['referencedAssets']:
            if asset not in html:
                local_problems.append(f'ASSET_REF_MISSING_IN_HTML:{asset}')

    # Non-empty body check for served static assets/resources.
    if not prod['responseSchema'] and not prod['htmlMarkers'] and prod['status'] == 200:
        if not isinstance(body, str) or not body.strip():
            local_problems.append('EMPTY_RESOURCE_BODY')

    for p in local_problems:
        problems.append(f'{pid}:{p}')
    return {
        'id': pid,
        'method': prod['method'],
        'path': prod['path'],
        'controller': prod['controller'],
        'status': status,
        'result': 'FAIL' if local_problems else 'PASS',
        'problems': local_problems,
    }


def verify_observations(contract: dict, observations: dict) -> dict:
    """Verify captured producer responses against the statically aligned contract."""
    alignment = validate_contract_alignment(contract)
    producers = alignment.pop('_producers_by_id', {})
    if alignment['status'] == 'BLOCKED':
        return {'status': 'BLOCKED', 'alignment': alignment, 'checked': 0, 'results': [],
                'problems': alignment['problems'], 'warnings': alignment['warnings']}
    if not isinstance(observations, dict):
        raise ContractError('OBSERVATIONS_NOT_OBJECT')
    problems: list[str] = []
    warnings: list[str] = list(alignment['warnings'])
    results = []
    missing_obs = []
    for pid, prod in sorted(producers.items()):
        if pid not in observations:
            missing_obs.append(pid)
            results.append({'id': pid, 'result': 'UNVERIFIED', 'problems': ['MISSING_OBSERVATION']})
            continue
        results.append(_check_single_response(prod, observations[pid], problems))
    checked = sum(1 for r in results if r['result'] in ('PASS', 'FAIL'))
    if checked == 0:
        status = 'UNVERIFIED'
        warnings.append('ZERO_ENDPOINTS_CHECKED')
    elif problems:
        status = 'BLOCKED'
    elif missing_obs:
        status = 'PARTIAL'
        warnings.append('MISSING_OBSERVATIONS:' + ','.join(sorted(missing_obs)))
    elif warnings:
        status = 'PARTIAL'
    else:
        status = 'VERIFIED'
    return {
        'status': status,
        'scope': 'DECLARED_PRODUCER_CONSUMER_CONTRACTS',
        'alignment': alignment,
        'checked': checked,
        'total': len(producers),
        'results': results,
        'problems': sorted(problems),
        'warnings': sorted(warnings),
    }


def fetch_live_observations(contract: dict, base_url: str, timeout: int = 10,
                            allow_remote: bool = False) -> dict:
    """Opt-in live HTTP probe against base_url (loopback-only unless allow_remote=True)."""
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ContractError('INVALID_BASE_URL')
    if not allow_remote and parsed.hostname not in LOOPBACK_HOSTS:
        raise ContractError(f'NON_LOOPBACK_HOST_REFUSED:{parsed.hostname}')
    alignment = validate_contract_alignment(contract)
    producers = alignment.pop('_producers_by_id', {})
    if alignment['status'] == 'BLOCKED':
        return {'status': 'BLOCKED', 'alignment': alignment, 'checked': 0, 'results': [],
                'problems': alignment['problems'], 'warnings': alignment['warnings']}
    base = base_url.rstrip('/')
    observations: dict[str, dict] = {}
    # Preserve declared producer order so stateful flows (e.g. POST insert -> GET verify) run in sequence.
    for pid, prod in producers.items():
        url = base + prod['path']
        data_bytes = None
        headers = {}
        if prod.get('sampleRequest') is not None:
            data_bytes = json.dumps(prod['sampleRequest']).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=prod['method'])
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(MAX_BODY_BYTES + 1)
                if len(raw) > MAX_BODY_BYTES:
                    observations[pid] = {'status': resp.status, 'contentType': resp.headers.get('Content-Type', ''),
                                         'body': ''}
                else:
                    observations[pid] = {
                        'status': resp.status,
                        'contentType': resp.headers.get('Content-Type', ''),
                        'body': raw.decode('utf-8', errors='replace'),
                    }
        except urllib.error.HTTPError as err:
            raw = err.read(MAX_BODY_BYTES) if err.fp else b''
            observations[pid] = {
                'status': err.code,
                'contentType': err.headers.get('Content-Type', '') if err.headers else '',
                'body': raw.decode('utf-8', errors='replace'),
            }
        except (urllib.error.URLError, OSError) as exc:
            observations[pid] = {'status': None, 'contentType': '', 'body': '', 'error': str(exc)}
    return verify_observations(contract, observations)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--contract', required=True, type=Path, help='service contract JSON (teseo-service-contract-v1)')
    ap.add_argument('--observations', type=Path, help='captured HTTP responses JSON keyed by producer id')
    ap.add_argument('--base-url', help='opt-in live HTTP probe URL (loopback only unless --allow-remote)')
    ap.add_argument('--timeout', type=int, default=10)
    ap.add_argument('--allow-remote', action='store_true', help='allow non-loopback host for --base-url')
    a = ap.parse_args(argv)
    if a.observations and a.base_url:
        ap.error('specify either --observations or --base-url, not both')
    try:
        contract = _strict_json(a.contract.read_text(encoding='utf-8-sig'))
        if a.base_url:
            report = fetch_live_observations(contract, a.base_url, timeout=a.timeout, allow_remote=a.allow_remote)
        elif a.observations:
            obs = _strict_json(a.observations.read_text(encoding='utf-8-sig'))
            report = verify_observations(contract, obs)
        else:
            report = validate_contract_alignment(contract)
            report.pop('_producers_by_id', None)
    except (ContractError, ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'VERIFIED' else 1


if __name__ == '__main__':
    sys.exit(main())
