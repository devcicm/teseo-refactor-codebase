#!/usr/bin/env python3
"""Teseo v2.5: which code of a repository is its kernel, and what a change reaches.

Derived from the code's own imports, never from declared directories. A module
that every entry module of the program depends on is the kernel: break it and
nothing works. For a changed file the impact is its span (which entry modules
reach it, how many modules depend on it, how deep) and its trace (one import
chain per entry module).

Static import resolution is a minimum estimate, so it is measured: every import
falls into a category (resolved, external, project import that does not
resolve, dynamic without a literal path, optional, ambiguous) and the ones the
scan cannot see are listed with their location. An import that stopped
resolving at a branch tip means a module that no longer loads. That is a
candidate until the compile gate confirms it.

Two engines build the graph. The built-in scan reads Python and JS/TS. For any
other language, devcicm/code-graph does the reading and its graph.json is
imported; running it is opt-in, because it executes node and the analyzer.
"""
from __future__ import annotations
import argparse
import ast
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


class ContractError(ValueError):
    pass

from path_policy import read_confined, Denied

SKIP_DIRS = {'.git', '.hg', '.svn', 'node_modules', 'vendor', 'dist', 'build', 'target',
             'bin', 'obj', '.venv', 'venv', '__pycache__', '.next', '.cache'}
JS_SUFFIXES = {'.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs'}
ASSET_SUFFIXES = {'.json', '.css', '.scss', '.less', '.svg', '.png', '.jpg', '.txt', '.wasm'}
SOURCE_SUFFIXES = JS_SUFFIXES | {'.py'}
ALIAS_FILES = {'tsconfig.json', 'jsconfig.json'}
MAX_SOURCE = 1_000_000
MAX_MODULES = 20000
KERNEL_THRESHOLD = 0.9
MAX_TRACES = 25
MAX_BLIND_SPOTS = 25
CODE_GRAPH_TIMEOUT = 120
NON_LITERAL = '<dynamic>'
NOT_A_LOAD = ('relation', 'bridge')   # declared or inferred relations, HTTP bridges
CATEGORIES = ('resolved', 'external', 'project_unresolved', 'dynamic_unresolved', 'optional', 'ambiguous')

PY_LINE = re.compile(r'^[ \t]*(?:import\s+(?P<mods>[\w.]+(?:\s*,\s*[\w.]+)*)'
                     r'|from\s+(?P<dots>\.*)(?P<mod>[\w.]*)(?:[ \t]+import[ \t]+'
                     r'(?P<names>\((?:[\w.,*]|\s)*\)|[\w.,* \t]+))?)', re.M)
PY_MAIN = re.compile(r'^if\s+__name__\s*==\s*[\'"]__main__[\'"]\s*:', re.M)
PY_SCRIPTS = {'__main__.py', 'manage.py', 'wsgi.py', 'asgi.py'}
PY_TRY = (ast.Try,) + ((ast.TryStar,) if hasattr(ast, 'TryStar') else ())
PY_GUARDS = ('ImportError', 'ModuleNotFoundError', 'Exception', 'BaseException')
JS_LINE = re.compile(r"""(?:\b(?:import|export)\s+(?:type\s+)?[\w*\s{},$]*?\s*(?:from\s*)?"""
                     r"""|\brequire\s*\(\s*|\bimport\s*\(\s*)(?P<q>['"])(?P<spec>[^'"\n]+)(?P=q)""")
JS_DYNAMIC = re.compile(r"""\b(?:import|require)\s*\(\s*(?!['"])""")
JS_NAMED = re.compile(r"import\s*\{([^}]+)\}\s*from\s*['\"]([^'\"]+)['\"]")
JS_DEFAULT_IMPORT = re.compile(r"import\s+\w+\s+from\s*['\"]([^'\"]+)['\"]")
JS_EXPORT_DECL = re.compile(r'^\s*export\s+(?:async\s+)?(?:function\*?|const|let|var|class)\s+(\w+)', re.M)
JS_EXPORT_LIST = re.compile(r'export\s*\{([^}]*)\}')
JS_EXPORT_FIELD = re.compile(r'(?:module\.)?exports\.(\w+)\s*=')
TEST_DIRS = {'tests', 'test', '__tests__', '__mocks__', 'spec', 'specs', 'testing'}
LIMITATIONS = ['Static import resolution is a minimum estimate: what it cannot see is counted in "resolution" and listed in "blind_spots"',
               'The built-in scan reads Python (ast) and JS/TS (text); other languages come from code-graph',
               'Symbol needs and exports are heuristics: dynamic dispatch, getattr and star-imports are invisible; only the compile gate says whether it breaks',
               'A module is critical by what reaches it, not by what the change does to it: only the compile gate says whether it breaks']
