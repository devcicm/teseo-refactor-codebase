#!/usr/bin/env python3
"""Teseo v2.5: which code of a repository is its kernel, and what a change reaches.

Derived from the code's own imports, never from declared directories. A module
that every entry module of the program depends on is the kernel: break it and
nothing works. For a changed file the impact is its span (which entry modules
reach it, how many modules depend on it, how deep) and its trace (one import
chain per entry module).

Static import resolution is a minimum estimate. An import that cannot be
resolved is counted and, at a branch tip, reported: a project import that
stopped resolving means a module that no longer loads. That is a candidate
until the compile gate confirms it.
"""
from __future__ import annotations
import argparse
from collections import deque
import io
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parent))
from git_guard import GIT_TIMEOUT, TRUSTED_GIT, Blocked, git_command, git_environment
from path_policy import read_confined, Denied

SKIP_DIRS = {'.git', '.hg', '.svn', 'node_modules', 'vendor', 'dist', 'build', 'target',
             'bin', 'obj', '.venv', 'venv', '__pycache__', '.next', '.cache'}
JS_SUFFIXES = {'.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs'}
ASSET_SUFFIXES = {'.json', '.css', '.scss', '.less', '.svg', '.png', '.jpg', '.txt', '.wasm'}
SOURCE_SUFFIXES = JS_SUFFIXES | {'.py'}
MAX_SOURCE = 1_000_000
MAX_MODULES = 20000
KERNEL_THRESHOLD = 0.9
MAX_TRACES = 25

PY_LINE = re.compile(r'^[ \t]*(?:import\s+(?P<mods>[\w.]+(?:\s*,\s*[\w.]+)*)'
                     r'|from\s+(?P<dots>\.*)(?P<mod>[\w.]*)(?:[ \t]+import[ \t]+'
                     r'(?P<names>\((?:[\w.,*]|\s)*\)|[\w.,* \t]+))?)', re.M)
PY_MAIN = re.compile(r'^if\s+__name__\s*==\s*[\'"]__main__[\'"]\s*:', re.M)
PY_SCRIPTS = {'__main__.py', 'manage.py', 'wsgi.py', 'asgi.py'}
JS_LINE = re.compile(r"""(?:\b(?:import|export)\s+(?:type\s+)?[\w*\s{},$]*?\s*(?:from\s*)?"""
                     r"""|\brequire\s*\(\s*|\bimport\s*\(\s*)(?P<q>['"])(?P<spec>[^'"\n]+)(?P=q)""")
TEST_DIRS = {'tests', 'test', '__tests__', '__mocks__', 'spec', 'specs', 'testing'}
LIMITATIONS = ['Static import resolution is a minimum estimate: a dynamic import or an alias it cannot see hides a dependency',
               'Python and JS/TS imports are read from the text (comments and strings included); other languages need --graph',
               'A module is critical by what reaches it, not by what the change does to it: only the compile gate says whether it breaks']


def is_test(rel):
    path = PurePosixPath(rel)
    name = path.name
    if any(part in TEST_DIRS for part in path.parts[:-1]):
        return True
    python = name.endswith('.py') and re.fullmatch(r'test_\w+|conftest|\w+_test', name[:-3])
    javascript = re.fullmatch(r'.+(\.test|\.spec|_test)\.(js|jsx|ts|tsx|mjs|cjs)', name)
    return bool(python or javascript)


def unique(targets):
    """The one target, or None when the name is absent or ambiguous."""
    return targets[0] if len(targets) == 1 else None


def dotted(rel, files):
    """Module name of a Python file, counted from the first directory that is a package."""
    folder, name = rel.rsplit('/', 1) if '/' in rel else ('', rel)
    stem = name[:-3]
    dirs = folder.split('/') if folder else []
    tail = [] if stem == '__init__' else [stem]
    keep = len(dirs)
    while keep > 0 and '/'.join(dirs[:keep]) + '/__init__.py' in files:
        keep -= 1
    parts = dirs[keep:] + tail
    return '.'.join(parts) if parts else None


def module_file(folder, parts, files):
    """The file a module name denotes: name.py, name/__init__.py, or the package's own __init__."""
    base = '/'.join(([folder] if folder else []) + parts)
    if not base:
        return None
    for candidate in (base + '.py', base + '/__init__.py'):
        if candidate in files:
            return candidate
    return None


