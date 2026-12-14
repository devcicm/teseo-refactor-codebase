#!/usr/bin/env python3
"""Teseo v2.5: deterministic field-to-graph correlation validator & lineage tracer.

Implements Key 7 (mathematical set/graph model G = (V, E)) together with
cross-layer field correlation (FE <-> API <-> Model <-> DB):
  - Validates graph invariants & circular dependencies in O(V + E):
      1. Zero dangling edges and zero duplicate/self-loop edges.
      2. Single owner (every non-root node has exactly 1 incoming OWNS edge).
      3. Acyclic hierarchy (OWNS) AND circular dependency detection across
         IMPORTS, CONSUMES, EXECUTES, combined dataflow edges, and fieldMappings.
      4. Directed impact scoping via BFS (collections.deque) preserving TESTS.
  - Validates cross-node field mappings in O(V + E + F):
      * Explicit unique mapping id, existing sourceNode/targetNode.
      * Declared node fields match mapped field names and types (no conflicting types).
      * Strict type parity (mismatch without explicit transform -> BLOCKED).
      * Required target fields on data-receiving nodes have an external incoming mapping.
      * Mapped nodes must be connected by a directed graph path (CONSUMES/EXECUTES/IMPORTS).
  - Traces upstream and downstream field lineage in O(F) with strict origin validation.
"""
from __future__ import annotations
import argparse
from collections import deque
import json
import math
from pathlib import Path
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from teseo_vocab import CORRELATION_FIELD_TYPES as VALID_FIELD_TYPES  # noqa: E402

CORRELATION_VERSION = 'teseo-correlation-graph-v1'
VALID_NODE_KINDS = frozenset({
    'domain', 'service', 'endpoint', 'component', 'model', 'table', 'test', 'file',
})
VALID_RELATIONS = frozenset({'OWNS', 'IMPORTS', 'CONSUMES', 'EXECUTES', 'TESTS'})
DATAFLOW_RELATIONS = frozenset({'CONSUMES', 'EXECUTES', 'IMPORTS'})
ACYCLIC_RELATIONS = ('OWNS', 'IMPORTS', 'CONSUMES', 'EXECUTES')


