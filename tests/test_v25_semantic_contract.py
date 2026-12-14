#!/usr/bin/env python3
"""Tests for Teseo semantic contract, single-source vocabulary, exit codes & zero internal import cycles."""
from __future__ import annotations
import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import saga_runner as sr  # noqa: E402
import sdlc_audit as sd  # noqa: E402
import security_slo_audit as ssa  # noqa: E402
import teseo as teseo_cli  # noqa: E402
import teseo_state as ts  # noqa: E402
import teseo_vocab as vocab  # noqa: E402


class SemanticContractTests(unittest.TestCase):
    def test_zero_circular_imports_across_all_teseo_scripts(self):
        scripts_dir = ROOT / 'scripts'
        mods = {p.stem: p for p in scripts_dir.glob('*.py')}
        graph = {m: set() for m in mods}
        for m, p in mods.items():
            tree = ast.parse(p.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        top = a.name.split('.')[0]
                        if top in mods and top != m:
                            graph[m].add(top)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split('.')[0]
                    if top in mods and top != m:
                        graph[m].add(top)
        state = {}
        cycles = []
        def dfs(u, path):
            state[u] = 1
            for v in sorted(graph[u]):
                if state.get(v) == 1:
                    cycles.append(path[path.index(v):] + [v])
                elif state.get(v, 0) == 0:
                    dfs(v, path + [v])
            state[u] = 2
        for m in sorted(mods):
            if state.get(m, 0) == 0:
                dfs(m, [m])
        self.assertEqual(cycles, [], f'Circular imports detected: {cycles}')

    def test_custody_level_and_schemas_aligned_between_teseo_and_sdlc(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / 'a.py').write_text('x = 1\n', encoding='utf-8')
            doc_res = teseo_cli.run_doctor(t)
            sd_res = sd.audit_sdlc(project_root=t)
            self.assertIn(doc_res['custodyLevel'], vocab.CUSTODY_LEVELS)
            self.assertIn(sd_res['custodyLevel'], vocab.CUSTODY_LEVELS)
            self.assertEqual(doc_res['custodyLevel'], sd_res['custodyLevel'])

        r = subprocess.run([sys.executable, str(ROOT / 'scripts' / 'teseo.py'), 'schemas'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertEqual(data['schemas']['branch_lifecycle'], 'teseo-branch-lifecycle-v1')
        self.assertEqual(data['schemas']['checkpoint'], 'teseo-checkpoint-v1')
        self.assertEqual(data['exitCodes'], {'ok': 0, 'degraded': 1, 'blocked': 2})

    def test_schema_version_rejection_and_blocked_exit_code_in_memory_read(self):
        # Reject unknown schema versions in slo_spec and saga_plan
        bad_slo = ssa.evaluate_slo_budgets({'version': 'teseo-slo-spec-v99', 'budgets': {}, 'observed': {}})
        self.assertEqual(bad_slo['status'], 'BLOCKED')
        self.assertTrue(any('UNSUPPORTED_SCHEMA_VERSION' in p for p in bad_slo['problems']))

        with self.assertRaises(sr.SagaError) as sctx:
            sr.run_declarative_plan({'version': 'teseo-saga-plan-v99', 'steps': [{'id': 's1'}]})
        self.assertIn('UNSUPPORTED_SCHEMA_VERSION', str(sctx.exception))

        # teseo_state.py memory-read returns exit code 2 when NOTES.jsonl is tampered (BLOCKED)
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            wt = t / 'wt'; wt.mkdir()
            st = t / 'state'; st.mkdir()
            ts.init_run(st, 'RUN-SEM', str(wt), 'a' * 40)
            ts.record_domain_memory(st, 'backend', 'r1', 'a.py', 'ok')
            with (st / 'memory' / 'backend' / 'NOTES.jsonl').open('ab') as f:
                f.write(b'{"domain":"backend","refId":"bad","file":"a.py","summary":"x","sha256":"deadbeef"}\n')
            r = subprocess.run(
                [sys.executable, str(ROOT / 'scripts' / 'teseo_state.py'),
                 'memory-read', '--state-dir', str(st), '--domain', 'backend'],
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 2)
            self.assertEqual(json.loads(r.stdout)['status'], 'BLOCKED')

    def test_repo_flag_alias_works_across_auditors(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / 'ok.py').write_text('x = 1\n', encoding='utf-8')
            for sub in ('security', 'extract'):
                r = subprocess.run(
                    [sys.executable, str(ROOT / 'scripts' / 'teseo.py'), sub, '--repo', str(t)],
                    capture_output=True, text=True,
                )
                self.assertIn(r.returncode, (0, 1), r.stderr)


if __name__ == '__main__':
    unittest.main()
