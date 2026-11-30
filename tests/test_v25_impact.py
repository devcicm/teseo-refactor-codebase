"""Kernel detection and impact from a repository's own imports, on disposable trees."""
import json
from pathlib import Path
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
        self.assertEqual(new, [{'importer': 'ui/window.py', 'spec': 'kernel.confg'}])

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
