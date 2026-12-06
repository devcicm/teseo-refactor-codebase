#!/usr/bin/env python3
"""Teseo v2.5: deterministic field-to-graph correlation validator & lineage tracer.

Implements Key 7 (mathematical set/graph model G = (V, E)) together with
cross-layer field correlation (FE <-> API <-> Model <-> DB):
  - Validates the 4 graph invariants in O(V + E):
      1. Zero dangling edges (every endpoint exists in V).
      2. Single owner (every non-root node has exactly 1 incoming OWNS edge).
      3. Acyclic ownership hierarchy (OWNS forms a forest, no cycles).
      4. Exact reachability/impact scoping via BFS (collections.deque).
  - Validates cross-node field mappings in O(V + E + F):
      * Both sourceNode and targetNode exist in V.
      * Declared node fields match mapped field names.
      * Strict type parity (mismatch without explicit transform -> BLOCKED).
      * Required target fields have at least one incoming mapping.
      * Mapped nodes must be connected by a graph edge/path (CONSUMES/EXECUTES/IMPORTS).
  - Traces upstream and downstream field lineage in O(F) with cycle protection.
"""
from __future__ import annotations
import argparse
from collections import deque
import json
from pathlib import Path
import sys
from typing import Any

CORRELATION_VERSION = 'teseo-correlation-graph-v1'
VALID_NODE_KINDS = frozenset({
    'domain', 'service', 'endpoint', 'component', 'model', 'table', 'test', 'file',
})
VALID_RELATIONS = frozenset({'OWNS', 'IMPORTS', 'CONSUMES', 'EXECUTES', 'TESTS'})
DATAFLOW_RELATIONS = frozenset({'CONSUMES', 'EXECUTES', 'IMPORTS'})
IMPACT_RELATIONS = frozenset({'IMPORTS', 'CONSUMES', 'EXECUTES', 'TESTS'})
VALID_FIELD_TYPES = frozenset({
    'string', 'integer', 'number', 'boolean', 'array', 'object', 'null', 'any',
})


