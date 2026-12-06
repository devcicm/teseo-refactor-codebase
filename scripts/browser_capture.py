#!/usr/bin/env python3
"""Teseo v2.5: real browser E2E evidence capture & SHA-256 signing bridge.

Zero top-level external dependencies (Python stdlib only).
  - Passive driver check (--check): inspects whether Playwright or browser-use
    is available. If missing, returns BLOCKED (RESOURCE_MISSING_ASK_PERMISSION)
    with a structured permissionRequest. Never auto-installs packages.
  - Opt-in live capture (--run): connects to a real browser driver (Playwright)
    on a loopback URL (refuses remote hosts unless --allow-remote), listens to
    real console errors, pageerror exceptions and failed HTTP >= 400 requests,
    writes browser_evidence.json compatible with workflow_check.py, and returns
    its exact SHA-256 digest for anti-spoofing corroboration.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import urllib.parse

LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}


class CaptureError(ValueError):
    pass


def check_drivers(*, which_fn=shutil.which, find_spec_fn=importlib.util.find_spec) -> dict:
    """Passively detect real browser automation drivers. Never installs anything."""
    detected = {}
    for mod in ('playwright', 'browser_use'):
        try:
            detected[f'python:{mod}'] = find_spec_fn(mod) is not None
        except (ImportError, ValueError):
            detected[f'python:{mod}'] = False
    for cli_bin in ('browser-use', 'playwright'):
        detected[f'cli:{cli_bin}'] = which_fn(cli_bin) is not None

    available = [k for k, present in detected.items() if present]
    if not available:
        return {
            'status': 'BLOCKED',
            'reason': 'RESOURCE_MISSING_ASK_PERMISSION',
            'detected': detected,
            'permissionRequest': {
                'actionRequired': 'ASK_OWNER_PERMISSION',
                'autoInstallAllowed': False,
                'message': (
                    'No se encontro un driver real de navegador (playwright o browser-use). '
                    'Detener ejecucion y solicitar permiso explicito al dueno para instalarlo '
                    '(p. ej. pip install playwright && playwright install chromium) o que el dueno lo instale.'
                ),
            },
        }
    return {'status': 'VERIFIED', 'detected': detected, 'availableDrivers': available}


def _validate_url(url: str, allow_remote: bool) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise CaptureError('INVALID_URL')
    if not allow_remote and parsed.hostname not in LOOPBACK_HOSTS:
        raise CaptureError(f'NON_LOOPBACK_HOST_REFUSED:{parsed.hostname}')
    return url


def _run_playwright_capture(url: str, selectors: list[str], timeout_ms: int) -> dict:
    from playwright.sync_api import sync_playwright  # lazy import only after check_drivers()

    console_errors: list[str] = []
    console_warnings: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[dict] = []
    actions: list[str] = []
    dom_assertions: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.on('console', lambda m: (
                console_errors.append(m.text) if m.type == 'error'
                else console_warnings.append(m.text) if m.type == 'warning' else None
            ))
            page.on('pageerror', lambda err: page_errors.append(str(err)))
            page.on('requestfailed', lambda req: failed_requests.append({'url': req.url, 'failure': str(req.failure)}))
            page.on('response', lambda resp: (
                failed_requests.append({'url': resp.url, 'status': resp.status}) if resp.status >= 400 else None
            ))
            page.goto(url, wait_until='networkidle', timeout=timeout_ms)
            actions.append(f'navigate:{url}')
            for sel in selectors:
                count = page.locator(sel).count()
                dom_assertions.append({'selector': sel, 'passed': count > 0, 'matches': count})
                actions.append(f'assert:{sel}')
        finally:
            browser.close()

    return {
        'tool': 'playwright',
        'consoleCaptureEnabled': True,
        'networkCaptureEnabled': True,
        'visitedUrls': [url],
        'actions': actions,
        'consoleErrors': console_errors,
        'consoleWarnings': console_warnings,
        'pageErrors': page_errors,
        'failedRequests': failed_requests,
        'domAssertions': dom_assertions,
    }


def capture_and_sign(
    workflow_id: str,
    url: str,
    out_path: Path,
    *,
    selectors: list[str] | None = None,
    timeout_ms: int = 15000,
    allow_remote: bool = False,
    runner_fn=None,
    which_fn=shutil.which,
    find_spec_fn=importlib.util.find_spec,
) -> dict:
    if not isinstance(workflow_id, str) or not workflow_id.strip():
        raise CaptureError('INVALID_WORKFLOW_ID')
    _validate_url(url, allow_remote)

    if runner_fn is None:
        drv = check_drivers(which_fn=which_fn, find_spec_fn=find_spec_fn)
        if drv['status'] != 'VERIFIED' or not drv['detected'].get('python:playwright'):
            return {
                'status': 'BLOCKED',
                'reason': 'RESOURCE_MISSING_ASK_PERMISSION',
                'detected': drv.get('detected', {}),
                'permissionRequest': {
                    'actionRequired': 'ASK_OWNER_PERMISSION',
                    'autoInstallAllowed': False,
                    'message': (
                        'Se requiere Playwright en Python para captura real de navegador y consola. '
                        'Solicitar permiso explicito al dueno para instalarlo o pedirle que lo provea.'
                    ),
                },
            }
        evidence_entry = _run_playwright_capture(url, selectors or [], timeout_ms)
    else:
        evidence_entry = runner_fn(url, selectors or [], timeout_ms)

    payload = {workflow_id: evidence_entry}
    raw_bytes = (json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(out_path.name + '.tmp')
    try:
        with tmp_path.open('wb') as f:
            f.write(raw_bytes)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, out_path)
    except BaseException:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    digest = hashlib.sha256(raw_bytes).hexdigest()

    has_errors = bool(
        evidence_entry.get('consoleErrors')
        or evidence_entry.get('pageErrors')
        or evidence_entry.get('failedRequests')
        or any(not d.get('passed') for d in evidence_entry.get('domAssertions', []))
    )
    return {
        'status': 'BLOCKED' if has_errors else 'VERIFIED',
        'workflowId': workflow_id,
        'evidenceFile': str(out_path),
        'evidenceSha256': digest,
        'consoleErrorCount': len(evidence_entry.get('consoleErrors', [])),
        'pageErrorCount': len(evidence_entry.get('pageErrors', [])),
        'failedRequestCount': len(evidence_entry.get('failedRequests', [])),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--check', action='store_true', help='passively check real browser drivers')
    ap.add_argument('--run', action='store_true', help='capture real browser evidence and emit SHA-256')
    ap.add_argument('--workflow-id', help='workflow id key in output JSON')
    ap.add_argument('--url', help='loopback URL to visit')
    ap.add_argument('--out', type=Path, help='output browser_evidence.json path')
    ap.add_argument('--assert-selector', action='append', default=[], help='CSS selector that must exist in DOM')
    ap.add_argument('--timeout-ms', type=int, default=15000)
    ap.add_argument('--allow-remote', action='store_true')
    a = ap.parse_args(argv)

    if not a.check and not a.run:
        ap.error('specify --check or --run')
    try:
        if a.check:
            report = check_drivers()
        else:
            if not a.workflow_id or not a.url or not a.out:
                ap.error('--run requires --workflow-id, --url and --out')
            report = capture_and_sign(
                a.workflow_id, a.url, a.out,
                selectors=a.assert_selector, timeout_ms=a.timeout_ms, allow_remote=a.allow_remote,
            )
    except (CaptureError, OSError, ValueError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'VERIFIED' else 2


if __name__ == '__main__':
    sys.exit(main())