class CorrelationError(ValueError):
    pass


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _strict_json_loads(text: str) -> Any:
    def _no_dups(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise CorrelationError(f'DUPLICATE_JSON_KEY:{k}')
            obj[k] = v
        return obj

    def _no_nan(tok):
        raise CorrelationError(f'NON_STANDARD_JSON_CONSTANT:{tok}')

    parsed = json.loads(text, object_pairs_hook=_no_dups, parse_constant=_no_nan)
    return parsed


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


def _find_cycle_nodes(node_ids: list[str], out_adj: dict[str, list[str]]) -> list[str]:
    """Return sorted nodes participating in directed cycles using O(V + E) Kahn scan."""
    in_deg = {nid: 0 for nid in node_ids}
    for u in node_ids:
        for v in out_adj.get(u, ()):
            if v in in_deg:
                in_deg[v] += 1
    q: deque[str] = deque(nid for nid, deg in in_deg.items() if deg == 0)
    visited = 0
    while q:
        cur = q.popleft()
        visited += 1
        for nxt in out_adj.get(cur, ()):
            if nxt in in_deg:
                in_deg[nxt] -= 1
                if in_deg[nxt] == 0:
                    q.append(nxt)
    if visited == len(node_ids):
        return []
    return sorted(nid for nid, deg in in_deg.items() if deg > 0)


def validate_correlation_graph(doc: dict[str, Any]) -> dict[str, Any]:
    """Validate graph invariants, circular dependencies & field correlations in O(V + E + F)."""
    nodes, raw_edges, raw_mappings, problems = _build_index(doc)
    warnings: list[str] = []

    owns_in: dict[str, list[str]] = {nid: [] for nid in nodes}
    rel_out: dict[str, dict[str, list[str]]] = {
        rel: {nid: [] for nid in nodes} for rel in VALID_RELATIONS
    }
    dataflow_adj: dict[str, list[str]] = {nid: [] for nid in nodes}
    dataflow_in_count: dict[str, int] = {nid: 0 for nid in nodes}
    seen_edges: set[tuple[str, str, str]] = set()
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
        if u == v:
            problems.append(f'SELF_LOOP_EDGE:{u}-[{rel}]->{v}')
            continue
        ekey = (u, v, rel)
        if ekey in seen_edges:
            problems.append(f'DUPLICATE_EDGE:{u}-[{rel}]->{v}')
            continue
        seen_edges.add(ekey)
        valid_edges.append(e)
        rel_out[rel][u].append(v)
        if rel == 'OWNS':
            owns_in[v].append(u)
        if rel in DATAFLOW_RELATIONS:
            dataflow_adj[u].append(v)
            dataflow_in_count[v] += 1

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

    # Invariant 3 + Circular Dependency Checks across OWNS, IMPORTS, CONSUMES, EXECUTES & combined dataflow
    all_nids = list(nodes.keys())
    owns_cyclic = _find_cycle_nodes(all_nids, rel_out['OWNS'])
    if owns_cyclic:
        problems.append(f'OWNS_CYCLE:{",".join(owns_cyclic[:10])}')

    for rel in ('IMPORTS', 'CONSUMES', 'EXECUTES'):
        cyc = _find_cycle_nodes(all_nids, rel_out[rel])
        if cyc:
            problems.append(f'CIRCULAR_DEPENDENCY:{rel}:{",".join(cyc[:10])}')

    df_cyc = _find_cycle_nodes(all_nids, dataflow_adj)
    if df_cyc:
        problems.append(f'DATAFLOW_CYCLE:{",".join(df_cyc[:10])}')

    # Cross-layer field correlation validation O(F)
    mapped_targets: dict[str, set[str]] = {nid: set() for nid in nodes}
    inferred_field_types: dict[tuple[str, str], str] = {}
    field_adj: dict[str, list[str]] = {}
    field_nodes_set: set[str] = set()
    mapping_ids: set[str] = set()
    valid_mappings = 0

    for idx, fm in enumerate(raw_mappings):
        if not isinstance(fm, dict):
            problems.append(f'FIELD_MAPPING_NOT_OBJECT:{idx}')
            continue
        mid = fm.get('id')
        if not _is_nonempty_str(mid):
            problems.append(f'FIELD_MAPPING_MISSING_ID:{idx}')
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
        if s_node == t_node and s_field == t_field:
            problems.append(f'SELF_FIELD_MAPPING:{mid}:{s_node}.{s_field}')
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

        # Detect contradictory declared types even when node omits `fields`
        for nf_key, nf_type in (((s_node, s_field), s_type), ((t_node, t_field), t_type)):
            prev_t = inferred_field_types.get(nf_key)
            if prev_t is not None and prev_t != nf_type:
                problems.append(f'FIELD_TYPE_CONFLICT:{nf_key[0]}.{nf_key[1]}:{prev_t}!={nf_type}')
            else:
                inferred_field_types[nf_key] = nf_type

        has_transform = _is_nonempty_str(transform)
        if s_type != t_type and not has_transform:
            problems.append(f'FIELD_TYPE_MISMATCH:{mid}:{s_type}->{t_type}')

        # Verify graph connectivity between sourceNode and targetNode
        if s_node != t_node and not _has_directed_path(dataflow_adj, s_node, t_node):
            problems.append(f'UNLINKED_FIELD_CORRELATION:{mid}:{s_node}->{t_node}')

        if s_node != t_node:
            mapped_targets[t_node].add(t_field)

        fk_src = f'{s_node}.{s_field}'
        fk_dst = f'{t_node}.{t_field}'
        field_nodes_set.add(fk_src)
        field_nodes_set.add(fk_dst)
        field_adj.setdefault(fk_src, []).append(fk_dst)
        valid_mappings += 1

    # Detect cycles in fieldMappings (e.g. A.x -> B.y -> A.x)
    fm_cyc = _find_cycle_nodes(sorted(field_nodes_set), field_adj)
    if fm_cyc:
        problems.append(f'FIELD_MAPPING_CYCLE:{",".join(fm_cyc[:10])}')

    # Check requiredFields coverage on data-receiving nodes (avoid false positives on source-only UI components)
    for nid, n in nodes.items():
        req = n.get('requiredFields')
        if isinstance(req, list) and req:
            is_receiver = dataflow_in_count[nid] > 0 or n.get('kind') in ('endpoint', 'table', 'model')
            if is_receiver:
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
    """Compute directed impacted nodes, correlated tests and refs from node_id in O(V + E).

    Propagation rules (directed, no spurious sibling bounce):
      - Upstream callers/dependents: who IMPORTS or CONSUMES `cur` (reverse IMPORTS/CONSUMES).
      - Downstream execution targets: what `cur` EXECUTES (forward EXECUTES).
      - Correlated tests: any node with a TESTS edge targeting `node_id` or any impacted node.
    """
    val = validate_correlation_graph(doc)
    if val['status'] != 'VERIFIED':
        return {'status': 'BLOCKED', 'reason': 'INVALID_GRAPH', 'problems': val['problems']}
    if not _is_nonempty_str(node_id):
        return {'status': 'BLOCKED', 'reason': 'INVALID_NODE_ID'}

    nodes = {n['id']: n for n in doc['nodes']}
    if node_id not in nodes:
        return {'status': 'BLOCKED', 'reason': f'NODE_NOT_FOUND:{node_id}'}

    rev_dependents: dict[str, list[str]] = {nid: [] for nid in nodes}
    fwd_executes: dict[str, list[str]] = {nid: [] for nid in nodes}
    rev_tests: dict[str, list[str]] = {nid: [] for nid in nodes}

    for e in doc.get('edges', []):
        rel = e['relation']
        u, v = e['from'], e['to']
        if rel in ('IMPORTS', 'CONSUMES'):
            rev_dependents[v].append(u)
        elif rel == 'EXECUTES':
            fwd_executes[u].append(v)
        elif rel == 'TESTS':
            rev_tests[v].append(u)

    visited: set[str] = {node_id}
    impacted: list[str] = []
    q: deque[str] = deque([node_id])

    while q:
        cur = q.popleft()
        for nxt in rev_dependents[cur] + fwd_executes[cur]:
            if nxt not in visited:
                visited.add(nxt)
                impacted.append(nxt)
                q.append(nxt)

    # Collect correlated tests for node_id and every impacted node (multi-relation safe)
    correlated_tests: set[str] = set()
    for target in list(visited):
        if nodes[target].get('kind') == 'test' and target != node_id:
            correlated_tests.add(target)
        for tester in rev_tests[target]:
            correlated_tests.add(tester)
            if tester not in visited:
                visited.add(tester)
                impacted.append(tester)

    refs: list[str] = []
    for nid in [node_id] + sorted(impacted):
        ref = nodes[nid].get('ref')
        if _is_nonempty_str(ref) and ref not in refs:
            refs.append(ref)

    return {
        'status': 'VERIFIED',
        'nodeId': node_id,
        'impactedNodes': sorted(impacted),
        'correlatedTests': sorted(correlated_tests),
        'refs': refs,
    }


def trace_field(doc: dict[str, Any], node_id: str, field_name: str) -> dict[str, Any]:
    """Trace upstream and downstream field correlation lineage in O(F) with strict validation."""
    val = validate_correlation_graph(doc)
    if val['status'] != 'VERIFIED':
        return {'status': 'BLOCKED', 'reason': 'INVALID_GRAPH', 'problems': val['problems']}
    if not _is_nonempty_str(node_id) or not _is_nonempty_str(field_name):
        return {'status': 'BLOCKED', 'reason': 'INVALID_FIELD_QUERY'}

    nodes = {n['id']: n for n in doc['nodes']}
    if node_id not in nodes:
        return {'status': 'BLOCKED', 'reason': f'NODE_NOT_FOUND:{node_id}'}
    n_fields = nodes[node_id].get('fields')
    if isinstance(n_fields, dict) and field_name not in n_fields:
        return {'status': 'BLOCKED', 'reason': f'FIELD_NOT_FOUND:{node_id}.{field_name}'}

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
                nk = next_key(fm)
                if nk in seen:
                    continue
                seen.add(nk)
                out.append({
                    'id': fm.get('id'),
                    'from': f"{fm['sourceNode']}.{fm['sourceField']}",
                    'to': f"{fm['targetNode']}.{fm['targetField']}",
                    'sourceType': fm['sourceType'],
                    'targetType': fm['targetType'],
                    'transform': fm.get('transform'),
                })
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


def build_from_impact_and_tests(
    impact_edges: list[list[str]] | list[tuple[str, str]],
    *,
    test_graph: dict[str, Any] | None = None,
    root_domain: str = 'dom:codebase',
) -> dict[str, Any]:
    """Bridge impact_graph.py edges + optional test_map.py graph into teseo-correlation-graph-v1."""
    if not _is_nonempty_str(root_domain):
        raise CorrelationError('INVALID_ROOT_DOMAIN')
    nodes_map: dict[str, dict[str, Any]] = {
        root_domain: {'id': root_domain, 'kind': 'domain'},
    }
    edges: list[dict[str, str]] = []
    seen_edges: set[tuple[str, str, str]] = set()

    def _add_node(nid: str, kind: str, ref: str | None = None) -> None:
        if nid not in nodes_map:
            node = {'id': nid, 'kind': kind}
            if ref:
                node['ref'] = ref
            nodes_map[nid] = node
            if nid != root_domain:
                ekey = (root_domain, nid, 'OWNS')
                if ekey not in seen_edges:
                    seen_edges.add(ekey)
                    edges.append({'from': root_domain, 'to': nid, 'relation': 'OWNS'})

    def _add_edge(u: str, v: str, rel: str) -> None:
        ekey = (u, v, rel)
        if ekey not in seen_edges:
            seen_edges.add(ekey)
            edges.append({'from': u, 'to': v, 'relation': rel})

    if not isinstance(impact_edges, list):
        raise CorrelationError('INVALID_IMPACT_EDGES')
    for pair in impact_edges:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise CorrelationError('INVALID_IMPACT_EDGE_PAIR')
        u, v = pair[0], pair[1]
        if not _is_nonempty_str(u) or not _is_nonempty_str(v):
            raise CorrelationError('INVALID_IMPACT_EDGE_ENDPOINT')
        u_id = f'file:{u}'
        v_id = f'file:{v}'
        _add_node(u_id, 'file', ref=u)
        _add_node(v_id, 'file', ref=v)
        _add_edge(u_id, v_id, 'IMPORTS')

    if test_graph is not None:
        if not isinstance(test_graph, dict) or not isinstance(test_graph.get('tests'), list):
            raise CorrelationError('INVALID_TEST_GRAPH')
        for t in test_graph['tests']:
            if not isinstance(t, dict) or not _is_nonempty_str(t.get('id')):
                continue
            tid = f"test:{t['id']}"
            _add_node(tid, 'test', ref=t.get('target') if _is_nonempty_str(t.get('target')) else None)
            covers = t.get('covers', [])
            if isinstance(covers, list):
                for cov in covers:
                    if _is_nonempty_str(cov) and '*' not in cov:
                        fid = f'file:{cov}'
                        _add_node(fid, 'file', ref=cov)
                        _add_edge(tid, fid, 'TESTS')

    return {
        'version': CORRELATION_VERSION,
        'nodes': list(nodes_map.values()),
        'edges': edges,
        'fieldMappings': [],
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

    p_fi = sub.add_parser('from-impact', help='build and validate a correlation graph from impact edges and optional test_map')
    p_fi.add_argument('--edges-json', required=True, type=Path, help='JSON with "edges": [[importer, imported], ...]')
    p_fi.add_argument('--test-map', type=Path, help='optional teseo-test-graph-v1 JSON to link TESTS edges')
    p_fi.add_argument('--root-domain', default='dom:codebase')

    a = ap.parse_args(argv)
    if a.cmd == 'from-impact':
        try:
            edge_doc = _strict_json_loads(a.edges_json.read_text(encoding='utf-8-sig'))
            tg_doc = _strict_json_loads(a.test_map.read_text(encoding='utf-8-sig')) if a.test_map else None
            built = build_from_impact_and_tests(
                edge_doc.get('edges', []) if isinstance(edge_doc, dict) else [],
                test_graph=tg_doc,
                root_domain=a.root_domain,
            )
            val = validate_correlation_graph(built)
            out = {'status': val['status'], 'validation': val, 'graph': built}
        except (OSError, ValueError, CorrelationError) as exc:
            print(json.dumps({'status': 'BLOCKED', 'reason': f'FROM_IMPACT_ERROR:{exc}'}, ensure_ascii=False))
            return 2
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out['status'] == 'VERIFIED' else 2

    try:
        doc = _strict_json_loads(a.graph.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError, CorrelationError) as exc:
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