def python_imports(rel, text, files, index):
    """(kind, spec, target, flaggable) per import of one Python file.

    flaggable marks an import that belongs to this project: if it ever stops
    resolving, a module no longer loads. Loading a module also runs the
    __init__.py of every package above it, so those are dependencies too.
    """
    out = []
    folder = rel.rsplit('/', 1)[0] if '/' in rel else ''
    for found in PY_LINE.finditer(text):
        if found.group('mods'):
            for spec in [s.strip() for s in found.group('mods').split(',') if s.strip()]:
                out.append(('absolute', spec, unique(index.get(spec, [])), True))
                parts = spec.split('.')
                for size in range(1, len(parts)):  # 'import a.b.c' loads a/__init__.py, a/b/__init__.py...
                    ancestor = '.'.join(parts[:size])
                    if index.get(ancestor):
                        out.append(('absolute', ancestor, unique(index[ancestor]), False))
            continue
        level, mod = len(found.group('dots')), found.group('mod')
        # 'from x import y as z, w' may load the submodules x.y and x.w
        names = [item.strip().lstrip('(').split()[0] for item in (found.group('names') or '').split(',')
                 if item.strip().lstrip('(').split()[0] != 'as']
        if level == 0:
            target = unique(index.get(mod, [])) if mod else None
            out.append(('absolute', mod, target, True))
            for name in names:
                sub = unique(index.get(mod + '.' + name, [])) if mod else None
                if sub:
                    out.append(('absolute', mod + '.' + name, sub, False))
            continue
        parts = [p for p in mod.split('.') if p]
        folders = folder.split('/') if folder else []
        if level - 1 > len(folders):
            out.append(('relative', '.' * level + mod, None, False))  # above the tree root: nothing to resolve here
            continue
        base = '/'.join(folders[:len(folders) - level + 1]) if level > 1 else folder
        target = module_file(base, parts, files)
        if target is None and not parts:
            # 'from . import x' with no __init__.py: a namespace package, no file to point at
            namespace = not base or any(f.startswith(base + '/') for f in files)
            out.append(('relative', '.' * level, None, not namespace))
        else:
            out.append(('relative', '.' * level + mod, target, True))
        holder = '/'.join(([base] if base else []) + parts)
        for name in names:
            sub = module_file(holder, [name], files)
            if sub and sub != target:
                out.append(('relative', '.' * level + mod + ('.' if mod else '') + name, sub, False))
        walked = holder
        while walked and walked + '/__init__.py' in files:
            out.append(('relative', walked + '/__init__.py', walked + '/__init__.py', False))
            walked = walked.rsplit('/', 1)[0] if '/' in walked else ''
    return sorted(set(out))


def js_imports(rel, text, files):
    """(kind, spec, target, flaggable) per import, require or dynamic import of one JS/TS file."""
    out = []
    for found in JS_LINE.finditer(text):
        spec = found.group('spec')
        target = None
        if spec.startswith('.'):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(rel), spec))
            candidates = [base] + [base + s for s in sorted(JS_SUFFIXES)]
            candidates += [base + '/index' + s for s in sorted(JS_SUFFIXES)]
            if base.endswith(('.js', '.jsx')):  # TypeScript resolves './x.js' to x.ts
                stem = base.rsplit('.', 1)[0]
                candidates += [stem + '.ts', stem + '.tsx']
            target = next((c for c in candidates if c in files), None)
        kind = 'relative' if spec.startswith('.') else 'package'
        flaggable = kind == 'relative' and PurePosixPath(spec).suffix not in ASSET_SUFFIXES
        out.append((kind, spec, target, flaggable))
    return sorted(set(out))


def load_tree(root, limit=MAX_MODULES):
    """{relative posix path: text} of the Python and JS/TS sources under a directory."""
    root = Path(root).resolve()
    tree = {}
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (Path(base) / d).is_symlink())
        for name in sorted(names):
            if PurePosixPath(name).suffix not in SOURCE_SUFFIXES or (Path(base) / name).is_symlink():
                continue
            rel = (Path(base) / name).relative_to(root).as_posix()
            try:
                tree[rel] = read_confined(root, rel, MAX_SOURCE).decode('utf-8', errors='replace')
            except (OSError, Denied, ValueError):
                continue
            if len(tree) >= limit:
                raise Blocked(f'TOO_MANY_MODULES: more than {limit} Python and JS/TS files')
    return tree


