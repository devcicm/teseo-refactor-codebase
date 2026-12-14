#!/usr/bin/env python3
"""Tests for scripts/correlation_graph.py (field correlation & graph correlation)."""
from __future__ import annotations
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import correlation_graph as cg  # noqa: E402


def _sample_graph() -> dict:
    return {
        'version': cg.CORRELATION_VERSION,
        'nodes': [
            {'id': 'dom:frontend', 'kind': 'domain'},
            {'id': 'dom:backend', 'kind': 'domain'},
            {
                'id': 'ui:checkout',
                'kind': 'component',
                'ref': 'src/ui/Checkout.tsx:12',
                'fields': {'totalAmount': 'number', 'currency': 'string'},
            },
            {
                'id': 'ep:pay',
                'kind': 'endpoint',
                'ref': 'src/api/pay.py:25',
                'fields': {'amount': 'number', 'currency': 'string'},
                'requiredFields': ['amount', 'currency'],
            },
            {
                'id': 'tbl:payments',
                'kind': 'table',
                'ref': 'db/schema.sql:40',
                'fields': {'amount_cents': 'integer', 'currency_code': 'string'},
                'requiredFields': ['amount_cents', 'currency_code'],
            },
            {
                'id': 'tst:pay',
                'kind': 'test',
                'ref': 'tests/test_pay.py:1',
            },
            {
                'id': 'svc:unrelated',
                'kind': 'service',
                'ref': 'src/other/noop.py:1',
            },
        ],
        'edges': [
            {'from': 'dom:frontend', 'to': 'ui:checkout', 'relation': 'OWNS'},
            {'from': 'dom:backend', 'to': 'ep:pay', 'relation': 'OWNS'},
            {'from': 'dom:backend', 'to': 'tbl:payments', 'relation': 'OWNS'},
            {'from': 'dom:backend', 'to': 'tst:pay', 'relation': 'OWNS'},
            {'from': 'dom:backend', 'to': 'svc:unrelated', 'relation': 'OWNS'},
            {'from': 'ui:checkout', 'to': 'ep:pay', 'relation': 'CONSUMES'},
            {'from': 'ep:pay', 'to': 'tbl:payments', 'relation': 'EXECUTES'},
            {'from': 'tst:pay', 'to': 'ep:pay', 'relation': 'TESTS'},
        ],
        'fieldMappings': [
            {
                'id': 'fm:1',
                'sourceNode': 'ui:checkout',
                'sourceField': 'totalAmount',
                'sourceType': 'number',
                'targetNode': 'ep:pay',
                'targetField': 'amount',
                'targetType': 'number',
            },
            {
                'id': 'fm:2',
                'sourceNode': 'ui:checkout',
                'sourceField': 'currency',
                'sourceType': 'string',
                'targetNode': 'ep:pay',
                'targetField': 'currency',
                'targetType': 'string',
            },
            {
                'id': 'fm:3',
                'sourceNode': 'ep:pay',
                'sourceField': 'amount',
                'sourceType': 'number',
                'targetNode': 'tbl:payments',
                'targetField': 'amount_cents',
                'targetType': 'integer',
                'transform': 'round(amount * 100)',
            },
            {
                'id': 'fm:4',
                'sourceNode': 'ep:pay',
                'sourceField': 'currency',
                'sourceType': 'string',
                'targetNode': 'tbl:payments',
                'targetField': 'currency_code',
                'targetType': 'string',
            },
        ],
    }


