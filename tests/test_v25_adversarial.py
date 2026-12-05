"""Failure injection on entirely synthetic disposable repos; no user assets."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import environment_probe, git_guard, verify_invariants  # noqa: E402,F401
from path_policy import CONFINEMENT, authorized, matches, read_confined, Denied  # noqa: E402,F401

GIT = '/usr/bin/git'
POSIX = os.name == 'posix'
POSIX_GIT = POSIX and Path(GIT).is_file()


def can_symlink():
    """Creating links needs a privilege on Windows; decide once per host."""
    try:
        with tempfile.TemporaryDirectory() as td:
            os.symlink('target', os.path.join(td, 'link'))
        return True
    except (OSError, NotImplementedError, AttributeError):
        return False


SYMLINKS = can_symlink()
APP_JS = 'el.innerHTML = "<b>" + name;  var a = 1; console.log(a);\n'


def cli(script, *args, env=None):
    """Run a scripts/ entry point and return (exit code, parsed JSON or None, stderr text)."""
    process = subprocess.run([sys.executable, str(SCRIPTS / script), *args], capture_output=True, env=env)
    try:
        return process.returncode, json.loads(process.stdout.decode('utf-8')), process.stderr.decode('utf-8', 'replace')
    except ValueError:
        return process.returncode, None, process.stderr.decode('utf-8', 'replace')


class Adversarial(unittest.TestCase):
    def test_scope_glob_stays_in_one_directory(self):
        self.assertTrue(matches('src/good.py', 'src/*.py'))
        self.assertFalse(matches('src/private/secret.py', 'src/*.py'))
        with self.assertRaises(Denied):
            authorized('src/private/secret.py', ['src/*.py'])
        self.assertTrue(matches('src/private/good.py', 'src/**/*.py'))
    def test_deep_path_does_not_hang_the_matcher(self):
        # Without memoisation, eight '**' against this depth branch into the billions.
        start = time.perf_counter()
        self.assertFalse(matches('/'.join(['a'] * 80) + '/z.py', '**/' * 8 + 'x.py'))
        self.assertLess(time.perf_counter() - start, 2)
    def test_non_canonical_and_case_variant_paths_are_denied(self):
        # One file, one spelling in the ledger; and on case-insensitive filesystems '.GIT' is the repository.
        for path in ('src/./one.txt', 'src/one.txt/.', '.GIT/config', 'src/.Git/config'):
            with self.subTest(path), self.assertRaises(Denied):
                authorized(path, ['**'])
    def test_environment_fake_executable_is_never_invoked(self):
        with tempfile.TemporaryDirectory() as t:
            r = Path(t); d = r / 'bin'; d.mkdir(); marker = r / 'marker'
            # shutil.which only looks for PATHEXT suffixes on Windows; the file is never run.
            exe = d / ('node.EXE' if os.name == 'nt' else 'node')
            exe.write_text(f'#!/bin/sh\ntouch "{marker}"\n')
            exe.chmod(0o755)
            old = os.environ['PATH']
            try:
                os.environ['PATH'] = str(d) + os.pathsep + old
                profile = environment_probe.probe(r)
            finally:
                os.environ['PATH'] = old
            self.assertFalse(marker.exists())
            self.assertFalse(profile['detected_tools']['node']['executed'])
    @unittest.skipUnless(POSIX, 'the fake executable is a shell script')
    def test_runtime_probe_is_passive_unless_node_is_requested(self):
        with tempfile.TemporaryDirectory() as t:
            r = Path(t); proj = r / 'proj'; proj.mkdir(); (proj / 'package.json').write_text('{}')
            fake_bin = r / 'bin'; fake_bin.mkdir(); marker = r / 'marker'
            (fake_bin / 'node').write_text(f'#!/bin/sh\necho "$@" >> "{marker}"\n')
            (fake_bin / 'node').chmod(0o755)
            env = {**os.environ, 'PATH': f'{fake_bin}{os.pathsep}{os.environ["PATH"]}'}
            code, out, _ = cli('runtime_probe.py', str(proj), env=env)
            self.assertEqual(code, 0)
            self.assertFalse(marker.exists())
            self.assertEqual(out['external_commands_executed'], 0)
            self.assertEqual(out['optional_adapters'], {})
            code, out, _ = cli('runtime_probe.py', str(proj), '--node', env=env)
            self.assertTrue(marker.exists())
            self.assertEqual(out['external_commands_executed'], 2)
    @unittest.skipUnless(SYMLINKS, 'symlinks unavailable on this host')
    def test_discover_refuses_symlink_to_external(self):
        with tempfile.TemporaryDirectory() as t:
            r = Path(t); root = r / 'repo'; root.mkdir(); external = r / 'secret.js'
            external.write_text('entry.innerHTML = "outside"')
            (root / 'fake.js').symlink_to(external)
            with self.assertRaises((OSError, Denied)):
                read_confined(root, 'fake.js')
            code, out, _ = cli('discover.py', str(root))
            self.assertEqual(code, 0)
            self.assertNotIn('fake.js', out['candidates'].get('FE-15', []))
    def test_discover_reports_candidates_on_this_host(self):
        # Regression: on Windows the backslash form of the relative path was
        # denied by read_confined and discovery returned nothing, silently.
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'src').mkdir()
            (root / 'src' / 'app.js').write_text(APP_JS)
            (root / 'package.json').write_text('{}')
            code, out, _ = cli('discover.py', str(root))
            self.assertEqual(code, 0)
            self.assertEqual(out['candidates'], {'BE-20': ['src/app.js'], 'FE-13': ['src/app.js'], 'FE-15': ['src/app.js']})
            self.assertEqual(out['confinement'], CONFINEMENT)
            # A weaker read path must be declared, never assumed silently.
            self.assertEqual(bool(out['limitations']), CONFINEMENT != 'POSIX_DIRFD')
            code, probe, _ = cli('environment_probe.py', str(root))
            self.assertEqual([a['path'] for a in probe['candidate_artifacts']], ['package.json'])
            self.assertEqual(cli('environment_probe.py', '--self-test')[0], 0)
    def test_discovery_counts_assertions_and_says_what_can_switch_them_off(self):
        # Two identical trees behave differently when the flags that disable
        # assertions change: the inventory has to say which flag applies.
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'app.py').write_text('def f(x):\n    assert x\n    assert x > 0, "x"\n    return x\n')
            (root / 'lib.c').write_text('#include <assert.h>\nvoid g(int n) { assert(n > 0); }\n')
            (root / 'Mod.java').write_text('class Mod { void m(int n) { assert n > 0; } }\n')
            (root / 'notes.md').write_text('assert this is prose, not a program\n')  # not source: not counted
            code, out, _ = cli('discover.py', str(root))
            self.assertEqual(code, 0)
            self.assertEqual(out['assertions']['total'], 4)
            by = out['assertions']['by_language']
            self.assertEqual((by['Python']['assertions'], by['Python']['files']), (2, 1))
            self.assertIn('PYTHONOPTIMIZE', by['Python']['liveness'])
            self.assertEqual(by['C']['assertions'], 1)
            self.assertIn('NDEBUG', by['C']['liveness'])
            self.assertIn('-ea', by['Java']['liveness'])
    @unittest.skipUnless(POSIX_GIT, 'needs /usr/bin/git')
    def test_git_fsmonitor_does_not_execute(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); r = root / 'repo'; r.mkdir()
            subprocess.run(['/usr/bin/git', '-C', str(r), 'init', '-q'], check=True)
            script = root / 'monitor.sh'; mark = root / 'executed'
            script.write_text(f'#!/bin/sh\ntouch "{mark}"\nexit 0\n'); script.chmod(0o755)
            subprocess.run(['/usr/bin/git', '-C', str(r), 'config', 'core.fsmonitor', str(script)], check=True)
            git_guard.status_paths(r)
            self.assertFalse(mark.exists())
    def test_invariants_do_not_hide_critical_failure(self):
        specs = {'version': 'teseo-invariants-v2.5', 'invariants': [{'id': 'workflow', 'comparator': 'exact', 'critical': True}, {'id': 'memory', 'comparator': 'resource_non_regression'}]}
        out = verify_invariants.verify(specs, {'workflow': 'OK', 'memory': 3}, {'workflow': 'BROKEN', 'memory': 1})
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertEqual(verify_invariants.verify(specs, {'workflow': 'OK'}, {'workflow': 'OK'})['status'], 'PARTIAL')
    def test_unknown_comparator_not_green(self):
        s = {'version': 'teseo-invariants-v2.5', 'invariants': [{'id': 'x', 'comparator': 'eval'}]}
        self.assertEqual(verify_invariants.verify(s, {'x': 1}, {'x': 1})['status'], 'PARTIAL')
    def test_exact_comparator_distinguishes_json_types(self):
        # Python equates 1 == True == 1.0; an observable JSON contract does not.
        spec = {'version': 'teseo-invariants-v2.5', 'invariants': [{'id': 'x', 'comparator': 'exact'}]}
        for before, after in ((1, True), (1, 1.0), (0, False), ([1, True], [1.0, 1]), ({'a': 1}, {'a': True})):
            with self.subTest(repr=(before, after)):
                self.assertEqual(verify_invariants.verify(spec, {'x': before}, {'x': after})['status'], 'BLOCKED')
        same, reordered = {'b': 1, 'a': [2, {'c': None}]}, {'a': [2, {'c': None}], 'b': 1}
        self.assertEqual(verify_invariants.verify(spec, {'x': same}, {'x': reordered})['status'], 'VERIFIED')
    def test_non_standard_json_observations_are_blocked(self):
        spec = {'version': 'teseo-invariants-v2.5', 'invariants': [{'id': 'x', 'comparator': 'exact'}]}
        for label, text, code in (('NaN', '{"x": NaN}', 2), ('Infinity', '{"x": Infinity}', 2),
                                  ('duplicate key', '{"x": 1, "x": 2}', 2), ('plain integer', '{"x": 1}', 0)):
            with self.subTest(label), tempfile.TemporaryDirectory() as t:
                d = Path(t)
                for name, body in (('spec.json', json.dumps(spec)), ('a.json', text), ('b.json', '{"x": 1}')):
                    (d / name).write_text(body, encoding='utf-8')
                argv = ['v', '--contract', str(d / 'spec.json'), '--baseline', str(d / 'a.json'), '--current', str(d / 'b.json')]
                out = io.StringIO()
                with mock.patch.object(sys, 'argv', argv), redirect_stdout(out):
                    self.assertEqual(verify_invariants.main(), code, out.getvalue())
    def test_malformed_invariant_spec_is_an_error(self):
        for spec in ({'version': 'teseo-invariants-v2.5', 'invariants': {'not': 'a list'}},
                     {'version': 'teseo-invariants-v2.5', 'invariants': ['x']}):
            with self.subTest(spec), self.assertRaises(ValueError):
                verify_invariants.verify(spec, {}, {})
    def test_strict_critical_blocks_unverified_and_ordered_requires_arrays(self):
        specs = {'version': 'teseo-invariants-v2.5', 'invariants': [
            {'id': 'workflow', 'comparator': 'exact', 'critical': True},
            {'id': 'list_out', 'comparator': 'ordered', 'critical': True},
        ]}
        # Missing critical observation becomes BLOCKED under strict_critical=True
        res = verify_invariants.verify(specs, {'workflow': 'OK'}, {'workflow': 'OK'}, strict_critical=True)
        self.assertEqual(res['status'], 'BLOCKED')
        # ordered rejects non-array observations
        res2 = verify_invariants.verify(specs, {'workflow': 'OK', 'list_out': {'a': 1}}, {'workflow': 'OK', 'list_out': {'a': 1}}, strict_critical=True)
        self.assertEqual(res2['status'], 'BLOCKED')
        self.assertEqual(res2['evidence'][1]['reason'], 'ORDERED_REQUIRES_ARRAYS')
        # zero invariants returns UNVERIFIED (degraded oracle)
        empty = verify_invariants.verify({'version': 'teseo-invariants-v2.5', 'invariants': []}, {}, {})
        self.assertEqual(empty['status'], 'UNVERIFIED')

if __name__ == '__main__': unittest.main()