def from_git(repo, treeish):
    """Sources of a commit or branch, read with 'git archive'; the repository is never written.

    Everything is archived but only source files are extracted to the temporary
    directory. A path marked export-ignore in .gitattributes is left out by git:
    the graph will not contain it.
    """
    if not TRUSTED_GIT:
        raise Blocked('TRUSTED_GIT_UNAVAILABLE')
    try:
        process = subprocess.run(git_command(repo) + ['archive', '--format=tar', treeish],
                                 capture_output=True, env=git_environment(), check=False, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise Blocked('GIT_TIMEOUT: git archive') from exc
    if process.returncode:
        raise Blocked('git archive failed: ' + process.stderr.decode('utf-8', 'replace')[:300])
    temp = tempfile.mkdtemp(prefix='teseo-tree-')
    try:
        root = Path(temp)
        with tarfile.open(fileobj=io.BytesIO(process.stdout)) as archive:
            # Regular source files only, inside the directory: no links, no devices, no traversal.
            for member in archive:
                path = PurePosixPath(member.name)
                if (not member.isfile() or path.is_absolute() or '..' in path.parts
                        or path.suffix not in SOURCE_SUFFIXES):
                    continue
                dest = root.joinpath(*path.parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(archive.extractfile(member).read())
        return load_tree(root)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def grade(ratio, threshold):
    if ratio is None:
        return 'UNKNOWN'
    if ratio >= threshold:
        return 'KERNEL'
    if ratio >= 0.5:
        return 'SHARED'
    return 'LOCAL' if ratio > 0 else 'ISOLATED'


class Graph:
    """Import graph of one tree, with the entry modules that reach each module."""

    def __init__(self, tree):
        self.files = {f for f in tree if PurePosixPath(f).suffix in SOURCE_SUFFIXES}
        self.index = {}
        for rel in sorted(self.files):
            if rel.endswith('.py'):
                name = dotted(rel, self.files)
                if name:
                    self.index.setdefault(name, []).append(rel)
        self.raw = {}
        self.edges = {f: set() for f in self.files}
        self.unresolved = 0
        for rel in sorted(self.files):
            text = tree[rel]
            imports = python_imports(rel, text, self.files, self.index) if rel.endswith('.py') else js_imports(rel, text, self.files)
            self.raw[rel] = imports
            for _, _, target, flag in imports:
                if target is None:
                    self.unresolved += flag
                elif target != rel:  # 'from . import x' names the package the file already is
                    self.edges[rel].add(target)
        self.program = {f for f in self.files if not is_test(f)}
        self._link()
        tops = sorted(f for f in self.program if not self.importers.get(f))
        scripts = [f for f in tops if f.endswith('.py') and (PY_MAIN.search(tree[f]) or PurePosixPath(f).name in PY_SCRIPTS)]
        if scripts:
            # A Python module with no main guard that nothing imports is public API or dead
            # code: it is no user of anything, so it does not dilute the ratios.
            self.unimported = [f for f in tops if f not in scripts]
        else:
            self.unimported = []
        self._reach(scripts or tops)

    @classmethod
    def from_edges(cls, edges, entrypoints=None):
        """A graph supplied from outside (Code Graph or any analyzer): [[importer, imported], ...]."""
        graph = cls.__new__(cls)
        graph.files = {f for edge in edges for f in edge}
        graph.index, graph.raw, graph.unresolved, graph.program, graph.unimported = {}, {}, 0, set(graph.files), []
        graph.edges = {f: set() for f in graph.files}
        for importer, imported in edges:
            graph.edges[importer].add(imported)
        graph._link()
        if entrypoints:
            graph._reach(sorted(set(entrypoints) & graph.files))
        else:
            graph._reach(sorted(f for f in graph.files if not graph.importers.get(f)))
        return graph

    def _link(self):
        """importers[module]: the program modules that import it directly."""
        self.importers = {}
        for importer in sorted(self.program):
            for target in self.edges.get(importer, ()):
                self.importers.setdefault(target, set()).add(importer)

    def _reach(self, entries):
        """For every entry module: what it reaches, and one shortest chain to each module."""
        self.entries = entries
        self.reached_by = {f: set() for f in self.files}
        self.parents = {}
        for entry in entries:
            parents = {entry: None}
            queue = deque([entry])
            while queue:
                node = queue.popleft()
                for nxt in sorted(self.edges.get(node, ())):
                    if nxt not in parents:
                        parents[nxt] = node
                        queue.append(nxt)
            self.parents[entry] = parents
            for node in parents:
                self.reached_by[node].add(entry)

    def ratio(self, module):
        """Share of the entry modules that reach this module."""
        return len(self.reached_by[module]) / len(self.entries) if self.entries else None

    def chain(self, entry, module):
        path, node = [], module
        while node is not None:
            path.append(node)
            node = self.parents.get(entry, {}).get(node)
        return path[::-1]

    def dependents(self, module):
        """Program modules that import this one, directly or not."""
        seen = set()
        queue = deque([module])
        while queue:
            node = queue.popleft()
            for importer in sorted(self.importers.get(node, ())):
                if importer not in seen:
                    seen.add(importer)
                    queue.append(importer)
        return seen

    def kernel(self, threshold=KERNEL_THRESHOLD):
        """Modules that (almost) every entry module depends on, most reached first."""
        found = {f: self.ratio(f) for f in sorted(self.program) if self.ratio(f) >= threshold}
        return dict(sorted(found.items(), key=lambda item: (-item[1], item[0])))

    def impact(self, changed, threshold=KERNEL_THRESHOLD):
        """Span and trace of a change: which entry modules it reaches and along which imports."""
        per_file, hit, dependents = {}, set(), set()
        modules = sorted(set(changed))
        for module in modules:
            if module not in self.files:
                per_file[module] = {'grade': 'UNKNOWN', 'reason': 'not a Python or JS/TS module of this tree'}
                continue
            reached = self.reached_by[module]
            per_file[module] = {'grade': grade(self.ratio(module), threshold), 'ratio': self.ratio(module),
                                'entrypoints': len(reached)}
            hit |= reached
            dependents |= self.dependents(module)
        traces = [{'entry': entry, 'module': module, 'chain': self.chain(entry, module)}
                  for entry in sorted(hit) for module in modules
                  if module in self.files and entry in self.reached_by[module]]
        ratio = len(hit) / len(self.entries) if self.entries else None
        return {'grade': grade(ratio, threshold),
                'span': {'entrypoints': len(hit), 'of': len(self.entries), 'ratio': ratio,
                         'dependents': len(dependents),
                         'depth': max((len(t['chain']) - 1 for t in traces), default=0)},
                'trace': traces[:MAX_TRACES], 'trace_truncated': len(traces) > MAX_TRACES,
                'per_file': per_file}

    def risks(self, importers):
        """Entry modules that stop loading if these importers stop loading."""
        hit = set()
        for importer in importers:
            hit |= self.reached_by.get(importer, set())
        return sorted(hit)


def unresolved_internals(before, after):
    """(broken, new): project imports at the tip that do not resolve.

    broken: imports that resolved at the baseline and no longer do, so a module
    that used to load no longer does. new: imports the branch added that point
    inside the project and do not resolve. Only `broken` is a regression: a new
    one may be a guarded optional import (try/except ImportError), which looks
    the same as a typo until the compile gate runs.
    """
    old = {(importer, kind, spec): target
           for importer, imports in before.raw.items() for kind, spec, target, flag in imports}
    tops = {name.split('.')[0] for name in before.index}
    broken, new = [], []
    for importer in sorted(after.raw):
        for kind, spec, target, flag in after.raw[importer]:
            if target is not None or not flag:
                continue
            key = (importer, kind, spec)
            was = old.get(key)
            if was is not None:
                broken.append({'importer': importer, 'spec': spec, 'resolved_to': was})
            elif key not in old and (kind == 'relative' or spec.split('.')[0] in tops):
                new.append({'importer': importer, 'spec': spec})
    return broken, new


def summary(graph, threshold=KERNEL_THRESHOLD):
    derived = bool(graph.files)
    return {'status': 'DERIVED' if derived else 'UNVERIFIED',
            'reason': None if derived else 'no Python or JS/TS module found: nothing is inferred',
            'modules': len(graph.files),
            'edges': sum(len(targets) for targets in graph.edges.values()),
            'unresolved_imports': graph.unresolved,
            'entrypoints': [{'file': f, 'reaches': len(graph.parents[f])} for f in graph.entries],
            'unimported': graph.unimported,
            'kernel': [{'module': f, 'entrypoints': round(ratio, 3), 'dependents': len(graph.dependents(f))}
                       for f, ratio in graph.kernel(threshold).items()],
            'limitations': LIMITATIONS}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--repo', help='directory whose sources are read as they are')
    ap.add_argument('--graph', help='JSON file with "edges": [[importer, imported], ...] and optional "entrypoints"')
    ap.add_argument('--change', action='append', default=[], help='file to measure; repeatable')
    ap.add_argument('--kernel-threshold', type=float, default=KERNEL_THRESHOLD)
    a = ap.parse_args()
    try:
        if a.graph:
            document = json.loads(Path(a.graph).read_text(encoding='utf-8'))
            graph = Graph.from_edges(document['edges'], document.get('entrypoints'))
        elif a.repo:
            graph = Graph(load_tree(Path(a.repo)))
        else:
            ap.error('specify --repo DIR or --graph FILE')
        if not 0 < a.kernel_threshold <= 1:
            raise Blocked('INVALID_KERNEL_THRESHOLD')
        result = summary(graph, a.kernel_threshold)
        if a.change:
            result['impact'] = graph.impact(a.change, a.kernel_threshold)
    except (Blocked, Denied, ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'DERIVED' else 1


if __name__ == '__main__':
    sys.exit(main())