CODE_GRAPH_LIMITATIONS = ['code-graph decides what resolves: see its "warnings" for what it skipped',
                          'Only edges that load a module are followed; @rel relations and HTTP bridges are not',
                          'Without --externals, code-graph leaves out every import that resolves to nothing']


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


def has_main_guard(rel, tree, cache):
    """True when the module really has `if __name__ == '__main__':` at the top
    level, decided by ast: a docstring or comment containing the guard once
    turned a library module into a phantom entrypoint and diluted the kernel."""
    if rel in cache:
        return cache[rel]
    try:
        parsed = ast.parse(tree[rel])
    except (SyntaxError, ValueError):
        value = PY_MAIN.search(tree[rel]) is not None
    else:
        value = any(isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                    and isinstance(node.test.left, ast.Name) and node.test.left.id == '__name__'
                    for node in parsed.body)
    cache[rel] = value
    return value


def full_dotted(rel):
    """Root-relative dotted name, namespace packages included: PEP 420 lets
    'ns_a/mod.py' resolve as 'ns_a.mod' with no __init__.py anywhere."""
    path = rel[:-3] if rel.endswith('.py') else rel
    name = path.replace('/', '.')
    if name.endswith('.__init__'):
        name = name[:-9]
    return name or None


def module_file(folder, parts, files):
    """The file a module name denotes: name.py, name/__init__.py, or the package's own __init__."""
    base = '/'.join(([folder] if folder else []) + parts)
    if not base:
        return None
    for candidate in (base + '.py', base + '/__init__.py'):
        if candidate in files:
            return candidate
    return None


def _absolute(spec, index, tops, out, line, guarded):
    """An absolute Python import and the __init__.py of every package it loads."""
    found = index.get(spec, [])
    target = unique(found)
    ambiguous = len(found) > 1
    # flaggable: it belongs to this project and nothing absorbs its failure
    out.append(('ambiguous' if ambiguous else 'absolute', spec, target,
                (target is not None or spec.split('.')[0] in tops) and not guarded, line, guarded))
    if target is not None:
        parts = spec.split('.')
        for size in range(1, len(parts)):  # 'import a.b.c' loads a/__init__.py, a/b/__init__.py...
            ancestor = '.'.join(parts[:size])
            if index.get(ancestor):
                out.append(('absolute', ancestor, unique(index[ancestor]), False, line, guarded))


def python_imports(rel, text, files, index, tops):
    """(kind, spec, target, flaggable, line, guarded) per import of one Python file.

    Read with the ast module, so a dynamic import with a literal path is seen and
    an import inside try/except ImportError is known to be optional. flaggable
    marks an import that belongs to this project and is not optional: if it ever
    stops resolving, a module no longer loads. Loading a module also runs the
    __init__.py of every package above it, so those are dependencies too.
    """
    try:
        tree = ast.parse(text.lstrip('﻿'))
    except (SyntaxError, ValueError):
        return regex_python_imports(rel, text, files, index, tops)
    guarded_nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, PY_TRY) and any(catches_import_error(h) for h in node.handlers):
            guarded_nodes.update(id(n) for n in ast.walk(node) if isinstance(n, (ast.Import, ast.ImportFrom)))
        if isinstance(node, ast.If):
            test = node.test
            testing = (isinstance(test, ast.Name) and test.id == 'TYPE_CHECKING') or \
                (isinstance(test, ast.Attribute) and test.attr == 'TYPE_CHECKING')
            if testing:  # imports under if TYPE_CHECKING never run: optional by construction
                guarded_nodes.update(id(n) for n in ast.walk(node) if isinstance(n, (ast.Import, ast.ImportFrom)))
    out = []
    folder = rel.rsplit('/', 1)[0] if '/' in rel else ''
    for node in ast.walk(tree):
        guarded = id(node) in guarded_nodes
        if isinstance(node, ast.Import):
            for alias in node.names:
                _absolute(alias.name, index, tops, out, node.lineno, guarded)
        elif isinstance(node, ast.ImportFrom):
            names = [a.name for a in node.names if a.name != '*']
            mod, level = node.module or '', node.level
            if level == 0:
                if mod:  # 'from x import y' may load the submodule x.y
                    _absolute(mod, index, tops, out, node.lineno, guarded)
                for name in names:
                    sub = index.get(mod + '.' + name, []) if mod else []
                    if len(sub) == 1:
                        out.append(('absolute', mod + '.' + name, sub[0], False, node.lineno, guarded))
                continue
            parts = [p for p in mod.split('.') if p]
            folders = folder.split('/') if folder else []
            if level - 1 > len(folders):
                out.append(('relative', '.' * level + mod, None, False, node.lineno, guarded))
                continue  # above the tree root: nothing to resolve here
            base = '/'.join(folders[:len(folders) - level + 1]) if level > 1 else folder
            target = module_file(base, parts, files)
            if target is None and not parts:
                # 'from . import x' with no __init__.py: a namespace package, no file to point at
                namespace = not base or any(f.startswith(base + '/') for f in files)
                out.append(('relative', '.' * level, None, not namespace, node.lineno, guarded))
            else:
                out.append(('relative', '.' * level + mod, target, not guarded, node.lineno, guarded))
            holder = '/'.join(([base] if base else []) + parts)
            for name in names:
                sub = module_file(holder, [name], files)
                if sub and sub != target:
                    out.append(('relative', '.' * level + mod + ('.' if mod else '') + name, sub, False, node.lineno, guarded))
            walked = holder  # the package chain above the target runs on load
            while walked and walked + '/__init__.py' in files:
                out.append(('relative', walked + '/__init__.py', walked + '/__init__.py', False, node.lineno, guarded))
                walked = walked.rsplit('/', 1)[0] if '/' in walked else ''
        elif isinstance(node, ast.Call) and is_dynamic_import(node):
            arg = node.args[0] if node.args else None
            spec = arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else NON_LITERAL
            if spec == NON_LITERAL:
                out.append(('dynamic', NON_LITERAL, None, False, node.lineno, guarded))
            else:
                mark = len(out)  # _absolute may append the packages above the target
                _absolute(spec, index, tops, out, node.lineno, guarded)
                kind = 'ambiguous' if out[mark][0] == 'ambiguous' else 'dynamic'
                out[mark] = (kind,) + out[mark][1:]
    return sorted(set(out))


