#!/usr/bin/env python3
"""Teseo v2.5: import runtime spans as evidence of real dependencies. Read-only.

Static import resolution cannot see what is wired at run time: dependency
injection, reflection, getattr, HTTP between services. OpenTelemetry spans
that carry code attributes can: a span whose parent lives in another file is
an edge the program actually executed.

This importer reads a span dump (JSON) and produces:
- runtime edges: caller file -> callee file, with execution counts;
- flow coverage: which flows (root spans) touched each file, so the gate of a
  batch runs exactly the golden flows that reach its changes;
- runtime-only edges: edges the static graph does not have (its blind spots,
  now with evidence).

Only code.* and build.id attributes are read; every other attribute is ignored
without being parsed (spans can carry secrets). Spans without code.filepath
contribute nothing. Absence of a span is NOT evidence of absence: sampling
makes runtime edges a minimum proof of existence, never an exhaustive catalog.
Spans from more than one build id are reported as UNVERIFIED unless one is
declared.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

CODE_FILEPATH = 'code.filepath'
CODE_FUNCTION = 'code.function'
BUILD_ID = ('build.id', 'service.version')
WHITELIST = {CODE_FILEPATH, CODE_FUNCTION} | set(BUILD_ID)


class ContractError(ValueError):
    pass


def _attr(span, name):
    attributes = span.get('attributes')
    if not isinstance(attributes, dict):
        return None
    value = attributes.get(name)
    return value if isinstance(value, str) and value else None


def _build_id(span):
    for name in BUILD_ID:
        value = _attr(span, name)
        if value:
            return value
    return None


def load_spans(path):
    """A span dump: {"spans": [...]} or a plain list. {spanId: span}."""
    document = json.loads(Path(path).read_text(encoding='utf-8'))
    spans = document.get('spans') if isinstance(document, dict) else document
    if not isinstance(spans, list):
        raise ContractError('BAD_SPAN_DUMP')
    by_id = {}
    for span in spans:
        if not isinstance(span, dict):
            raise ContractError('BAD_SPAN')
        span_id = span.get('spanId') or span.get('span_id') or span.get('context', {}).get('spanId')
        if not isinstance(span_id, str) or not span_id or span_id in by_id:
            raise ContractError('BAD_OR_DUPLICATE_SPAN_ID')
        by_id[span_id] = span
    return by_id


def derive(by_id):
    """Runtime edges, flow coverage per file, and the builds the dump mixes.

    A flow reaches every file its trace touched: the root span names the flow,
    and the name propagates down the parent chain to each span with a
    code.filepath.
    """
    edges = {}
    coverage = {}
    files = set()
    builds = set()
    buildless = 0
    roots = {}
    for span_id, span in by_id.items():
        parent_id = span.get('parentSpanId') or span.get('parent_id') or span.get('context', {}).get('parentSpanId')
        build = _build_id(span)
        if build:
            builds.add(build)
        else:
            buildless += 1
        if parent_id is None or parent_id not in by_id:
            roots[span_id] = span.get('name') or span_id
    for span_id, span in by_id.items():
        build = _build_id(span)
        filepath = _attr(span, CODE_FILEPATH)
        if not filepath:
            continue
        files.add(filepath)
        # Walk up to this span's trace root: the flow that reaches this file.
        node, seen = span_id, set()
        while node is not None and node not in seen:
            seen.add(node)
            if node in roots:
                coverage.setdefault(filepath, set()).add(roots[node])
                break
            parent = by_id.get(node)
            node = (parent.get('parentSpanId') or parent.get('parent_id')
                    or parent.get('context', {}).get('parentSpanId')) if parent else None
        parent = by_id.get(span.get('parentSpanId') or span.get('parent_id') or span.get('context', {}).get('parentSpanId'))
        if parent is not None:
            caller = _attr(parent, CODE_FILEPATH)
            if caller and caller != filepath:
                edges[(caller, filepath)] = edges.get((caller, filepath), 0) + 1
    return {'edges': {f'{a} -> {b}': n for (a, b), n in sorted(edges.items())},
            'coverage': {f: sorted(names) for f, names in sorted(coverage.items())},
            'files': sorted(files),
            'builds': sorted(builds), 'spans_without_build_id': buildless,
            'unverified_build': None if len(builds) <= 1 and buildless == 0 else
            f'{len(builds)} build id(s) and {buildless} span(s) without one: which build produced this?'}


def runtime_only(runtime_edges, static_edges):
    """Edges the program executed that the static graph does not have."""
    return {edge: count for edge, count in runtime_edges.items()
            if tuple(edge.split(' -> ')) not in static_edges}


def flows_for(coverage, changed):
    """The golden flows a batch must run: those that reach any changed file."""
    touched = set()
    for file in changed:
        touched.update(coverage.get(file, []))
    return sorted(touched)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--spans', required=True, help='span dump (JSON)')
    ap.add_argument('--static', help='the static graph edges, as JSON: [[caller, callee], ...]')
    ap.add_argument('--change', action='append', default=[], help='changed file: report the flows that reach it')
    a = ap.parse_args()
    try:
        by_id = load_spans(a.spans)
        report = derive(by_id)
        if a.static:
            static = {tuple(edge) for edge in json.loads(Path(a.static).read_text(encoding='utf-8'))}
            report['runtime_only'] = runtime_only(report['edges'], static)
        if a.change:
            report['flows_for_changes'] = flows_for(report['coverage'], a.change)
        report['ignored_attributes'] = 'everything outside code.filepath, code.function, build.id, service.version'
        status = 'UNVERIFIED' if report['unverified_build'] else 'VERIFIED'
        result = {'status': status, **report}
    except (ContractError, ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'VERIFIED' else 1


if __name__ == '__main__':
    sys.exit(main())
