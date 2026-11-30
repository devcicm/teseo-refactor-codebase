"""Integration order for branches refactored in parallel, on disposable repositories."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import git_guard  # noqa: E402,F401  (locates the trusted git binary)
import integration_order  # noqa: E402
from git_guard import Blocked  # noqa: E402

GIT = git_guard.TRUSTED_GIT
SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
BASE_FILES = {
    'kernel/core.py': 'def serve():\n    return 1\n',
    'lib/legacy.py': 'def parse_legacy(text):\n    return text\n',
    'app/caller.py': 'x = 1\n',
    'periphery/p1.txt': 'one\n',
    'periphery/p2.txt': 'two\n',
}
BRANCHES = ['feat/kernel', 'feat/p1', 'feat/p2', 'feat/caller', 'feat/remove', 'feat/use']
EDITS = {
    'feat/kernel': {'kernel/core.py': 'def serve():\n    return 2\n', 'app/caller.py': 'x = 2\n'},
    'feat/p1': {'periphery/p1.txt': 'uno\n'},
    'feat/p2': {'periphery/p2.txt': 'dos\n'},
    'feat/caller': {'app/caller.py': 'x = 3\n'},            # same line as feat/kernel
    'feat/remove': {'lib/legacy.py': ''},                    # parse_legacy disappears
    'feat/use': {'app/new.py': 'from lib.legacy import parse_legacy\n'},  # and is used again
}
# A program with real imports: what (almost) every entry module imports is its kernel.
KERNEL_APP = {
    'main.py': 'import kernel\nimport ui\n\n\nif __name__ == "__main__":\n    kernel.run()\n',
    'cli.py': 'from kernel import run\nimport lib.io\n\n\nif __name__ == "__main__":\n    run()\n',
    'kernel/__init__.py': 'from .engine import run\nfrom .config import load\n',
    'kernel/engine.py': 'from .config import load\n\n\ndef run():\n    return load()\n',
    'kernel/config.py': 'import os\n\n\ndef load():\n    return os.environ.get("X")\n',
    'ui/__init__.py': 'from . import window\n',
    'ui/window.py': 'import kernel\n',
    'lib/__init__.py': '',
    'lib/io.py': 'def read():\n    return 1\n',
}
KERNEL_BRANCHES = {
    'feat/kernel-edit': {'kernel/engine.py': 'from .config import load\n\n\ndef run():\n    return load() or 1\n'},
    'feat/breaks': {'kernel/config.py': None},               # the file disappears: the imports break
    'feat/ui': {'ui/window.py': 'import kernel\n\n\nx = 1\n'},
    'feat/rename-sym': {'kernel/engine.py': 'from .config import load\n\n\ndef start():\n    return load()\n',
                        'kernel/__init__.py': 'from .engine import start\nfrom .config import load\n'},
}


def g(repo, *args):
    return subprocess.run([GIT, '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(GIT, 'needs /usr/bin/git')
class IntegrationOrder(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'repo'
        self.repo.mkdir()
        g(self.repo, 'init', '-q')
        g(self.repo, 'config', 'user.email', 'test@example.invalid')
        g(self.repo, 'config', 'user.name', 'Fixture')
        for path, text in BASE_FILES.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text)
        g(self.repo, 'add', '.')
        g(self.repo, 'commit', '-qm', 'baseline')
        self.base = g(self.repo, 'rev-parse', 'HEAD')
        for branch in BRANCHES:
            g(self.repo, 'checkout', '-q', '-b', branch)      # from the baseline, every time
            for path, text in EDITS[branch].items():
                (self.repo / path).write_text(text)
            g(self.repo, 'add', '-A')
            g(self.repo, 'commit', '-qm', branch)
            g(self.repo, 'checkout', '-q', '--detach', self.base)
        g(self.repo, 'checkout', '-q', '--detach', self.base)

    def objects(self):
        return g(self.repo, 'count-objects', '-v')

    def test_core_goes_first_and_independent_branches_share_a_batch(self):
        plan = integration_order.plan(self.repo, self.base, BRANCHES, ['kernel/**'])
        self.assertEqual(plan['status'], 'PROPOSAL')
        self.assertEqual(plan['order'], ['feat/kernel', 'feat/p1', 'feat/p2', 'feat/caller', 'feat/remove', 'feat/use'])
        self.assertEqual(plan['batches'], [['feat/kernel'], ['feat/p1', 'feat/p2'], ['feat/caller'],
                                           ['feat/remove'], ['feat/use']])
        self.assertEqual(plan['core']['feat/kernel'], ['kernel/core.py'])
        self.assertEqual(plan['core']['feat/p1'], [])
        relations = {(r['a'], r['b']): r for r in plan['relations']}
        self.assertEqual(relations[('feat/kernel', 'feat/caller')]['overlap'], ['app/caller.py'])
        self.assertEqual(relations[('feat/remove', 'feat/use')]['b_starts_using_what_a_removes'], ['parse_legacy'])
        self.assertTrue(plan['reasons']['feat/kernel'][0].startswith('declared core: kernel/core.py'))
        self.assertIn('overlaps with feat/kernel', plan['reasons']['feat/caller'])
        self.assertTrue(any('compile will tell' in note for note in plan['reasons']['feat/use']))
        self.assertEqual(plan['reasons']['feat/p1'], ['independent of every other branch'])

    def test_core_is_only_what_is_declared(self):
        plan = integration_order.plan(self.repo, self.base, BRANCHES)
        self.assertEqual({b: plan['core'][b] for b in BRANCHES}, {b: [] for b in BRANCHES})
        # Nothing is inferred: with no declared core the order follows coupling and name.
        self.assertEqual(plan['order'], ['feat/p1', 'feat/p2', 'feat/caller', 'feat/kernel', 'feat/remove', 'feat/use'])

    def test_declared_constraints_reorder_and_cycles_are_rejected(self):
        plan = integration_order.plan(self.repo, self.base, BRANCHES, ['kernel/**'], [('feat/p2', 'feat/p1')])
        self.assertEqual(plan['order'][:3], ['feat/kernel', 'feat/p2', 'feat/p1'])
        self.assertEqual(plan['batches'][1:3], [['feat/p2'], ['feat/p1']])  # a declared order keeps them apart
        self.assertIn('declared after feat/p2', plan['reasons']['feat/p1'])
        with self.assertRaisesRegex(Blocked, 'DEPENDENCY_CYCLE'):
            integration_order.plan(self.repo, self.base, BRANCHES, [], [('feat/p1', 'feat/p2'), ('feat/p2', 'feat/p1')])
        with self.assertRaisesRegex(Blocked, 'BEFORE_REFERENCES_UNKNOWN_BRANCH'):
            integration_order.plan(self.repo, self.base, BRANCHES, [], [('feat/p1', 'feat/nope')])
        with self.assertRaisesRegex(Blocked, 'BRANCHES_MISSING_OR_REPEATED'):
            integration_order.plan(self.repo, self.base, ['feat/p1', 'feat/p1'])

    def test_simulation_names_the_conflicting_branch_and_writes_nothing(self):
        before = self.objects()
        plan = integration_order.plan(self.repo, self.base, BRANCHES, ['kernel/**'])
        self.assertEqual(self.objects(), before)  # simulated merges never reach the repository
        if plan['simulation']['status'] != 'SIMULATED':
            self.skipTest(plan['simulation']['reason'])
        steps = {step['branch']: step for step in plan['simulation']['steps']}
        self.assertTrue(steps['feat/kernel']['clean'])
        self.assertEqual((steps['feat/caller']['clean'], steps['feat/caller']['conflicts']),
                         (False, ['app/caller.py']))
        self.assertTrue(steps['feat/use']['clean'])  # textually fine: only the compile of the gate can catch it
        self.assertFalse(plan['simulation']['clean'])

    def test_cli_answers_with_a_proposal_or_a_blocked_reason(self):
        command = [sys.executable, str(SCRIPTS / 'integration_order.py'), '--repo', str(self.repo),
                   '--baseline', self.base, '--branches', ','.join(BRANCHES)]
        core_file = Path(self.temp.name) / 'core.txt'
        core_file.write_text('# kernel and cores of the agents\nkernel/**\n', encoding='utf-8')
        process = subprocess.run(command + ['--core-paths', str(core_file)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(json.loads(process.stdout)['order'][0], 'feat/kernel')
        process = subprocess.run(command + ['--branches', 'feat/nope'], capture_output=True, text=True)
        self.assertEqual(process.returncode, 2)
        self.assertEqual(json.loads(process.stdout)['status'], 'BLOCKED')


@unittest.skipUnless(GIT, 'needs /usr/bin/git')
class KernelDerived(unittest.TestCase):
    """The kernel comes from the code's own imports: no directories are declared."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'repo'
        self.repo.mkdir()
        g(self.repo, 'init', '-q')
        g(self.repo, 'config', 'user.email', 'test@example.invalid')
        g(self.repo, 'config', 'user.name', 'Fixture')
        for path, text in KERNEL_APP.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text)
        g(self.repo, 'add', '.')
        g(self.repo, 'commit', '-qm', 'baseline')
        self.base = g(self.repo, 'rev-parse', 'HEAD')
        for branch, edits in KERNEL_BRANCHES.items():
            g(self.repo, 'checkout', '-q', '-b', branch)
            for path, text in edits.items():
                if text is None:
                    (self.repo / path).unlink()
                else:
                    (self.repo / path).write_text(text)
            g(self.repo, 'add', '-A')
            g(self.repo, 'commit', '-qm', branch)
            g(self.repo, 'checkout', '-q', '--detach', self.base)
        g(self.repo, 'checkout', '-q', '--detach', self.base)

    def test_kernel_is_derived_and_a_kernel_change_goes_first(self):
        plan = integration_order.plan(self.repo, self.base, KERNEL_BRANCHES)
        self.assertEqual(plan['kernel']['status'], 'DERIVED')
        self.assertEqual([k['module'] for k in plan['kernel']['kernel']],
                         ['kernel/__init__.py', 'kernel/config.py', 'kernel/engine.py'])
        self.assertEqual(plan['kernel']['entrypoints'][0]['file'], 'cli.py')
        self.assertEqual(plan['kernel']['entrypoints'][1]['file'], 'main.py')
        kernel_edit = plan['impact']['feat/kernel-edit']
        self.assertEqual((kernel_edit['criticality'], kernel_edit['kernel_files']), ('KERNEL', ['kernel/engine.py']))
        self.assertEqual(kernel_edit['span']['entrypoints'], 2)
        self.assertIn('KERNEL: kernel/engine.py reached by 2 of 2 entry modules', plan['reasons']['feat/kernel-edit'])
        # All kernel-touching branches are critical; ties order by name.
        self.assertEqual(plan['order'][:3], ['feat/breaks', 'feat/kernel-edit', 'feat/rename-sym'])
        self.assertEqual(plan['batches'][0], ['feat/breaks'])
        self.assertEqual(plan['batches'][1], ['feat/kernel-edit'])
        self.assertEqual(plan['batches'][2], ['feat/rename-sym'])

    def test_a_renamed_symbol_is_a_reference_break(self):
        # The module still resolves, but cli.py imports a name the branch no longer
        # exports: caught before the compiler, as a candidate.
        plan = integration_order.plan(self.repo, self.base, KERNEL_BRANCHES)
        renamed = plan['impact']['feat/rename-sym']
        self.assertEqual(renamed['criticality'], 'BREAKS_REFERENCE')
        self.assertTrue(renamed['symbol_checks'])
        self.assertEqual(renamed['broken_references'],
                         [{'module': 'kernel/__init__.py', 'symbol': 'run', 'consumers': ['cli.py']}])
        self.assertFalse(renamed['unusable'])  # the imports still resolve: nothing stops loading
        self.assertTrue(any('compile will tell' in note for note in plan['reasons']['feat/rename-sym']))

    def test_a_branch_that_breaks_a_kernel_import_leaves_the_program_unusable(self):
        plan = integration_order.plan(self.repo, self.base, KERNEL_BRANCHES)
        broken = plan['impact']['feat/breaks']
        self.assertEqual(broken['criticality'], 'BREAKS_IMPORT')
        self.assertEqual(broken['unusable'], True)  # both entry modules stop loading
        self.assertEqual(broken['stops_loading'], ['cli.py', 'main.py'])
        self.assertEqual([(b['importer'], b['spec']) for b in broken['broken_imports']],
                         [('kernel/__init__.py', '.config'), ('kernel/engine.py', '.config')])
        self.assertTrue(broken['trace'])  # the import chain that reached the broken file
        self.assertIn('every entry module stops loading: the program would be unusable',
                      plan['reasons']['feat/breaks'])
        ui = plan['impact']['feat/ui']
        self.assertEqual((ui['criticality'], ui['span']['entrypoints'], ui['span']['of']), ('SHARED', 1, 2))
        self.assertEqual(ui['trace'][0]['chain'], ['main.py', 'ui/__init__.py', 'ui/window.py'])
        self.assertEqual(plan['batches'],
                         [['feat/breaks'], ['feat/kernel-edit'], ['feat/rename-sym'], ['feat/ui']])

    def test_declared_core_paths_add_to_the_derived_kernel(self):
        core_file = Path(self.temp.name) / 'core.txt'
        core_file.write_text('ui/**\n', encoding='utf-8')
        process = subprocess.run([sys.executable, str(SCRIPTS / 'integration_order.py'), '--repo', str(self.repo),
                                  '--baseline', self.base, '--branches', ','.join(KERNEL_BRANCHES),
                                  '--core-paths', str(core_file)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        plan = json.loads(process.stdout)
        self.assertEqual(plan['impact']['feat/ui']['kernel_files'], ['ui/window.py'])  # declared, not derived
        # Now feat/ui is critical too. Ties break by coupling: feat/ui touches no
        # file another branch touches, so it goes before the kernel-edit/rename
        # pair that both change kernel/engine.py. Every kernel-touching branch
        # still integrates first and alone.
        self.assertEqual(plan['order'], ['feat/breaks', 'feat/ui', 'feat/kernel-edit', 'feat/rename-sym'])
        self.assertEqual(plan['batches'], [['feat/breaks'], ['feat/ui'], ['feat/kernel-edit'], ['feat/rename-sym']])
        self.assertIn('declared core: ui/window.py', plan['reasons']['feat/ui'])

    def test_an_external_graph_replaces_the_import_scan(self):
        graph_file = Path(self.temp.name) / 'graph.json'
        graph_file.write_text(json.dumps({'edges': [['cli.py', 'kernel/__init__.py'], ['main.py', 'kernel/__init__.py'],
                                                    ['kernel/__init__.py', 'kernel/engine.py'],
                                                    ['kernel/engine.py', 'kernel/config.py']],
                                          'entrypoints': ['cli.py', 'main.py']}), encoding='utf-8')
        process = subprocess.run([sys.executable, str(SCRIPTS / 'integration_order.py'), '--repo', str(self.repo),
                                  '--baseline', self.base, '--branches', ','.join(KERNEL_BRANCHES),
                                  '--graph', str(graph_file)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        plan = json.loads(process.stdout)
        self.assertEqual(plan['kernel']['source'], 'external graph')
        self.assertEqual([k['module'] for k in plan['kernel']['kernel']],
                         ['kernel/__init__.py', 'kernel/config.py', 'kernel/engine.py'])

    def code_graph_json(self):
        """What analyze.mjs would write for KERNEL_APP: any language, same shape."""
        return {'nodes': [{'id': f, 'kind': 'file', 'isTest': False} for f in KERNEL_APP],
                'edges': [{'source': s, 'target': t, 'kind': 'using', 'specs': [t], 'lines': [1]} for s, t in
                          (('main.py', 'kernel/__init__.py'), ('main.py', 'ui/__init__.py'),
                           ('cli.py', 'kernel/__init__.py'), ('cli.py', 'lib/__init__.py'),
                           ('kernel/__init__.py', 'kernel/engine.py'), ('kernel/__init__.py', 'kernel/config.py'),
                           ('kernel/engine.py', 'kernel/config.py'), ('ui/__init__.py', 'ui/window.py'),
                           ('lib/__init__.py', 'lib/io.py'))]}

    def test_a_code_graph_json_derives_the_kernel_for_any_language(self):
        graph_file = Path(self.temp.name) / 'cg.json'
        graph_file.write_text(json.dumps(self.code_graph_json()), encoding='utf-8')
        process = subprocess.run([sys.executable, str(SCRIPTS / 'integration_order.py'), '--repo', str(self.repo),
                                  '--baseline', self.base, '--branches', ','.join(KERNEL_BRANCHES),
                                  '--code-graph', str(graph_file)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        plan = json.loads(process.stdout)
        self.assertEqual(plan['kernel']['source'], 'code-graph graph.json (baseline only)')
        self.assertEqual([k['module'] for k in plan['kernel']['kernel']],
                         ['kernel/__init__.py', 'kernel/config.py', 'kernel/engine.py'])
        # Without the tip graphs nothing is called broken: it is said, not assumed.
        self.assertIsNone(plan['impact']['feat/breaks']['broken_imports'])
        self.assertIsNone(plan['impact']['feat/breaks']['unusable'])
        self.assertEqual(plan['impact']['feat/breaks']['criticality'], 'KERNEL')
        self.assertEqual(plan['kernel']['resolution']['resolved'], 9)

    def test_graph_sources_are_mutually_exclusive(self):
        graph_file = Path(self.temp.name) / 'cg.json'
        graph_file.write_text(json.dumps({'edges': [['cli.py', 'kernel/__init__.py']]}), encoding='utf-8')
        process = subprocess.run([sys.executable, str(SCRIPTS / 'integration_order.py'), '--repo', str(self.repo),
                                  '--baseline', self.base, '--branches', 'feat/ui',
                                  '--graph', str(graph_file), '--code-graph', str(graph_file)],
                                 capture_output=True, text=True)
        self.assertEqual(process.returncode, 2)
        self.assertEqual(json.loads(process.stdout)['reason'], 'ONE_GRAPH_SOURCE_AT_A_TIME')

    @unittest.skipUnless(shutil.which('node'), 'the analyzer stand-in needs node on PATH')
    def test_run_code_graph_orders_on_every_tip(self):
        # A stand-in for analyze.mjs: it ignores the directory and writes a fixed
        # graph, so what is tested is the orchestration, not the analyzer.
        analyzer = Path(self.temp.name) / 'analyze.mjs'
        analyzer.write_text(
            "import { writeFileSync } from 'node:fs';\n"
            "const args = process.argv.slice(2);\n"
            "if (!args.includes('--externals')) process.exit(3);\n"
            "const graph = " + json.dumps(self.code_graph_json()) + ";\n"
            "writeFileSync(args[args.indexOf('--out') + 1], JSON.stringify(graph));\n", encoding='utf-8')
        process = subprocess.run([sys.executable, str(SCRIPTS / 'integration_order.py'), '--repo', str(self.repo),
                                  '--baseline', self.base, '--branches', ','.join(KERNEL_BRANCHES),
                                  '--run-code-graph', str(analyzer)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        plan = json.loads(process.stdout)
        self.assertEqual(plan['kernel']['source'], 'code-graph run on the baseline and on every branch tip')
        self.assertEqual(plan['kernel']['resolution']['resolved'], 9)
        # The tip graph comes from the same stand-in: nothing resolves differently,
        # so no import is called broken even though feat/breaks deleted a file.
        self.assertEqual(plan['impact']['feat/breaks']['broken_imports'], [])
        self.assertFalse(plan['impact']['feat/breaks']['unusable'])

    def test_broken_imports_with_the_built_in_scan(self):
        process = subprocess.run([sys.executable, str(SCRIPTS / 'integration_order.py'), '--repo', str(self.repo),
                                  '--baseline', self.base, '--branches', 'feat/breaks,feat/ui'],
                                 capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        plan = json.loads(process.stdout)
        broken = plan['impact']['feat/breaks']
        self.assertEqual((broken['criticality'], broken['unusable']), ('BREAKS_IMPORT', True))
        self.assertEqual(broken['stops_loading'], ['cli.py', 'main.py'])
        self.assertEqual([(b['importer'], b['spec'], b['resolved_to']) for b in broken['broken_imports']],
                         [('kernel/__init__.py', '.config', 'kernel/config.py'),
                          ('kernel/engine.py', '.config', 'kernel/config.py')])
        self.assertEqual(plan['kernel']['source'], 'built-in scan of the baseline')


if __name__ == '__main__':
    unittest.main()
