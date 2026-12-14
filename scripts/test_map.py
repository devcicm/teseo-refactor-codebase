#!/usr/bin/env python3
"""Teseo v2.5: graph-based test-to-domain/service/component correlation & targeted selector.

Prevents running an entire test suite blindly on every step. Every test (or test
group) is registered as a node in a directed correlation graph:

  test_id -> (domain, component, serviceId, workflowIds[], covers[file/glob])

Capabilities (Python stdlib only, passive, read-only):
  - validate: verifies every test has an explicit domain, component, serviceId,
    target/command and file coverage (rejects orphan/unmapped tests and undeclared
    services when --registry is provided).
  - select: traverses the correlation graph by --domain, --component, --service,
    --workflow, or --changed-files to return ONLY the exact subset of tests that
    must run, flagging any modified file with zero test coverage as UNCOVERED
    (UNVERIFIED, never silent PASS).
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
from path_policy import Denied, matches  # noqa: E402

GRAPH_VERSION = 'teseo-test-graph-v1'
DOMAINS = {'frontend', 'backend', 'service', 'integration', 'e2e', 'infrastructure'}


class TestMapError(ValueError):
    pass


def _strict_json(text: str):
    def reject_dup(pairs):
        seen = set()
        for k, _ in pairs:
            if k in seen:
                raise TestMapError(f'DUPLICATE_KEY:{k}')
            seen.add(k)
        return dict(pairs)

    def reject_const(name):
        raise TestMapError(f'NON_FINITE_CONSTANT:{name}')

    return json.loads(text, object_pairs_hook=reject_dup, parse_constant=reject_const)


def _non_empty_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def validate_graph(graph: dict, *, known_services: set[str] | None = None) -> dict:
    if not isinstance(graph, dict):
        raise TestMapError('GRAPH_NOT_OBJECT')
    problems: list[str] = []
    warnings: list[str] = []
    if graph.get('version') != GRAPH_VERSION:
        problems.append('BAD_TEST_GRAPH_VERSION')
    tests_raw = graph.get('tests')
    if not isinstance(tests_raw, list) or not tests_raw:
        problems.append('EMPTY_TEST_GRAPH')
        return {'status': 'BLOCKED', 'totalTests': 0, 'problems': problems, 'warnings': warnings, '_tests': []}

    seen_ids: set[str] = set()
    norm_tests: list[dict] = []
    by_domain: dict[str, int] = {}
    by_service: dict[str, int] = {}

    for idx, item in enumerate(tests_raw):
        tag = f'test[{idx}]'
        if not isinstance(item, dict):
            problems.append(f'{tag}:NOT_OBJECT')
            continue
        tid = item.get('id')
        if not _non_empty_str(tid) or tid in seen_ids:
            problems.append(f'{tag}:BAD_OR_DUPLICATE_TEST_ID')
            continue
        seen_ids.add(tid)
        domain = item.get('domain')
        component = item.get('component')
        service_id = item.get('serviceId')
        target = item.get('target')
        covers = item.get('covers')
        workflows = item.get('workflowIds', [])

        if not isinstance(domain, str) or domain not in DOMAINS:
            problems.append(f'{tid}:INVALID_OR_MISSING_DOMAIN:{domain}')
        if not _non_empty_str(component):
            problems.append(f'{tid}:ORPHAN_TEST_MISSING_COMPONENT')
        if not _non_empty_str(service_id):
            problems.append(f'{tid}:ORPHAN_TEST_MISSING_SERVICE_ID')
        elif known_services is not None and service_id not in known_services:
            problems.append(f'{tid}:UNDECLARED_SERVICE_ID:{service_id}')
        if not _non_empty_str(target):
            problems.append(f'{tid}:MISSING_TEST_TARGET')
        if not isinstance(covers, list) or not covers or any(not _non_empty_str(c) for c in covers):
            problems.append(f'{tid}:TEST_WITHOUT_FILE_CORRELATION')
            covers = []
        else:
            for pat in covers:
                segs = pat.split('/')
                if (
                    '\\' in pat
                    or pat.startswith('/')
                    or pat.endswith('/')
                    or '//' in pat
                    or any(s in ('', '.', '..') for s in segs)
                    or '.git' in {p.lower() for p in segs}
                ):
                    problems.append(f'{tid}:UNSAFE_COVER_PATTERN:{pat}')
        if not isinstance(workflows, list) or any(not _non_empty_str(w) for w in workflows):
            problems.append(f'{tid}:BAD_WORKFLOW_IDS')
            workflows = []

        if isinstance(domain, str) and domain in DOMAINS:
            by_domain[domain] = by_domain.get(domain, 0) + 1
        if _non_empty_str(service_id):
            by_service[service_id] = by_service.get(service_id, 0) + 1

        norm_tests.append({
            'id': tid,
            'domain': domain,
            'component': component,
            'serviceId': service_id,
            'target': target,
            'covers': covers,
            'workflowIds': workflows,
        })

    problems.sort()
    warnings.sort()
    return {
        'status': 'BLOCKED' if problems else 'VERIFIED',
        'scope': 'TEST_CORRELATION_GRAPH',
        'totalTests': len(norm_tests),
        'byDomain': dict(sorted(by_domain.items())),
        'byService': dict(sorted(by_service.items())),
        'problems': problems,
        'warnings': warnings,
        '_tests': norm_tests,
    }


def _strip_leading_dot_slash(p: str) -> str:
    clean = p.replace('\\', '/')
    while clean.startswith('./'):
        clean = clean[2:]
    return clean


def _file_matches_patterns(rel_path: str, patterns: list[str]) -> bool:
    clean = _strip_leading_dot_slash(rel_path)
    for pat in patterns:
        try:
            if matches(clean, pat):
                return True
        except Denied:
            continue
    return False


def select_tests(
    graph: dict,
    *,
    domain: str | None = None,
    component: str | None = None,
    service_id: str | None = None,
    workflow_id: str | None = None,
    changed_files: list[str] | None = None,
    known_services: set[str] | None = None,
) -> dict:
    """Return ONLY the correlated tests matching the requested slice (never full suite blindly)."""
    val = validate_graph(graph, known_services=known_services)
    tests = val.pop('_tests', [])
    if val['status'] == 'BLOCKED':
        return {'status': 'BLOCKED', 'problems': val['problems'], 'selected': [], 'uncoveredFiles': []}

    # Prune candidate tests first by exact filters before glob matching changed_files.
    candidates: list[dict] = []
    for t in tests:
        if domain and t['domain'] != domain:
            continue
        if component and not (t['component'] == component or t['component'].startswith(component + '/')):
            continue
        if service_id and t['serviceId'] != service_id:
            continue
        if workflow_id and workflow_id not in t['workflowIds']:
            continue
        candidates.append(t)

    selected: list[dict] = []
    uncovered: list[str] = []

    if changed_files is not None:
        norm_files = [_strip_leading_dot_slash(f) for f in changed_files if f.strip()]
        seen_sel: set[str] = set()
        for cf in norm_files:
            matched_any = False
            for t in candidates:
                if _file_matches_patterns(cf, t['covers']):
                    matched_any = True
                    if t['id'] not in seen_sel:
                        seen_sel.add(t['id'])
                        selected.append(t)
            if not matched_any:
                if not any(_file_matches_patterns(cf, t['covers']) for t in tests):
                    uncovered.append(cf)
    else:
        selected = candidates

    selected.sort(key=lambda x: x['id'])
    uncovered = sorted(set(uncovered))
    warnings: list[str] = []
    if uncovered:
        warnings.append('UNCOVERED_CHANGED_FILES:' + ','.join(uncovered))
    if not selected:
        status = 'UNVERIFIED'
        warnings.append('ZERO_TESTS_SELECTED')
    elif uncovered:
        status = 'PARTIAL'
    else:
        status = 'VERIFIED'

    return {
        'status': status,
        'scope': 'TARGETED_TEST_SELECTION',
        'selectedCount': len(selected),
        'totalInGraph': len(tests),
        'selected': selected,
        'targets': list(dict.fromkeys(t['target'] for t in selected)),
        'uncoveredFiles': uncovered,
        'warnings': sorted(warnings),
    }


def _load_known_services(registry_path: Path | None) -> set[str] | None:
    if registry_path is None:
        return None
    obj = _strict_json(registry_path.read_text(encoding='utf-8-sig'))
    services = obj.get('services', []) if isinstance(obj, dict) else []
    return {s['id'] for s in services if isinstance(s, dict) and _non_empty_str(s.get('id'))}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)

    v = sub.add_parser('validate')
    v.add_argument('--graph', required=True, type=Path)
    v.add_argument('--registry', type=Path, help='optional workflow registry to cross-check serviceId')

    s = sub.add_parser('select')
    s.add_argument('--graph', required=True, type=Path)
    s.add_argument('--registry', type=Path)
    s.add_argument('--domain', choices=sorted(DOMAINS))
    s.add_argument('--component', help='exact component or prefix, e.g. frontend/checkout')
    s.add_argument('--service', help='filter by serviceId')
    s.add_argument('--workflow', help='filter by workflowId')
    s.add_argument('--changed-files', help='comma-separated modified repo paths')

    a = ap.parse_args(argv)
    try:
        graph = _strict_json(a.graph.read_text(encoding='utf-8-sig'))
        known = _load_known_services(a.registry)
        if a.cmd == 'validate':
            report = validate_graph(graph, known_services=known)
            report.pop('_tests', None)
        else:
            files = [x.strip() for x in a.changed_files.split(',') if x.strip()] if a.changed_files else None
            report = select_tests(
                graph, domain=a.domain, component=a.component,
                service_id=a.service, workflow_id=a.workflow,
                changed_files=files, known_services=known,
            )
    except (TestMapError, OSError, ValueError) as exc:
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
