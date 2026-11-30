"""Kernel detection and impact from a repository's own imports, on disposable trees."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import impact_graph  # noqa: E402
from git_guard import TRUSTED_GIT, Blocked  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
GIT = TRUSTED_GIT


def g(repo, *args):
    return subprocess.run([GIT, '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()
PY_APP = {
    'main.py': 'import kernel\nimport ui\nif __name__ == "__main__":\n    kernel.run()\n',
    'cli.py': 'from kernel import run\nimport lib.io\n\nif __name__ == "__main__":\n    run()\n',
    'kernel/__init__.py': 'from .engine import run\nfrom .config import load\n',
    'kernel/engine.py': 'from .config import load\n\n\ndef run():\n    return load()\n',
    'kernel/config.py': 'import os\n\n\ndef load():\n    return os.environ.get("X")\n',
    'ui/__init__.py': 'from . import window\n',
    'ui/window.py': 'import kernel\n',
    'lib/__init__.py': '',
    'lib/io.py': 'def read():\n    return 1\n',
    'lib/unused.py': 'def helper():\n    return 2\n',
    'tests/test_kernel.py': 'import kernel\n\n\ndef test_run():\n    assert kernel.run() is not None\n',
}
JS_APP = {
    'src/index.js': "import api from './core/api';\nimport { render } from './ui';\nexport { render }\n",
    'src/worker.js': "const api = require('./core/api');\nmodule.exports = api;\n",
    'src/ui/index.js': "export { render } from './view'\n",
    'src/ui/view.ts': "import { get } from '../core/api.js';\nimport i18n from './i18n.js';\nexport function render() { return get() }\n",
    'src/ui/i18n.ts': 'export default {};\n',
    'src/core/api.js': "import cfg from './cfg.js';\nimport fs from 'fs';\nexport default cfg;\n",
    'src/core/cfg.js': 'export default 1;\n',
}


def without(tree, *removed):
    return {path: text for path, text in tree.items() if path not in removed}


def with_change(tree, path, text):
    return {**tree, path: text}


class KernelTests(unittest.TestCase):
    def test_kernel_is_what_every_entry_module_depends_on(self):
        graph = impact_graph.Graph(PY_APP)
        self.assertEqual(graph.entries, ['cli.py', 'main.py'])
        self.assertEqual(graph.unimported, ['lib/unused.py'])  # no main guard, nothing imports it: not a user
        self.assertEqual(sorted(graph.kernel()), ['kernel/__init__.py', 'kernel/config.py', 'kernel/engine.py'])
        self.assertEqual(graph.ratio('kernel/config.py'), 1.0)
        self.assertEqual((graph.ratio('lib/io.py'), impact_graph.grade(graph.ratio('lib/io.py'), 0.9)), (0.5, 'SHARED'))
        self.assertEqual((graph.ratio('lib/unused.py'), impact_graph.grade(0, 0.9)), (0, 'ISOLATED'))
        self.assertEqual(graph.edges['main.py'], {'kernel/__init__.py', 'ui/__init__.py'})
        self.assertEqual(graph.edges['cli.py'], {'kernel/__init__.py', 'lib/__init__.py', 'lib/io.py'})
        self.assertEqual(graph.edges['ui/__init__.py'], {'ui/window.py'})
        self.assertNotIn('tests/test_kernel.py', graph.program)  # tests exercise code, they are not its users

    def test_impact_gives_span_and_trace(self):
        graph = impact_graph.Graph(PY_APP)
        impact = graph.impact(['kernel/config.py'])
        self.assertEqual(impact['grade'], 'KERNEL')
        self.assertEqual(impact['span'], {'entrypoints': 2, 'of': 2, 'ratio': 1.0, 'dependents': 6, 'depth': 2})
        self.assertEqual([t['chain'] for t in impact['trace']],
                         [['cli.py', 'kernel/__init__.py', 'kernel/config.py'],
                          ['main.py', 'kernel/__init__.py', 'kernel/config.py']])
        local = graph.impact(['ui/window.py'])
        self.assertEqual((local['grade'], local['span']['entrypoints']), ('SHARED', 1))
        self.assertEqual(local['trace'][0]['chain'], ['main.py', 'ui/__init__.py', 'ui/window.py'])
        self.assertEqual(graph.impact(['README.md'])['per_file']['README.md']['grade'], 'UNKNOWN')

    def test_deleted_or_renamed_module_is_reported_with_the_entries_it_takes_down(self):
        before = impact_graph.Graph(PY_APP)
        after = impact_graph.Graph(without(PY_APP, 'kernel/config.py'))
        broken, new = impact_graph.unresolved_internals(before, after)
        self.assertEqual([(b['importer'], b['spec'], b['resolved_to']) for b in broken],
                         [('kernel/__init__.py', '.config', 'kernel/config.py'),
                          ('kernel/engine.py', '.config', 'kernel/config.py')])
        self.assertEqual(new, [])
        self.assertEqual(after.risks({b['importer'] for b in broken}), ['cli.py', 'main.py'])  # every entry
        renamed = impact_graph.Graph(with_change(without(PY_APP, 'lib/io.py'), 'lib/fileio.py', 'def read():\n    return 2\n'))
        broken, _ = impact_graph.unresolved_internals(before, renamed)
        self.assertEqual([(b['importer'], b['spec']) for b in broken], [('cli.py', 'lib.io')])

    def test_only_a_regression_is_a_break(self):
        before = impact_graph.Graph(PY_APP)
        # Removed on purpose and every importer updated: nothing is left unresolved.
        tip = without(PY_APP, 'kernel/config.py')
        tip['kernel/__init__.py'] = 'from .engine import run\n'
        tip['kernel/engine.py'] = 'def run():\n    return 1\n'
        self.assertEqual(impact_graph.unresolved_internals(before, impact_graph.Graph(tip)), ([], []))
        # A package from outside the project is unknown, not a broken project import.
        external = with_change(PY_APP, 'main.py', 'import no_such_package\n' + PY_APP['main.py'])
        self.assertEqual(impact_graph.unresolved_internals(before, impact_graph.Graph(external)), ([], []))
        # An import that never resolved is not a regression of this branch.
        always = with_change(PY_APP, 'ui/window.py', 'from . import missing\n' + PY_APP['ui/window.py'])
        always_baseline = impact_graph.Graph(always)
        always_tip = with_change(always, 'ui/window.py', always['ui/window.py'] + 'x = 1\n')
        self.assertEqual(impact_graph.unresolved_internals(always_baseline, impact_graph.Graph(always_tip)), ([], []))
        # A new import of a project module that does not resolve is reported apart:
        # a guarded optional import (try/except ImportError) is indistinguishable
        # from a typo at this resolution level, so only the compile gate can tell.
        typo = with_change(PY_APP, 'ui/window.py', 'import kernel.confg\n' + PY_APP['ui/window.py'])
        broken, new = impact_graph.unresolved_internals(before, impact_graph.Graph(typo))
        self.assertEqual(broken, [])
        self.assertEqual([(n['importer'], n['spec'], n['line']) for n in new], [('ui/window.py', 'kernel.confg', 1)])

    def test_the_blind_spot_is_measured_not_hidden(self):
        # Before this, an alias import or a dynamic import simply did not appear,
        # and the report said "0 unresolved".
        tree = with_change(PY_APP, 'main.py',
                           'import importlib\n'                       # line 1: external
                           'import kernel.config\n'                   # resolved
                           'm = importlib.import_module("lib.io")\n'   # dynamic, literal: resolved
                           'p = importlib.import_module(name)\n'      # dynamic, no literal: blind
                           'try:\n    import kernel.missing\nexcept ImportError:\n    kernel.missing = None\n'
                           'import no_such_package\n'                 # external to the project: not a project import
                           'if __name__ == "__main__":\n    kernel.run()\n')
        graph = impact_graph.Graph(tree)
        # Whole graph. os, importlib and no_such_package are not project imports:
        # counting them as unresolved is what made that number meaningless before.
        self.assertEqual(graph.resolution,
                         {'resolved': 15, 'external': 3, 'project_unresolved': 0, 'dynamic_unresolved': 1,
                          'optional': 1, 'ambiguous': 0})
        self.assertEqual(graph.edges['main.py'],
                         {'kernel/__init__.py', 'kernel/config.py', 'lib/io.py', 'lib/__init__.py'})
        self.assertEqual(graph.blind_spots, [{'file': 'main.py', 'line': 4, 'reason': 'import() without a literal path'}])
        self.assertEqual(graph.unresolved, 0)
        # An optional import that stops resolving is not a break, nor a candidate:
        # something absorbs it.
        gone = without(PY_APP, 'lib/io.py')
        gone['main.py'] = tree['main.py'].replace('"lib.io"', '"kernel.engine"')
        broken, new = impact_graph.unresolved_internals(impact_graph.Graph(PY_APP), impact_graph.Graph(gone))
        self.assertEqual(new, [])
        self.assertEqual([(b['importer'], b['spec'], b['resolved_to']) for b in broken],
                         [('cli.py', 'lib.io', 'lib/io.py')])  # cli.py still imports lib.io

    def test_two_modules_with_one_name_are_not_guessed(self):
        # Two files answer to 'pkg.util': neither is chosen, and the import is said to be ambiguous.
        twin = {**PY_APP, 'other/pkg/util.py': 'x = 1\n', 'other/pkg/__init__.py': '', 'pkg/__init__.py': '',
                'pkg/util.py': 'x = 2\n'}
        graph = impact_graph.Graph(with_change(twin, 'ui/window.py', 'import pkg.util\n' + PY_APP['ui/window.py']))
        self.assertNotIn('pkg/util.py', graph.edges['ui/window.py'])
        self.assertEqual(graph.resolution['ambiguous'], 1)
        self.assertEqual(graph.blind_spots[0]['reason'], 'two modules share this name')

    def test_typescript_path_aliases_resolve(self):
        # '@/x' is not a package: tsconfig.json says where it lives.
        tree = with_change(JS_APP, 'tsconfig.json',
                           '{\n  // comments are allowed here\n  "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"] } },\n}\n')
        tree['src/aliased.js'] = "import api from '@/core/api';\nimport lost from '@/core/gone';\n"
        graph = impact_graph.Graph(tree)
        self.assertEqual(graph.edges['src/aliased.js'], {'src/core/api.js'})
        self.assertNotIn('tsconfig.json', graph.files)
        self.assertEqual((graph.resolution['project_unresolved'], graph.unresolved), (1, 1))
        self.assertEqual(graph.blind_spots, [{'file': 'src/aliased.js', 'line': 2, 'spec': '@/core/gone',
                                             'reason': 'project import that does not resolve'}])
        self.assertIn('src/aliased.js', graph.reached_by['src/core/api.js'])

    def test_a_file_python_cannot_parse_falls_back_to_the_text(self):
        tree = with_change(PY_APP, 'ui/window.py', 'import kernel\nprint "python 2"\n')
        graph = impact_graph.Graph(tree)
        self.assertEqual(graph.edges['ui/window.py'], {'kernel/__init__.py'})

    def test_code_graph_graph_is_imported_in_any_language(self):
        # What devcicm/code-graph writes for a C# project. Teseo does not read C#:
        # it reads the graph, and the kernel comes out the same way.
        document = {
            'nodes': [
                {'id': 'src/Program.cs', 'kind': 'file', 'isTest': False, 'role': 'entry'},
                {'id': 'src/Api/Orders.cs', 'kind': 'file', 'isTest': False, 'role': 'leaf'},
                {'id': 'src/Core/Engine.cs', 'kind': 'file', 'isTest': False, 'role': 'hub'},
                {'id': 'src/Core/Config.cs', 'kind': 'file', 'isTest': False, 'role': 'module'},
                {'id': 'tests/EngineTests.cs', 'kind': 'file', 'isTest': True, 'role': 'test'},
                {'id': 'pkg:System.Linq', 'kind': 'external', 'isTest': False, 'role': 'external'},
            ],
            'edges': [
                # Two entry modules: nothing in the program imports Program.cs or Orders.cs.
                {'source': 'src/Program.cs', 'target': 'src/Core/Engine.cs', 'kind': 'using', 'specs': ['MyApp.Core.Engine'], 'lines': [1]},
                {'source': 'src/Api/Orders.cs', 'target': 'src/Core/Engine.cs', 'kind': 'using', 'specs': ['MyApp.Core.Engine'], 'lines': [3]},
                {'source': 'src/Core/Engine.cs', 'target': 'src/Core/Config.cs', 'kind': 'dynamic', 'specs': ['./Config.cs'], 'lines': [7]},
                {'source': 'src/Program.cs', 'target': 'pkg:System.Linq', 'kind': 'external', 'external': True, 'specs': ['System.Linq'], 'lines': [4]},
                {'source': 'src/Api/Orders.cs', 'target': 'src/Core/Config.cs', 'kind': 'bridge', 'specs': ['GET /orders'], 'lines': [9]},
                {'source': 'tests/EngineTests.cs', 'target': 'src/Core/Engine.cs', 'kind': 'using', 'specs': ['MyApp.Core.Engine'], 'lines': [1]},
            ],
        }
        graph = impact_graph.Graph.from_code_graph(document)
        self.assertEqual(graph.entries, ['src/Api/Orders.cs', 'src/Program.cs'])  # the test is no user
        self.assertEqual(graph.edges['src/Api/Orders.cs'], {'src/Core/Engine.cs'})  # the HTTP bridge is no module load
        self.assertEqual(sorted(graph.kernel()), ['src/Core/Config.cs', 'src/Core/Engine.cs'])
        impact = graph.impact(['src/Core/Engine.cs'])
        self.assertEqual((impact['grade'], impact['span']['entrypoints'], impact['span']['dependents']), ('KERNEL', 2, 2))
        self.assertEqual(impact['trace'][0]['chain'], ['src/Api/Orders.cs', 'src/Core/Engine.cs'])
        self.assertEqual(graph.resolution['resolved'], 3)
        self.assertEqual(graph.resolution['external'], 1)  # only there because of --externals
        # The branch deletes Engine.cs and nothing else changes: at the tip code-graph files
        # the imports of it under "external", which is what tells the regression apart.
        tip = json.loads(json.dumps(document))
        tip['nodes'] = [n for n in tip['nodes'] if n['id'] != 'src/Core/Engine.cs']
        for edge in tip['edges']:
            if edge['target'] == 'src/Core/Engine.cs':
                if edge['source'] == 'tests/EngineTests.cs':
                    continue
                edge.update(target='pkg:' + edge['specs'][0], external=True)
        broken, _ = impact_graph.unresolved_internals(graph, impact_graph.Graph.from_code_graph(tip))
        self.assertEqual([(b['importer'], b['spec'], b['resolved_to']) for b in broken],
                         [('src/Api/Orders.cs', 'MyApp.Core.Engine', 'src/Core/Engine.cs'),
                          ('src/Program.cs', 'MyApp.Core.Engine', 'src/Core/Engine.cs')])
        # A graph made without --externals cannot show that: it is said, not assumed.
        bare = json.loads(json.dumps(document))
        bare['nodes'] = [n for n in bare['nodes'] if n['kind'] == 'file']
        bare['edges'] = [e for e in bare['edges'] if not e.get('external')]
        self.assertEqual(impact_graph.Graph.from_code_graph(bare).resolution['external'], 0)

    def test_a_renamed_symbol_that_others_import_is_a_reference_break(self):
        before = impact_graph.Graph(PY_APP)
        tip = dict(PY_APP)
        tip['kernel/engine.py'] = 'from .config import load\n\n\ndef start():\n    return load()\n'
        tip['kernel/__init__.py'] = 'from .engine import start\nfrom .config import load\n'
        broken, evaluated = impact_graph.broken_references(before, impact_graph.Graph(tip))
        self.assertTrue(evaluated)
        # main.py uses kernel.run() through the module object: attribute access is
        # invisible to this heuristic (documented); the from-importer is caught.
        self.assertEqual([(b['module'], b['symbol'], b['consumers']) for b in broken],
                         [('kernel/__init__.py', 'run', ['cli.py'])])
        # Renaming AND updating every consumer is not a break.
        fixed = dict(tip)
        fixed['cli.py'] = 'from kernel import start\nimport lib.io\n\n\nif __name__ == "__main__":\n    start()\n'
        fixed['main.py'] = 'import kernel\nimport ui\n\n\nif __name__ == "__main__":\n    kernel.start()\n'
        broken, evaluated = impact_graph.broken_references(before, impact_graph.Graph(fixed))
        self.assertEqual((broken, evaluated), ([], True))

    def test_dunder_all_filters_import_star_but_named_imports_bind_by_name(self):
        # __all__ filters `import *`, NOT `from X import hidden`: Python binds any
        # top-level name, so the faithful surface is the union (report 2 #3).
        tree = with_change(PY_APP, 'kernel/engine.py',
                           'from .config import load\n\n__all__ = ["run"]\n\n\ndef run():\n    return load()\n\n\ndef hidden():\n    return 1\n')
        graph = impact_graph.Graph(tree)
        self.assertEqual(graph.exported['kernel/engine.py'], {'run', 'hidden', 'load'})
        # deleting `hidden` while another module does `from .engine import hidden` is a break
        tip = dict(tree)
        tip['kernel/engine.py'] = tree['kernel/engine.py'].replace('def hidden():\n    return 1\n', '')
        tip['kernel/__init__.py'] = 'from .engine import run, hidden\n'
        broken, _ = impact_graph.broken_references(impact_graph.Graph(tree), impact_graph.Graph(tip))
        self.assertEqual([(b['symbol'], b['consumers']) for b in broken], [('hidden', ['kernel/__init__.py'])])

    def test_a_graph_without_sources_cannot_check_symbols(self):
        graph = impact_graph.Graph.from_edges([['a.py', 'b.py']])
        self.assertFalse(graph.has_symbols)
        self.assertEqual(impact_graph.broken_references(graph, graph), ([], False))

    @unittest.skipUnless(shutil.which('node'), 'needs node on PATH')
    def test_the_code_graph_runner_is_opt_in_and_runs_what_it_is_told(self):
        # A stand-in for analyze.mjs: it writes the graph it is given, so the
        # orchestration is tested without the tool.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            analyzer = root / 'analyze.mjs'
            analyzer.write_text("import { writeFileSync } from 'node:fs';\n"
                                "const args = process.argv.slice(2);\n"
                                "if (!args.includes('--externals')) process.exit(3);\n"
                                "writeFileSync(args[args.indexOf('--out') + 1], "
                                "JSON.stringify({nodes: [{id: 'a.cs', kind: 'file'}, {id: 'b.cs', kind: 'file'}], "
                                "edges: [{source: 'a.cs', target: 'b.cs', kind: 'using', specs: ['B']}]}));\n",
                                encoding='utf-8')
            (root / 'src').mkdir()
            graph = impact_graph.code_graph_of(root / 'src', analyzer)
            self.assertEqual((graph.entries, graph.edges['a.cs']), (['a.cs'], {'b.cs'}))
            with self.assertRaisesRegex(Blocked, 'CODE_GRAPH_NOT_FOUND'):
                impact_graph.code_graph_of(root / 'src', root / 'missing.mjs')
            broken_analyzer = root / 'broken.mjs'
            broken_analyzer.write_text('process.exit(1);', encoding='utf-8')
            with self.assertRaisesRegex(Blocked, 'CODE_GRAPH_FAILED'):
                impact_graph.code_graph_of(root / 'src', broken_analyzer)

    @unittest.skipUnless(GIT, 'needs /usr/bin/git')
    def test_sources_of_a_commit_come_from_git_without_writing(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            g(repo, 'init', '-q')
            g(repo, 'config', 'user.email', 'test@example.invalid')
            g(repo, 'config', 'user.name', 'Fixture')
            for path, text in PY_APP.items():
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                (repo / path).write_text(text, encoding='utf-8')
            (repo / 'big.bin').write_bytes(bytes(1000))
            g(repo, 'add', '.')
            g(repo, 'commit', '-qm', 'base')
            head = g(repo, 'rev-parse', 'HEAD')
            status = g(repo, 'status', '--porcelain')
            graph = impact_graph.Graph(impact_graph.from_git(repo, 'HEAD'))
            self.assertEqual(g(repo, 'status', '--porcelain'), status)  # read-only
            self.assertEqual(sorted(graph.kernel()), ['kernel/__init__.py', 'kernel/config.py', 'kernel/engine.py'])
            self.assertNotIn('big.bin', graph.files)  # sources only
            with self.assertRaises(Blocked):
                impact_graph.from_git(repo, 'no-such-rev')

    def test_javascript_and_typescript_imports(self):
        graph = impact_graph.Graph(JS_APP)
        self.assertEqual(graph.entries, ['src/index.js', 'src/worker.js'])
        self.assertEqual(sorted(graph.kernel()), ['src/core/api.js', 'src/core/cfg.js'])
        self.assertEqual(graph.edges['src/ui/view.ts'], {'src/core/api.js', 'src/ui/i18n.ts'})  # './x.js' may be x.ts
        self.assertEqual(graph.unresolved, 0)  # 'fs' is a package: unknown, not a broken project import
        impact = graph.impact(['src/core/api.js'])
        # reached by both entries; index.js both directly and through ui/index.js -> view.ts
        self.assertEqual((impact['grade'], impact['span']['depth'], impact['span']['dependents']), ('KERNEL', 1, 4))
        after = impact_graph.Graph(without(JS_APP, 'src/core/api.js'))
        broken, _ = impact_graph.unresolved_internals(graph, after)
        self.assertEqual([b['importer'] for b in broken], ['src/index.js', 'src/ui/view.ts', 'src/worker.js'])

    def test_graph_from_an_analyzer_and_tree_from_a_directory(self):
        graph = impact_graph.Graph.from_edges([['a.py', 'b.py'], ['b.py', 'c.py'], ['d.py', 'c.py']])
        self.assertEqual((graph.entries, graph.kernel()), (['a.py', 'd.py'], {'c.py': 1.0}))
        self.assertEqual(impact_graph.Graph.from_edges([['a.py', 'b.py']], ['a.py']).entries, ['a.py'])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for path, text in {**PY_APP, 'node_modules/evil.py': 'import kernel'}.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text, encoding='utf-8')
            from_dir = impact_graph.Graph(impact_graph.load_tree(root))
            self.assertEqual(sorted(from_dir.kernel()), sorted(graph_kernel := impact_graph.Graph(PY_APP).kernel()))
            self.assertNotIn('node_modules/evil.py', from_dir.files)
            process = subprocess.run([sys.executable, str(SCRIPTS / 'impact_graph.py'), '--repo', str(root),
                                      '--change', 'kernel/config.py'], capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            report = json.loads(process.stdout)
            self.assertEqual(report['status'], 'DERIVED')
            self.assertEqual([k['module'] for k in report['kernel']], sorted(graph_kernel))
            self.assertEqual(report['impact']['span']['entrypoints'], 2)

    def test_nothing_is_inferred_without_sources(self):
        empty = impact_graph.Graph({'README.md': 'nothing executable'})
        self.assertEqual(impact_graph.summary(empty)['status'], 'UNVERIFIED')
        self.assertEqual(impact_graph.Graph({}).kernel(), {})
        self.assertEqual(impact_graph.Graph({}).impact(['x.py'])['grade'], 'UNKNOWN')


if __name__ == '__main__':
    unittest.main()