class CorrelationError(ValueError):
    pass


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _build_index(doc: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    problems: list[str] = []
    if not isinstance(doc, dict):
        return {}, [], [], ['CORRELATION_DOC_MUST_BE_OBJECT']
    if doc.get('version') != CORRELATION_VERSION:
        problems.append(f'UNSUPPORTED_VERSION:{doc.get("version")}')

    raw_nodes = doc.get('nodes')
    raw_edges = doc.get('edges', [])
    raw_mappings = doc.get('fieldMappings', [])

    if not isinstance(raw_nodes, list) or not raw_nodes:
        problems.append('MISSING_OR_EMPTY_NODES')
        return {}, [], [], problems
    if not isinstance(raw_edges, list):
        problems.append('INVALID_EDGES_LIST')
        raw_edges = []
    if not isinstance(raw_mappings, list):
        problems.append('INVALID_FIELD_MAPPINGS_LIST')
        raw_mappings = []

    nodes: dict[str, dict[str, Any]] = {}
    for idx, n in enumerate(raw_nodes):
        if not isinstance(n, dict):
            problems.append(f'NODE_NOT_OBJECT:{idx}')
            continue
        nid = n.get('id')
        kind = n.get('kind')
        if not _is_nonempty_str(nid):
            problems.append(f'NODE_MISSING_ID:{idx}')
            continue
        if nid in nodes:
            problems.append(f'DUPLICATE_NODE_ID:{nid}')
            continue
        if not isinstance(kind, str) or kind not in VALID_NODE_KINDS:
            problems.append(f'INVALID_NODE_KIND:{nid}:{kind}')
        fields = n.get('fields')
        if fields is not None:
            if not isinstance(fields, dict):
                problems.append(f'INVALID_NODE_FIELDS:{nid}')
            else:
                for fk, fv in fields.items():
                    if not _is_nonempty_str(fk) or not isinstance(fv, str) or fv not in VALID_FIELD_TYPES:
                        problems.append(f'INVALID_FIELD_SPEC:{nid}.{fk}:{fv}')
        req = n.get('requiredFields')
        if req is not None:
            if not isinstance(req, list) or not all(_is_nonempty_str(r) for r in req):
                problems.append(f'INVALID_REQUIRED_FIELDS:{nid}')
        nodes[nid] = n

    return nodes, raw_edges, raw_mappings, problems


def _has_directed_path(adj: dict[str, list[str]], src: str, dst: str) -> bool:
    if src == dst:
        return True
    visited = {src}
    q: deque[str] = deque([src])
    while q:
        cur = q.popleft()
        for nxt in adj.get(cur, ()):
            if nxt == dst:
                return True
            if nxt not in visited:
                visited.add(nxt)
                q.append(nxt)
    return False


def validate_correlation_graph(doc: dict[str, Any]) -> dict[str, Any]:
    """Validate graph invariants + cross-layer field correlations in O(V + E + F)."""
    nodes, raw_edges, raw_mappings, problems = _build_index(doc)
    warnings: list[str] = []

    owns_in: dict[str, list[str]] = {nid: [] for nid in nodes}
    owns_out: dict[str, list[str]] = {nid: [] for nid in nodes}
    dataflow_adj: dict[str, list[str]] = {nid: [] for nid in nodes}
    valid_edges: list[dict[str, Any]] = []

    for idx, e in enumerate(raw_edges):
        if not isinstance(e, dict):
            problems.append(f'EDGE_NOT_OBJECT:{idx}')
            continue
        u = e.get('from')
        v = e.get('to')
        rel = e.get('relation')
        if not _is_nonempty_str(u) or not _is_nonempty_str(v):
            problems.append(f'EDGE_MISSING_ENDPOINTS:{idx}')
            continue
        if not isinstance(rel, str) or rel not in VALID_RELATIONS:
            problems.append(f'INVALID_EDGE_RELATION:{u}->{v}:{rel}')
            continue
        if u not in nodes or v not in nodes:
            problems.append(f'DANGLING_EDGE:{u}-[{rel}]->{v}')
            continue
        valid_edges.append(e)
        if rel == 'OWNS':
            owns_in[v].append(u)
            owns_out[u].append(v)
        if rel in DATAFLOW_RELATIONS:
            dataflow_adj[u].append(v)

    # Invariant 1: Single owner for every non-root node (kind != 'domain')
    for nid, n in nodes.items():
        owners = owns_in[nid]
        if n.get('kind') == 'domain':
            if len(owners) > 1:
                problems.append(f'MULTIPLE_OWNERS:{nid}:{",".join(owners)}')
        else:
            if len(owners) == 0:
                problems.append(f'ORPHAN_NODE:{nid}')
            elif len(owners) > 1:
                problems.append(f'MULTIPLE_OWNERS:{nid}:{",".join(owners)}')

    # Invariant 3: Acyclic OWNS hierarchy via Kahn topological scan O(V + E)
    in_deg = {nid: len(owns_in[nid]) for nid in nodes}
    q: deque[str] = deque(nid for nid, deg in in_deg.items() if deg == 0)
    visited_count = 0
    while q:
        cur = q.popleft()
        visited_count += 1
        for child in owns_out[cur]:
            in_deg[child] -= 1
            if in_deg[child] == 0:
                q.append(child)
    if visited_count != len(nodes):
        cyclic = sorted(nid for nid, deg in in_deg.items() if deg > 0)
        problems.append(f'OWNS_CYCLE:{",".join(cyclic[:10])}')

    # Cross-layer field correlation validation O(F)
    mapped_targets: dict[str, set[str]] = {nid: set() for nid in nodes}
    mapping_ids: set[str] = set()
    valid_mappings = 0

    for idx, fm in enumerate(raw_mappings):
        if not isinstance(fm, dict):
            problems.append(f'FIELD_MAPPING_NOT_OBJECT:{idx}')
            continue
        mid = fm.get('id', f'fm#{idx}')
        if not _is_nonempty_str(mid):
            problems.append(f'FIELD_MAPPING_INVALID_ID:{idx}')
            continue
        if mid in mapping_ids:
            problems.append(f'DUPLICATE_FIELD_MAPPING_ID:{mid}')
            continue
        mapping_ids.add(mid)

        s_node = fm.get('sourceNode')
        s_field = fm.get('sourceField')
        s_type = fm.get('sourceType')
        t_node = fm.get('targetNode')
        t_field = fm.get('targetField')
        t_type = fm.get('targetType')
        transform = fm.get('transform')

        if not all(_is_nonempty_str(x) for x in (s_node, s_field, t_node, t_field)):
            problems.append(f'FIELD_MAPPING_INCOMPLETE:{mid}')
            continue
        if s_node not in nodes or t_node not in nodes:
            problems.append(f'FIELD_MAPPING_DANGLING_NODE:{mid}:{s_node}->{t_node}')
            continue
        if not isinstance(s_type, str) or s_type not in VALID_FIELD_TYPES:
            problems.append(f'INVALID_SOURCE_FIELD_TYPE:{mid}:{s_type}')
            continue
        if not isinstance(t_type, str) or t_type not in VALID_FIELD_TYPES:
            problems.append(f'INVALID_TARGET_FIELD_TYPE:{mid}:{t_type}')
            continue

        sn_fields = nodes[s_node].get('fields')
        if isinstance(sn_fields, dict):
            if s_field not in sn_fields:
                problems.append(f'UNKNOWN_SOURCE_FIELD:{mid}:{s_node}.{s_field}')
            elif sn_fields[s_field] != s_type:
                problems.append(f'SOURCE_FIELD_TYPE_DRIFT:{mid}:{s_node}.{s_field}:{s_type}!={sn_fields[s_field]}')

        tn_fields = nodes[t_node].get('fields')
        if isinstance(tn_fields, dict):
            if t_field not in tn_fields:
                problems.append(f'UNKNOWN_TARGET_FIELD:{mid}:{t_node}.{t_field}')
            elif tn_fields[t_field] != t_type:
                problems.append(f'TARGET_FIELD_TYPE_DRIFT:{mid}:{t_node}.{t_field}:{t_type}!={tn_fields[t_field]}')

        has_transform = _is_nonempty_str(transform)
        if s_type != t_type and not has_transform:
            problems.append(f'FIELD_TYPE_MISMATCH:{mid}:{s_type}->{t_type}')

        # Verify graph connectivity between sourceNode and targetNode
        if s_node != t_node and not _has_directed_path(dataflow_adj, s_node, t_node):
            problems.append(f'UNLINKED_FIELD_CORRELATION:{mid}:{s_node}->{t_node}')

        mapped_targets[t_node].add(t_field)
        valid_mappings += 1

    # Check requiredFields coverage on target nodes that participate in mappings or declare requiredFields
    for nid, n in nodes.items():
        req = n.get('requiredFields')
        if isinstance(req, list) and req:
            for rf in req:
                if _is_nonempty_str(rf) and rf not in mapped_targets[nid]:
                    problems.append(f'UNMAPPED_REQUIRED_FIELD:{nid}.{rf}')

    status = 'BLOCKED' if problems else 'VERIFIED'
    return {
        'status': status,
        'version': CORRELATION_VERSION,
        'counts': {
            'nodes': len(nodes),
            'edges': len(valid_edges),
            'fieldMappings': valid_mappings,
        },
        'problems': problems,
        'warnings': warnings,
    }


def query_impact(doc: dict[str, Any], node_id: str) -> dict[str, Any]:
    """Compute exact impacted nodes, tests and refs reachable from node_id in O(V + E)."""
    val = validate_correlation_graph(doc)
    if val['status'] != 'VERIFIED':
        return {'status': 'BLOCKED', 'reason': 'INVALID_GRAPH', 'problems': val['problems']}
    if not _is_nonempty_str(node_id):
        return {'status': 'BLOCKED', 'reason': 'INVALID_NODE_ID'}

    nodes = {n['id']: n for n in doc['nodes']}
    if node_id not in nodes:
        return {'status': 'BLOCKED', 'reason': f'NODE_NOT_FOUND:{node_id}'}

    # Build both forward (CONSUMES/EXECUTES/IMPORTS) and reverse (who imports/consumes/tests me)
    fwd: dict[str, list[tuple[str, str]]] = {nid: [] for nid in nodes}
    rev: dict[str, list[tuple[str, str]]] = {nid: [] for nid in nodes}
    for e in doc.get('edges', []):
        rel = e['relation']
        if rel in IMPACT_RELATIONS:
            fwd[e['from']].append((e['to'], rel))
            rev[e['to']].append((e['from'], rel))

    visited: set[str] = {node_id}
    impacted: list[str] = []
    correlated_tests: list[str] = []
    refs: list[str] = []
    q: deque[str] = deque([node_id])

    while q:
        cur = q.popleft()
        ref = nodes[cur].get('ref')
        if _is_nonempty_str(ref) and ref not in refs:
            refs.append(ref)
        for nxt, rel in fwd[cur] + rev[cur]:
            if nxt in visited:
                continue
            visited.add(nxt)
            impacted.append(nxt)
            if nodes[nxt].get('kind') == 'test' or rel == 'TESTS':
                correlated_tests.append(nxt)
            q.append(nxt)

    return {
        'status': 'VERIFIED',
        'nodeId': node_id,
        'impactedNodes': sorted(impacted),
        'correlatedTests': sorted(set(correlated_tests)),
        'refs': refs,
    }


def trace_field(doc: dict[str, Any], node_id: str, field_name: str) -> dict[str, Any]:
    """Trace upstream and downstream field correlation lineage in O(F) with cycle guard."""
    val = validate_correlation_graph(doc)
    if val['status'] != 'VERIFIED':
        return {'status': 'BLOCKED', 'reason': 'INVALID_GRAPH', 'problems': val['problems']}
    if not _is_nonempty_str(node_id) or not _is_nonempty_str(field_name):
        return {'status': 'BLOCKED', 'reason': 'INVALID_FIELD_QUERY'}

    fwd: dict[tuple[str, str], list[dict[str, Any]]] = {}
    rev: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for fm in doc.get('fieldMappings', []):
        sk = (fm['sourceNode'], fm['sourceField'])
        tk = (fm['targetNode'], fm['targetField'])
        fwd.setdefault(sk, []).append(fm)
        rev.setdefault(tk, []).append(fm)

    start = (node_id, field_name)

    def _walk(adj: dict[tuple[str, str], list[dict[str, Any]]], next_key) -> list[dict[str, Any]]:
        seen = {start}
        out: list[dict[str, Any]] = []
        q: deque[tuple[str, str]] = deque([start])
        while q:
            cur = q.popleft()
            for fm in adj.get(cur, ()):
                out.append({
                    'id': fm.get('id'),
                    'from': f"{fm['sourceNode']}.{fm['sourceField']}",
                    'to': f"{fm['targetNode']}.{fm['targetField']}",
                    'sourceType': fm['sourceType'],
                    'targetType': fm['targetType'],
                    'transform': fm.get('transform'),
                })
                nk = next_key(fm)
                if nk not in seen:
                    seen.add(nk)
                    q.append(nk)
        return out

    downstream = _walk(fwd, lambda fm: (fm['targetNode'], fm['targetField']))
    upstream = _walk(rev, lambda fm: (fm['sourceNode'], fm['sourceField']))

    return {
        'status': 'VERIFIED',
        'origin': f'{node_id}.{field_name}',
        'upstream': upstream,
        'downstream': downstream,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_val = sub.add_parser('validate', help='validate graph invariants and field correlations')
    p_val.add_argument('--graph', required=True, type=Path)

    p_imp = sub.add_parser('impact', help='query impacted nodes and correlated tests for a node')
    p_imp.add_argument('--graph', required=True, type=Path)
    p_imp.add_argument('--node', required=True)

    p_tr = sub.add_parser('trace-field', help='trace upstream/downstream lineage of a field')
    p_tr.add_argument('--graph', required=True, type=Path)
    p_tr.add_argument('--node', required=True)
    p_tr.add_argument('--field', required=True)

    a = ap.parse_args(argv)
    try:
        doc = json.loads(a.graph.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': f'GRAPH_LOAD_ERROR:{exc}'}, ensure_ascii=False))
        return 2

    if a.cmd == 'validate':
        res = validate_correlation_graph(doc)
    elif a.cmd == 'impact':
        res = query_impact(doc, a.node)
    elif a.cmd == 'trace-field':
        res = trace_field(doc, a.node, a.field)
    else:
        res = {'status': 'BLOCKED', 'reason': f'UNKNOWN_CMD:{a.cmd}'}

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('status') == 'VERIFIED' else 2


if __name__ == '__main__':
    sys.exit(main())