def is_dynamic_import(node):
    func = node.func
    return ((isinstance(func, ast.Name) and func.id == '__import__')
            or (isinstance(func, ast.Attribute) and func.attr == 'import_module'))


def catches_import_error(handler):
    """True when the handler would absorb a failed import, including a bare except."""
    if handler.type is None:
        return True
    tested = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    names = {n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else '' for n in tested}
    return bool(names & set(PY_GUARDS))


def regex_python_imports(rel, text, files, index, tops):
    text = text.lstrip('﻿')
    """Fallback for a file Python cannot parse; guarded imports are not recognised here."""
    out = []
    folder = rel.rsplit('/', 1)[0] if '/' in rel else ''
    for found in PY_LINE.finditer(text):
        line = text.count('\n', 0, found.start()) + 1
        if found.group('mods'):
            for spec in [s.strip() for s in found.group('mods').split(',') if s.strip()]:
                _absolute(spec, index, tops, out, line, False)
            continue
        level, mod = len(found.group('dots')), found.group('mod')
        names = []  # 'from x import y as z, w': y and w may be submodules
        for item in (found.group('names') or '').split(','):
            words = item.strip().lstrip('(').split()
            if words and words[0] not in ('as', '*'):
                names.append(words[0])
        if level == 0:
            if mod:
                _absolute(mod, index, tops, out, line, False)
            for name in names:
                sub = index.get(mod + '.' + name, []) if mod else []
                if len(sub) == 1:
                    out.append(('absolute', mod + '.' + name, sub[0], False, line, False))
            continue
        parts = [p for p in mod.split('.') if p]
        folders = folder.split('/') if folder else []
        if level - 1 > len(folders):
            out.append(('relative', '.' * level + mod, None, False, line, False))
            continue
        base = '/'.join(folders[:len(folders) - level + 1]) if level > 1 else folder
        target = module_file(base, parts, files)
        namespace = target is None and not parts and (not base or any(f.startswith(base + '/') for f in files))
        out.append(('relative', '.' * level + mod, target, target is not None or not namespace, line, False))
        holder = '/'.join(([base] if base else []) + parts)
        for name in names:
            sub = module_file(holder, [name], files)
            if sub and sub != target:
                out.append(('relative', '.' * level + mod + ('.' if mod else '') + name, sub, False, line, False))
    return sorted(set(out))


def strip_jsonc(text):
    """tsconfig files allow comments and trailing commas."""
    text = re.sub(r'(^|[\s,{}\[,])//.*', r'\1', text)
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.S)
    return re.sub(r',\s*([}\]])', r'\1', text)


def path_aliases(tree):
    """'paths' of a tsconfig.json or jsconfig.json at the root: the '@/*' style aliases."""
    aliases = []
    for name in ('tsconfig.json', 'jsconfig.json'):
        if name not in tree:
            continue
        try:
            options = json.loads(strip_jsonc(tree[name])).get('compilerOptions') or {}
        except ValueError:
            continue
        base = (options.get('baseUrl') or '').strip('/')
        if base.startswith('/') or (len(base) > 1 and base[1] == ':'):
            continue  # an absolute baseUrl never resolves inside the scanned tree
        for prefix, targets in (options.get('paths') or {}).items():
            if prefix.endswith('*') and targets and isinstance(targets[0], str):
                target = targets[0][:-1] if targets[0].endswith('*') else targets[0]
                base_path = posixpath.normpath(posixpath.join(base, target))
                if base_path.startswith('/') or (len(base_path) > 1 and base_path[1] == ':'):
                    continue
                stripped = prefix[:-1]
                if not stripped:
                    # a catch-all '*' maps every bare import to one folder: that is
                    # the project's whole dependency surface, not a path alias
                    continue
                aliases.append((stripped, base_path))
    return sorted(aliases, key=lambda alias: -len(alias[0]))  # the longest prefix wins


