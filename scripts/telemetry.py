#!/usr/bin/env python3
"""Teseo v2.5: import runtime spans as evidence of real dependencies. Read-only.

Static import resolution cannot see what is wired at run time: dependency
injection, reflection, getattr, HTTP between services. OpenTelemetry spans
that carry code attributes can: a span whose parent lives in another file is
an edge the program actually executed.

This importer reads a span dump (JSON, {"spans": [...]} or a plain list) and
produces:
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
declared; a dump with zero spans is UNVERIFIED too — no evidence, no green.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path, PurePosixPath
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


def _context(span):
    """A corrupt context (a string, null) must degrade to empty, not crash."""
    context = span.get('context')
    return context if isinstance(context, dict) else {}


def _span_id(span):
    return span.get('spanId') or span.get('span_id') or _context(span).get('spanId')


def _parent_id(span):
    return span.get('parentSpanId') or span.get('parent_id') or _context(span).get('parentSpanId')


def _norm(filepath):
    """A tracer may emit Windows separators: normalize before comparing with
    the static graph, or a real edge looks runtime-only and golden flows vanish."""
    return PurePosixPath(filepath.replace(chr(92), '/')).as_posix()


def _strict_json(text):
    """RFC 8259 strict: duplicate keys are an integrity failure, not a last-one-wins."""
    def reject(pairs):
        seen = set()
        for key, _ in pairs:
            if key in seen:
                raise ContractError('DUPLICATE_KEY: ' + key)
            seen.add(key)
        return dict(pairs)
    return json.loads(text, object_pairs_hook=reject)


def load_spans(path):
    """A span dump: {"spans": [...]} or a plain list. Returns {spanId: span}.

    Duplicate JSON keys are rejected: last-one-wins would let a reviewer read
    one document and the validator another."""
    document = _strict_json(Path(path).read_text(encoding='utf-8'))
    spans = document.get('spans') if isinstance(document, dict) else document
    if not isinstance(spans, list):
        raise ContractError('BAD_SPAN_DUMP')
    by_id = {}
    for span in spans:
        if not isinstance(span, dict):
            raise ContractError('BAD_SPAN')
        span_id = _span_id(span)
        if not isinstance(span_id, str) or not span_id or span_id in by_id:
            raise ContractError('BAD_OR_DUPLICATE_SPAN_ID')
        by_id[span_id] = span
    return by_id


def derive(by_id):
    """Runtime edges, flow coverage per file, and the builds the dump mixes.

    A flow reaches every file its trace touched: the root span names the flow,
    and the name propagates down the parent chain to each span with a
    code.filepath. Root resolution is memoised, so a deep chain costs O(N) and
    a malicious 100k-span chain cannot turn the import into a quadratic walk.

    Edges are keyed by (caller, callee) tuples; only the final report renders
    them as strings, so a filepath containing ' -> ' cannot corrupt the
    comparison with the static graph. A span whose chain never reaches a root
    (a cycle, or a lost parent inside the dump) is `orphaned`: its file is
    listed but contributes no flow, and the report goes PARTIAL — silent
    coverage loss is how a gate skips the golden flows it needed.
    """
    edges = {}
    coverage = {}
    files = set()
    builds = set()
    buildless = 0
    orphaned = set()
    root_flow = {}   # span id -> flow name of its trace root
    for start_id in by_id:
        span = by_id[start_id]
        build = _build_id(span)
        if build:
            builds.add(build)
        else:
            buildless += 1
        if start_id in root_flow:
            continue
        chain = []
        node = start_id
        flow = None
        while True:
            if node in root_flow:
                flow = root_flow[node]
                break
            if node is None or node not in by_id:
                # The last chain member is the trace root: its name names the flow.
                top = chain[-1] if chain else start_id
                name = by_id[top].get('name')
                flow = name if isinstance(name, str) and name else top
                root_flow[top] = flow
                if chain:
                    chain.pop()
                break
            if node in chain:
                orphaned.update(chain)   # a cycle: the trace never reaches a root
                chain = []
                break
            chain.append(node)
            node = _parent_id(by_id[node])
        for member in chain:
            root_flow[member] = flow
    for span_id, span in by_id.items():
        filepath = _attr(span, CODE_FILEPATH)
        if not filepath:
            continue
        filepath = _norm(filepath)
        files.add(filepath)
        flow = root_flow.get(span_id)
        if flow is not None:
            coverage.setdefault(filepath, set()).add(flow)
        parent_id = _parent_id(span)
        parent = by_id.get(parent_id) if parent_id else None
        if parent is not None:
            caller = _attr(parent, CODE_FILEPATH)
            if caller and caller != filepath:
                key = (_norm(caller), filepath)
                edges[key] = edges.get(key, 0) + 1
    return {'edges': edges,
            'coverage': {f: sorted(names) for f, names in sorted(coverage.items())},
            'files': sorted(files),
            'builds': sorted(builds), 'spans_without_build_id': buildless,
            'orphaned_spans': sorted(orphaned),
            'unverified_build': ('0 spans in dump: no evidence, no VERIFIED' if not by_id else
                                 None if len(builds) <= 1 and buildless == 0 else
                                 f'{len(builds)} build id(s) and {buildless} span(s) without one: which build produced this?')}


def runtime_only(runtime_edges, static_edges):
    """Edges the program executed that the static graph does not have."""
    return {edge: count for edge, count in runtime_edges.items() if edge not in static_edges}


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
            report['runtime_only'] = {f'{caller} -> {callee}': count
                                      for (caller, callee), count
                                      in runtime_only(report['edges'], static).items()}
        if a.change:
            report['flows_for_changes'] = flows_for(report['coverage'],
                                                    [_norm(path) for path in a.change])
        report['edges'] = {f'{caller} -> {callee}': count
                           for (caller, callee), count in report['edges'].items()}
        report['ignored_attributes'] = 'everything outside code.filepath, code.function, build.id, service.version'
        if report['unverified_build']:
            status = 'UNVERIFIED'
        elif report['orphaned_spans']:
            status = 'PARTIAL'   # traces that never reached a root: silent coverage loss otherwise
        else:
            status = 'VERIFIED'
        result = {'status': status, **report}
    except (ContractError, ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'VERIFIED' else 1


if __name__ == '__main__':
    sys.exit(main())