class CorrelationGraphTests(unittest.TestCase):
    def test_valid_graph_impact_scoping_and_field_lineage(self):
        doc = _sample_graph()
        val = cg.validate_correlation_graph(doc)
        self.assertEqual(val['status'], 'VERIFIED')
        self.assertEqual(val['counts'], {'nodes': 7, 'edges': 8, 'fieldMappings': 4})

        # Impact from ep:pay reaches ui:checkout, tbl:payments and tst:pay, but NOT svc:unrelated
        imp = cg.query_impact(doc, 'ep:pay')
        self.assertEqual(imp['status'], 'VERIFIED')
        self.assertIn('ui:checkout', imp['impactedNodes'])
        self.assertIn('tbl:payments', imp['impactedNodes'])
        self.assertIn('tst:pay', imp['correlatedTests'])
        self.assertNotIn('svc:unrelated', imp['impactedNodes'])

        # Trace field lineage from middle node (ep:pay.amount) both upstream and downstream
        tr = cg.trace_field(doc, 'ep:pay', 'amount')
        self.assertEqual(tr['status'], 'VERIFIED')
        self.assertEqual(len(tr['upstream']), 1)
        self.assertEqual(tr['upstream'][0]['from'], 'ui:checkout.totalAmount')
        self.assertEqual(len(tr['downstream']), 1)
        self.assertEqual(tr['downstream'][0]['to'], 'tbl:payments.amount_cents')
        self.assertEqual(tr['downstream'][0]['transform'], 'round(amount * 100)')

    def test_blocks_graph_invariant_and_field_correlation_violations(self):
        # 1. Field type mismatch without transform + unlinked correlation + missing required field
        doc = _sample_graph()
        doc['fieldMappings'][2].pop('transform')  # number -> integer without transform
        doc['fieldMappings'].append({
            'id': 'fm:unlinked',
            'sourceNode': 'svc:unrelated',
            'sourceField': 'x',
            'sourceType': 'string',
            'targetNode': 'ep:pay',
            'targetField': 'unknownField',
            'targetType': 'string',
        })
        doc['nodes'][4]['requiredFields'].append('audit_id')
        res = cg.validate_correlation_graph(doc)
        self.assertEqual(res['status'], 'BLOCKED')
        joined = ' '.join(res['problems'])
        self.assertIn('FIELD_TYPE_MISMATCH', joined)
        self.assertIn('UNLINKED_FIELD_CORRELATION', joined)
        self.assertIn('UNKNOWN_TARGET_FIELD', joined)
        self.assertIn('UNMAPPED_REQUIRED_FIELD:tbl:payments.audit_id', joined)

        # 2. OWNS cycle + orphan + dangling edge
        cyc = {
            'version': cg.CORRELATION_VERSION,
            'nodes': [
                {'id': 'a', 'kind': 'service'},
                {'id': 'b', 'kind': 'service'},
                {'id': 'orphan', 'kind': 'component'},
            ],
            'edges': [
                {'from': 'a', 'to': 'b', 'relation': 'OWNS'},
                {'from': 'b', 'to': 'a', 'relation': 'OWNS'},
                {'from': 'a', 'to': 'ghost', 'relation': 'IMPORTS'},
            ],
        }
        res_cyc = cg.validate_correlation_graph(cyc)
        self.assertEqual(res_cyc['status'], 'BLOCKED')
        jc = ' '.join(res_cyc['problems'])
        self.assertIn('OWNS_CYCLE', jc)
        self.assertIn('ORPHAN_NODE:orphan', jc)
        self.assertIn('DANGLING_EDGE', jc)

        # 3. Sanity filter: unhashable dict/list fields do not crash with TypeError
        bad_types = {
            'version': cg.CORRELATION_VERSION,
            'nodes': [{'id': {'bad': 1}, 'kind': ['service']}],
            'edges': [{'from': ['a'], 'to': {'b': 2}, 'relation': {'OWNS': True}}],
            'fieldMappings': [{'id': ['fm'], 'sourceNode': {'a': 1}, 'sourceField': 1, 'targetNode': 'b', 'targetField': 'c'}],
        }
        res_bad = cg.validate_correlation_graph(bad_types)
        self.assertEqual(res_bad['status'], 'BLOCKED')

    def test_cli_validate_impact_and_trace_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            gpath = Path(tmp) / 'graph.json'
            gpath.write_text(json.dumps(_sample_graph()), encoding='utf-8')
            script = ROOT / 'scripts' / 'correlation_graph.py'

            r1 = subprocess.run([sys.executable, str(script), 'validate', '--graph', str(gpath)], capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0)
            self.assertEqual(json.loads(r1.stdout)['status'], 'VERIFIED')

            r2 = subprocess.run([sys.executable, str(script), 'trace-field', '--graph', str(gpath), '--node', 'ui:checkout', '--field', 'totalAmount'], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0)
            out2 = json.loads(r2.stdout)
            self.assertEqual(len(out2['downstream']), 2)

    def test_refutation_circular_dependencies_directed_impact_and_strict_trace(self):
        # 1. Circular dependencies in IMPORTS, CONSUMES, EXECUTES, self-loop & fieldMappings are BLOCKED
        cyc_doc = {
            'version': cg.CORRELATION_VERSION,
            'nodes': [
                {'id': 'dom:core', 'kind': 'domain'},
                {'id': 'svc:a', 'kind': 'service'},
                {'id': 'svc:b', 'kind': 'service'},
            ],
            'edges': [
                {'from': 'dom:core', 'to': 'svc:a', 'relation': 'OWNS'},
                {'from': 'dom:core', 'to': 'svc:b', 'relation': 'OWNS'},
                {'from': 'svc:a', 'to': 'svc:b', 'relation': 'IMPORTS'},
                {'from': 'svc:b', 'to': 'svc:a', 'relation': 'IMPORTS'},
                {'from': 'svc:a', 'to': 'svc:a', 'relation': 'EXECUTES'},
            ],
            'fieldMappings': [
                {'id': 'fm:1', 'sourceNode': 'svc:a', 'sourceField': 'x', 'sourceType': 'string', 'targetNode': 'svc:b', 'targetField': 'y', 'targetType': 'string'},
                {'id': 'fm:2', 'sourceNode': 'svc:b', 'sourceField': 'y', 'sourceType': 'string', 'targetNode': 'svc:a', 'targetField': 'x', 'targetType': 'string'},
                {'id': 'fm:self', 'sourceNode': 'svc:a', 'sourceField': 'z', 'sourceType': 'string', 'targetNode': 'svc:a', 'targetField': 'z', 'targetType': 'string'},
            ],
        }
        res = cg.validate_correlation_graph(cyc_doc)
        self.assertEqual(res['status'], 'BLOCKED')
        joined = ' '.join(res['problems'])
        self.assertIn('CIRCULAR_DEPENDENCY:IMPORTS', joined)
        self.assertIn('SELF_LOOP_EDGE', joined)
        self.assertIn('FIELD_MAPPING_CYCLE', joined)
        self.assertIn('SELF_FIELD_MAPPING', joined)

        # 2. Directed query_impact does NOT bounce from ui:page1 through ep:shared to sibling ui:page2
        doc = _sample_graph()
        doc['nodes'].append({'id': 'ui:page2', 'kind': 'component', 'ref': 'src/ui/Page2.tsx:1'})
        doc['edges'].append({'from': 'dom:frontend', 'to': 'ui:page2', 'relation': 'OWNS'})
        doc['edges'].append({'from': 'ui:page2', 'to': 'ep:pay', 'relation': 'CONSUMES'})
        imp_leaf = cg.query_impact(doc, 'ui:checkout')
        self.assertEqual(imp_leaf['status'], 'VERIFIED')
        self.assertNotIn('ui:page2', imp_leaf['impactedNodes'])

        # 3. trace_field blocks on unknown node or unknown field
        self.assertEqual(cg.trace_field(doc, 'ghost:node', 'x')['status'], 'BLOCKED')
        self.assertEqual(cg.trace_field(doc, 'ep:pay', 'no_such_field')['status'], 'BLOCKED')

    def test_synergy_bridges_impact_testmap_clientcalls_saga_and_mirror(self):
        import contract_extract as ce
        import saga_runner as sr
        import teseo_state as ts

        # 1. Bridge impact_graph edges + test_map -> correlation_graph -> directed impact
        tg = {
            'version': 'teseo-test-graph-v1',
            'tests': [
                {'id': 't_pay', 'domain': 'backend', 'component': 'pay', 'serviceId': 's1', 'target': 'tests/test_pay.py', 'covers': ['src/pay.py']},
            ],
        }
        built = cg.build_from_impact_and_tests([['src/app.py', 'src/pay.py']], test_graph=tg)
        self.assertEqual(cg.validate_correlation_graph(built)['status'], 'VERIFIED')
        imp = cg.query_impact(built, 'file:src/pay.py')
        self.assertEqual(imp['status'], 'VERIFIED')
        self.assertIn('file:src/app.py', imp['impactedNodes'])
        self.assertIn('test:t_pay', imp['correlatedTests'])

        # 2. contract_extract reconciles undeclared clientCalls
        ext = {
            'filesScanned': 1,
            'routes': [{'method': 'GET', 'path': '/ok', 'file': 'a.py', 'line': 1}],
            'forms': [],
            'clientCalls': [{'method': 'POST', 'path': '/undeclared', 'file': 'ui.js', 'line': 5}],
            'parseErrors': [],
        }
        contract = {
            'version': 'teseo-service-contract-v1',
            'producers': [{'id': 'p1', 'method': 'GET', 'path': '/ok'}],
            'consumers': [],
        }
        rec = ce.reconcile_with_contract(ext, contract, strict_undeclared=True)
        self.assertEqual(rec['status'], 'BLOCKED')
        self.assertTrue(any('CLIENT_CALL_UNDECLARED_IN_CONTRACT' in p for p in rec['problems']))

        # 3. SAGA persists result to stateDir/memory/saga/NOTES.jsonl and sync_mirror mirrors memory/
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            wt = t / 'wt'; wt.mkdir()
            st = t / 'state'; st.mkdir()
            mir = t / 'mirror'
            ts.init_run(st, 'RUN-SYN', str(wt), 'a' * 40)
            s_res = sr.run_saga(
                [sr.SagaStep('s1', lambda c: None, lambda c: None)],
                state_dir=st, span_id='saga-syn-1',
            )
            self.assertEqual(s_res['status'], 'VERIFIED')
            mem = ts.read_domain_memory(st, 'saga')
            self.assertEqual(mem['status'], 'VERIFIED')
            self.assertEqual(mem['totalEntries'], 1)
            sync_out = ts.sync_mirror(st, mir)
            self.assertEqual(sync_out['status'], 'SYNCED')
            self.assertTrue((mir / 'memory' / 'saga' / 'NOTES.jsonl').is_file())


if __name__ == '__main__':
    unittest.main()