def js_imports(rel, text, files, aliases=()):
    """(kind, spec, target, flaggable, line, guarded) per import, require or dynamic import."""
    out = []
    for found in JS_LINE.finditer(text):
        line = text.count('\n', 0, found.start()) + 1
        spec = found.group('spec')
        target = None
        if spec.startswith('.'):
            kind = 'relative'
            candidates = candidates_from(posixpath.dirname(rel), spec)
        else:
            alias = next(((prefix, base) for prefix, base in aliases if spec.startswith(prefix)), None)
            kind = 'package' if alias is None else 'alias'
            candidates = [] if alias is None else candidates_from('', posixpath.join(alias[1], spec[len(alias[0]):]))
        # An asset (a stylesheet, a json file) is no module: it is not this graph's business.
        flaggable = kind != 'package' and PurePosixPath(spec).suffix not in ASSET_SUFFIXES
        target = next((c for c in candidates if c in files), None)
        out.append((kind, spec, target, flaggable, line, False))
    for found in JS_DYNAMIC.finditer(text):
        out.append(('dynamic', NON_LITERAL, None, False, text.count('\n', 0, found.start()) + 1, False))
    return sorted(set(out))


def candidates_from(folder, spec):
    """The files a JS/TS import path may denote, in resolution order."""
    base = posixpath.normpath(posixpath.join(folder, spec))
    candidates = [base] + [base + s for s in sorted(JS_SUFFIXES)]
    candidates += [base + '/index' + s for s in sorted(JS_SUFFIXES)]
    if base.endswith(('.js', '.jsx')):  # TypeScript resolves './x.js' to x.ts
        stem = base.rsplit('.', 1)[0]
        candidates += [stem + '.ts', stem + '.tsx']
    return candidates


def python_exports(text):
    """Top-level bindings of a Python module: the names `from X import y` can get.
    __all__ overrides when it is a list of strings."""
    try:
        tree = ast.parse(text.lstrip('﻿'))
    except (SyntaxError, ValueError):
        names = set()
        for group in re.findall(r'^(?:async\s+)?def\s+(\w+)|^class\s+(\w+)|^(\w+)\s*=[^=]', text, re.M):
            names.add(next(n for n in group if n))
        return names
    dunder, names = None, set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if target.id == '__all__' and isinstance(node.value, (ast.List, ast.Tuple)):
                        dunder = [e.value for e in node.value.elts
                                  if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                    else:
                        names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split('.')[0])
        elif isinstance(node, ast.ImportFrom):
            names.update(a.asname or a.name for a in node.names if a.name != '*')
    return names | set(dunder) if dunder is not None else names


def js_exports(text):
    """Exported names of a JS/TS file, by declaration regex. 'default' counts."""
    names = {m.group(1) for m in JS_EXPORT_DECL.finditer(text)}
    if re.search(r'\bexport\s+default\b', text):
        names.add('default')
    for group in JS_EXPORT_LIST.finditer(text):
        for item in group.group(1).split(','):
            parts = item.strip().split()
            if parts:
                names.add(parts[-1] if len(parts) > 2 and parts[-2] == 'as' else parts[0])
    names.update(JS_EXPORT_FIELD.findall(text))
    return names


def python_needed(rel, text, files, index):
    """{target file: names this file imports from it by name} (from-imports).

    A submodule load needs no symbol, so `from pkg import mod` records nothing."""
    needed = {}
    try:
        tree = ast.parse(text.lstrip('﻿'))
    except (SyntaxError, ValueError):
        return needed
    folder = rel.rsplit('/', 1)[0] if '/' in rel else ''
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        names = [a.name for a in node.names if a.name != '*']
        if node.level == 0:
            if not node.module:
                continue
            target = unique(index.get(node.module, []))
            if not target:
                continue
            for name in names:
                if not unique(index.get(node.module + '.' + name, [])):
                    needed.setdefault(target, set()).add(name)
            continue
        parts = [p for p in (node.module or '').split('.') if p]
        folders = folder.split('/') if folder else []
        if node.level - 1 > len(folders):
            continue
        base = '/'.join(folders[:len(folders) - node.level + 1]) if node.level > 1 else folder
        target = module_file(base, parts, files)
        if not target:
            continue
        holder = '/'.join(([base] if base else []) + parts)
        for name in names:
            if not module_file(holder, [name], files):
                needed.setdefault(target, set()).add(name)
    return needed


def js_needed(rel, text, files):
    """{target file: names this file imports from it} (named and default imports)."""
    needed = {}
    for group in JS_NAMED.finditer(text):
        spec = group.group(2)
        if not spec.startswith('.'):
            continue
        target = next((c for c in candidates_from(posixpath.dirname(rel), spec) if c in files), None)
        if not target:
            continue
        for item in group.group(1).split(','):
            parts = item.strip().split()
            if parts:
                needed.setdefault(target, set()).add(parts[0])  # 'a as b' needs exported a
    for found in JS_DEFAULT_IMPORT.finditer(text):
        spec = found.group(1)
        if not spec.startswith('.'):
            continue
        target = next((c for c in candidates_from(posixpath.dirname(rel), spec) if c in files), None)
        if target:
            needed.setdefault(target, set()).add('default')
    return needed


def load_tree(root, limit=MAX_MODULES):
    """{relative posix path: text} of the Python and JS/TS sources under a directory.

    A tsconfig.json or jsconfig.json at the root comes along, for its path aliases.
    """
    root = Path(root).resolve()
    tree = {}
    for base, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (Path(base) / d).is_symlink())
        for name in sorted(names):
            suffix = PurePosixPath(name).suffix
            wanted = suffix in SOURCE_SUFFIXES or (name in ALIAS_FILES and Path(base) == root)
            if not wanted or (Path(base) / name).is_symlink():
                continue
            rel = (Path(base) / name).relative_to(root).as_posix()
            try:
                tree[rel] = read_confined(root, rel, MAX_SOURCE).decode('utf-8-sig', errors='replace')
            except (OSError, Denied, ValueError):
                continue
            if len(tree) >= limit:
                raise Blocked(f'TOO_MANY_MODULES: more than {limit} source files')
    return tree


def materialise(repo, treeish):
    """Extract a commit or branch with 'git archive' into a new temporary directory.

    The caller removes it. The repository is never written. Regular files only,
    inside the directory: no links, no devices, no traversal.
    """
    if not TRUSTED_GIT:
        raise Blocked('TRUSTED_GIT_UNAVAILABLE')
    try:
        listed = subprocess.run(git_command(repo) + ['ls-tree', '-r', '--name-only', treeish],
                                capture_output=True, env=git_environment(), check=False, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise Blocked('GIT_TIMEOUT: git ls-tree') from exc
    if listed.returncode:
        raise Blocked('git ls-tree failed: ' + listed.stderr.decode('utf-8', 'replace')[:300])
    temp = Path(tempfile.mkdtemp(prefix='teseo-tree-'))
    if not listed.stdout.strip():
        # Empty tree (e.g. greenfield bootstrap with git commit --allow-empty):
        # git archive would emit only a PAX header and make tarfile.open fail.
        return temp
    try:
        process = subprocess.run(git_command(repo) + ['archive', '--format=tar', treeish],
                                 capture_output=True, env=git_environment(), check=False, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        shutil.rmtree(temp, ignore_errors=True)
        raise Blocked('GIT_TIMEOUT: git archive') from exc
    if process.returncode:
        shutil.rmtree(temp, ignore_errors=True)
        raise Blocked('git archive failed: ' + process.stderr.decode('utf-8', 'replace')[:300])
    try:
        if not process.stdout or not any(process.stdout):
            return temp
        try:
            with tarfile.open(fileobj=io.BytesIO(process.stdout)) as archive:
                for member in archive:
                    path = PurePosixPath(member.name)
                    if not member.isfile() or path.is_absolute() or '..' in path.parts:
                        continue
                    dest = temp.joinpath(*path.parts)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(archive.extractfile(member).read())
        except tarfile.TarError as exc:
            raise Blocked(f'BAD_ARCHIVE: {exc}') from exc
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    return temp


def from_git(repo, treeish):
    """Sources of a commit or branch, read with 'git archive'."""
    temp = materialise(repo, treeish)
    try:
        return load_tree(temp)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def code_graph_of(directory, analyzer):
    """Run devcicm/code-graph's analyze.mjs on a directory and import its graph.

    Opt-in: this executes `node` from PATH and the analyzer the caller names.
    Nothing else in this module runs a program.
    """
    node = shutil.which('node')
    analyzer = Path(analyzer)
    if node is None:
        raise Blocked('NODE_UNAVAILABLE: code-graph needs Node.js 22 or newer')
    if not analyzer.is_file():
        raise Blocked('CODE_GRAPH_NOT_FOUND: ' + str(analyzer))
    handle, out = tempfile.mkstemp(prefix='teseo-cg-', suffix='.json')
    os.close(handle)
    try:
        process = subprocess.run([node, str(analyzer), str(Path(directory).resolve()), '--out', out, '--externals'],
                                 capture_output=True, check=False, timeout=CODE_GRAPH_TIMEOUT)
        if process.returncode:
            raise Blocked('CODE_GRAPH_FAILED: ' + process.stderr.decode('utf-8', 'replace')[:300])
        return Graph.from_code_graph(json.loads(Path(out).read_text(encoding='utf-8')), tree=load_tree(directory))
    except subprocess.TimeoutExpired as exc:
        raise Blocked('CODE_GRAPH_TIMEOUT') from exc
    finally:
        os.unlink(out)


def code_graph_from_git(repo, treeish, analyzer):
    temp = materialise(repo, treeish)
    try:
        return code_graph_of(temp, analyzer)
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
                names = {n for n in (dotted(rel, self.files), full_dotted(rel)) if n}
                for name in names:
                    self.index.setdefault(name, []).append(rel)
        self.tops = {name.split('.')[0] for name in self.index}
        self.aliases = path_aliases(tree)
        self.raw, self.edges = {}, {}
        for rel in sorted(self.files):
            text = tree[rel]
            if rel.endswith('.py'):
                imports = python_imports(rel, text, self.files, self.index, self.tops)
            else:
                imports = js_imports(rel, text, self.files, self.aliases)
            self.raw[rel] = imports
            self.edges[rel] = {t for _, _, t, _, _, _ in imports if t is not None and t != rel}
        self.program = {f for f in self.files if not is_test(f)}
        self._symbols(tree)
        self._finish(tree)

    @classmethod
    def from_code_graph(cls, document, tree=None):
        """Import a graph made by devcicm/code-graph (analyze.mjs --out graph.json --externals).

        Any language it reads is read here. Only edges that load a module are
        followed: declared (@rel) and inferred relations and HTTP bridges are not.
        """
        nodes = {n['id']: n for n in document.get('nodes', [])}
        files = {i for i, n in nodes.items() if n.get('kind') == 'file'}
        graph = cls.__new__(cls)
        graph.files, graph.index, graph.aliases = files, {}, []
        graph.tops = {f.split('/')[0] for f in files}
        graph.program = {f for f in files if not nodes[f].get('isTest')}
        graph.raw = {f: [] for f in files}
        graph.edges = {f: set() for f in files}
        graph.exported, graph.imported_names, graph.has_symbols = {}, {}, False
        for edge in document.get('edges', []):
            source, target, kind = edge.get('source'), edge.get('target'), edge.get('kind')
            if source not in graph.program or kind in NOT_A_LOAD:
                continue
            spec = (edge.get('specs') or [kind])[0]
            if not isinstance(spec, str):
                spec = kind if isinstance(kind, str) else 'unknown'
            line = (edge.get('lines') or [0])[0]
            line = line if isinstance(line, int) and not isinstance(line, bool) else 0
            if edge.get('external') or target not in files:
                # code-graph files a project import that resolves to nothing under
                # "external" too, so it stays flaggable.
                graph.raw[source].append(('relative' if spec.startswith('.') else 'package',
                                          spec, None, True, line, False))
                continue
            graph.raw[source].append(('absolute', spec, target, True, line, False))
            if target in graph.program:  # tests are no dependency of the program
                graph.edges[source].add(target)
            for symbol in edge.get('symbols') or []:
                if isinstance(symbol, dict) and isinstance(symbol.get('name'), str) and symbol['name'] != '*':
                    graph.imported_names.setdefault((source, target), set()).add(symbol['name'])
        graph.exported = {i: set(n.get('exports') or []) for i, n in nodes.items()
                          if i in files and n.get('exports')}
        graph.has_symbols = bool(graph.exported)
        graph._cache = {}
        graph._finish(tree)
        return graph

    @classmethod
    def from_edges(cls, edges, entrypoints=None):
        """A graph supplied from outside: [[importer, imported], ...] with optional entrypoints."""
        graph = cls.__new__(cls)
        graph.files = {f for edge in edges for f in edge}
        graph.index, graph.raw, graph.aliases = {}, {}, []
        graph.tops = {f.split('/')[0] for f in graph.files}
        graph.program = set(graph.files)
        graph.edges = {f: set() for f in graph.files}
        graph.exported, graph.imported_names, graph.has_symbols = {}, {}, False
        graph._cache = {}
        for edge in edges:
            if (not isinstance(edge, (list, tuple)) or len(edge) != 2
                    or any(not isinstance(x, str) for x in edge)):
                raise ContractError('BAD_EDGE: ' + repr(edge))
            graph.edges[edge[0]].add(edge[1])
        graph.entrypoints_given = sorted(set(entrypoints) & graph.files) if entrypoints else None
        graph._finish(None)
        return graph

    def _link(self):
        """importers[module]: the program modules that import it directly."""
        self.importers = {}
        for importer in sorted(self.program):
            for target in self.edges.get(importer, ()):
                self.importers.setdefault(target, set()).add(importer)

    def _symbols(self, tree):
        """Exported symbols and named needs, from the sources (built-in scan)."""
        self.exported, self.imported_names = {}, {}
        if tree:
            for rel in sorted(self.files):
                text = tree.get(rel)
                if text is None:
                    continue
                if rel.endswith('.py'):
                    self.exported[rel] = python_exports(text)
                    for target, names in python_needed(rel, text, self.files, self.index).items():
                        self.imported_names.setdefault((rel, target), set()).update(names)
                else:
                    self.exported[rel] = js_exports(text)
                    for target, names in js_needed(rel, text, self.files).items():
                        self.imported_names.setdefault((rel, target), set()).update(names)
        self.has_symbols = bool(self.exported)

    def _finish(self, tree):
        self._cache = {}
        self._link()
        tops = sorted(f for f in self.program if not self.importers.get(f))
        if getattr(self, 'entrypoints_given', None) is not None:
            scripts, self.unimported = self.entrypoints_given, []
        elif tree is not None:
            cache = getattr(self, '_cache', None) or {}
            py_tops = [f for f in tops if f.endswith('.py')]
            other_tops = [f for f in tops if not f.endswith('.py')]
            py_scripts = [f for f in py_tops if PurePosixPath(f).name in PY_SCRIPTS
                          or has_main_guard(f, tree, cache)]
            # Only apply the Python __main__ heuristic to Python modules so a lone
            # helper script never hijacks non-Python entrypoints in mixed repos.
            scripts = sorted(other_tops + (py_scripts or py_tops)) if other_tops else py_scripts
            # A Python module with no main guard that nothing imports is public API or dead
            # code: it is no user of anything, so it does not dilute the ratios.
            self.unimported = [f for f in tops if f not in scripts]
        else:
            scripts, self.unimported = [], []
        entries = scripts or tops
        if not entries and self.program:
            # A pure import cycle (every module imported, nothing imports it from
            # outside) has no entry module: the cycle as a whole is what loads, so
            # it is treated as one entry unit instead of crashing on empty ratios.
            entries = sorted(self.program)
        self._reach(entries)
        self._resolution()

    def _reach(self, entries):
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

    def _resolution(self):
        """Every import into a category, and the ones this scan cannot see.

        `external` is whatever this scan has no right to call a project import: a
        package, or an absolute name whose first component is not one of the
        project's. Keeping it out of `project_unresolved` is what makes that
        number worth reading.
        """
        counts = dict.fromkeys(CATEGORIES, 0)
        blind = []
        for importer, imports in sorted(self.raw.items()):
            for kind, spec, target, flag, line, guarded in imports:
                if target is not None:
                    counts['resolved'] += 1
                    continue
                if spec == NON_LITERAL:
                    counts['dynamic_unresolved'] += 1
                    blind.append({'file': importer, 'line': line, 'reason': 'import() without a literal path'})
                elif kind == 'ambiguous':
                    counts['ambiguous'] += 1
                    blind.append({'file': importer, 'line': line, 'spec': spec, 'reason': 'two modules share this name'})
                elif guarded:
                    counts['optional'] += 1
                elif kind == 'package':
                    counts['external'] += 1  # from code-graph: a package, or an import that resolves to nothing
                elif flag:
                    counts['project_unresolved'] += 1
                    blind.append({'file': importer, 'line': line, 'spec': spec, 'reason': 'project import that does not resolve'})
                else:
                    counts['external'] += 1
        self.resolution = counts
        self.blind_spots = blind[:MAX_BLIND_SPOTS]
        self.unresolved = counts['project_unresolved'] + counts['ambiguous']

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
                per_file[module] = {'grade': 'UNKNOWN', 'reason': 'not a module of this graph'}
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

    def cycles(self):
        """Return sorted circular import strongly connected components (Tarjan, iterative O(V+E))."""
        index_counter = 0
        index = {}
        lowlink = {}
        on_stack = set()
        stack = []
        sccs = []
        nodes = sorted(self.files)
        for start in nodes:
            if start in index:
                continue
            call_stack = [(start, iter(sorted(self.edges.get(start, ()))))]
            index[start] = lowlink[start] = index_counter
            index_counter += 1
            stack.append(start)
            on_stack.add(start)
            while call_stack:
                v, it = call_stack[-1]
                try:
                    w = next(it)
                    if w not in self.files:
                        continue
                    if w not in index:
                        index[w] = lowlink[w] = index_counter
                        index_counter += 1
                        stack.append(w)
                        on_stack.add(w)
                        call_stack.append((w, iter(sorted(self.edges.get(w, ())))))
                    elif w in on_stack:
                        if index[w] < lowlink[v]:
                            lowlink[v] = index[w]
                except StopIteration:
                    call_stack.pop()
                    if call_stack:
                        parent = call_stack[-1][0]
                        if lowlink[v] < lowlink[parent]:
                            lowlink[parent] = lowlink[v]
                    if lowlink[v] == index[v]:
                        comp = []
                        while True:
                            w = stack.pop()
                            on_stack.remove(w)
                            comp.append(w)
                            if w == v:
                                break
                        if len(comp) > 1 or (len(comp) == 1 and comp[0] in self.edges.get(comp[0], ())):
                            sccs.append(sorted(comp))
        return sorted(sccs)


def unresolved_internals(before, after):
    """(broken, new): project imports at the tip that do not resolve.

    broken: imports that resolved at the baseline and no longer do, so a module
    that used to load no longer does. new: imports the branch added that point
    inside the project and do not resolve. Only `broken` is a regression: a new
    one may be a guarded optional import, which looks the same as a typo until
    the compile gate runs.
    """
    old = {(importer, spec): target for importer, imports in before.raw.items()
           for kind, spec, target, flag, line, guarded in imports if spec != NON_LITERAL}
    broken, new = [], []
    for importer in sorted(after.raw):
        for kind, spec, target, flag, line, guarded in after.raw[importer]:
            if spec == NON_LITERAL:
                continue
            key = (importer, spec)
            # The baseline decides: if this import resolved there and resolves to
            # nothing at the tip, a module no longer loads — even when the tip's
            # own scan files it under 'external' (a deletion drops the flag).
            was = old.get(key)
            if was is not None and target is None:
                broken.append({'importer': importer, 'spec': spec, 'resolved_to': was, 'line': line})
            elif was is None and target is None and flag:
                new.append({'importer': importer, 'spec': spec, 'line': line})
    return broken, new


def broken_references(before, after):
    """(broken, evaluated): symbols a branch stopped exporting while another
    module still imports them by name (`from X import symbol`, named imports,
    code-graph edge symbols).

    A candidate, never a verdict: dynamic dispatch, getattr and star-imports
    are invisible to this comparison, so only the compile gate confirms.
    evaluated is False when neither graph carries symbol information
    (a --graph of plain edges), and the answer is then simply unknown.
    """
    if not (before.has_symbols and after.has_symbols):
        return [], False
    merged = {}
    for (importer, target), names in sorted(after.imported_names.items()):
        gone = before.exported.get(target, set()) - after.exported.get(target, set())
        for symbol in names & gone:
            merged.setdefault((target, symbol), set()).add(importer)
    broken = [{'module': module, 'symbol': symbol, 'consumers': sorted(consumers)}
              for (module, symbol), consumers in sorted(merged.items())]
    return broken, True


def summary(graph, threshold=KERNEL_THRESHOLD, limitations=LIMITATIONS):
    derived = bool(graph.files)
    return {'status': 'DERIVED' if derived else 'UNVERIFIED',
            'reason': None if derived else 'no module found: nothing is inferred',
            'modules': len(graph.files),
            'edges': sum(len(targets) for targets in graph.edges.values()),
            'resolution': graph.resolution, 'blind_spots': graph.blind_spots,
            'entrypoints': [{'file': f, 'reaches': len(graph.parents[f])} for f in graph.entries],
            'unimported': graph.unimported,
            'cycles': graph.cycles(),
            'kernel': [{'module': f, 'entrypoints': round(ratio, 3), 'dependents': len(graph.dependents(f))}
                       for f, ratio in graph.kernel(threshold).items()],
            'limitations': limitations}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument('--repo', help='directory whose sources are read as they are')
    source.add_argument('--graph', help='JSON with "edges": [[importer, imported], ...] and optional "entrypoints"')
    source.add_argument('--code-graph', help='graph.json written by devcicm/code-graph')
    source.add_argument('--run-code-graph', help='path to code-graph analyze.mjs: runs it on --repo (executes node)')
    ap.add_argument('--change', action='append', default=[], help='file to measure; repeatable')
    ap.add_argument('--kernel-threshold', type=float, default=KERNEL_THRESHOLD)
    a = ap.parse_args()
    try:
        if a.graph:
            document = json.loads(Path(a.graph).read_text(encoding='utf-8'))
            graph, limitations = Graph.from_edges(document['edges'], document.get('entrypoints')), LIMITATIONS
        elif a.code_graph:
            graph = Graph.from_code_graph(json.loads(Path(a.code_graph).read_text(encoding='utf-8')))
            limitations = LIMITATIONS + CODE_GRAPH_LIMITATIONS
        elif a.run_code_graph:
            graph, limitations = code_graph_of(a.repo, a.run_code_graph), LIMITATIONS + CODE_GRAPH_LIMITATIONS
        else:
            graph, limitations = Graph(load_tree(Path(a.repo))), LIMITATIONS
        if not 0 < a.kernel_threshold <= 1:
            raise Blocked('INVALID_KERNEL_THRESHOLD')
        result = summary(graph, a.kernel_threshold, limitations)
        if a.change:
            result['impact'] = graph.impact(a.change, a.kernel_threshold)
    except (Blocked, Denied, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'DERIVED' else 1


if __name__ == '__main__':
    sys.exit(main())
