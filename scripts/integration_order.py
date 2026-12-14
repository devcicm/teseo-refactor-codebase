#!/usr/bin/env python3
"""Teseo v2.5: propose an integration order for branches refactored in parallel.

The kernel is not declared: it is what (almost) every entry module of the
baseline imports, derived by impact_graph.py from the code itself. For each
branch the proposal says how critical its change is (what reaches it), its span
and trace, and whether it leaves a project import unresolved.

Read-only. Nothing is merged into the repository: conflicts are simulated with
'git merge-tree' against a throwaway object directory, and sources are read
with 'git archive'. The output is a proposal with its reasons, for the
coordinator to approve. After every batch it must compile, run the assertions
and re-pin the remaining worktrees to the new verified commit.
"""
from __future__ import annotations
import argparse
import heapq
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parent))
from git_guard import (GIT_TIMEOUT, PATCH_SAFETY, TRUSTED_GIT, Blocked, git, git_command,
                       git_environment)
from path_policy import authorized, components, Denied
from impact_graph import (CODE_GRAPH_LIMITATIONS, KERNEL_THRESHOLD, LIMITATIONS, MAX_TRACES,
                          Graph as ImportGraph, broken_references, code_graph_from_git,
                          from_git as sources_of, unresolved_internals)

TOKEN = re.compile(r'[A-Za-z_][A-Za-z0-9_]{2,}')
SHORT_TOKEN = re.compile(r'[A-Za-z_][A-Za-z0-9_]{1,}')
# identifiers so common that coupling on them is noise, not signal;
# 'id' is deliberately NOT in the stoplist: id -> identifier renames are canonical
SHORT_STOP = {'if', 'in', 'is', 'it', 'to', 'of', 'as', 'by', 'or', 'on', 'do', 'an',
              'at', 'be', 'so', 'no', 'up', 'us', 'we', 'my', 'he', 'me'}
MERGE_TREE_WRITE_TREE = (2, 40)   # git merge-tree --write-tree --merge-base appeared here
GATE = ['compile',
        'assertions: run the invariant contract and the error contracts on the golden flows',
        'smoke test of the critical flows',
        'if green: this is the new verified commit; re-pin lastVerifiedCommit and the '
        'expectedBefore hashes of the remaining worktrees. If red: the last batch is the '
        'culprit; never advance the baseline']


def git_version(repo):
    found = re.search(r'(\d+)\.(\d+)\.(\d+)', git(repo, '--version'))
    return tuple(int(n) for n in found.groups()) if found else (0, 0, 0)


def changed_files(repo, baseline, branch):
    """{path: status letter} of what the branch did since it left the baseline."""
    tokens = git(repo, 'diff', *PATCH_SAFETY, '--name-status', '-z', f'{baseline}...{branch}').split('\0')
    files = {}
    index = 0
    while index + 1 < len(tokens) and tokens[index]:
        status, path = tokens[index], tokens[index + 1]
        # git puts the OLD path first, the NEW path second (R100\0old\0new\0):
        # both belong to the change, and the surviving path is the one other
        # branches overlap with. Recording only the old path hid rename/modify
        # conflicts and mis-scored the kernel.
        files[path] = status[0]
        if status[0] in 'RC' and index + 2 < len(tokens):
            files[tokens[index + 2]] = status[0]
        index += 3 if status[0] in 'RC' else 2
    return files


def token_delta(repo, baseline, branch):
    """Identifiers a branch stops using and identifiers it starts using (heuristic)."""
    diff = git(repo, 'diff', *PATCH_SAFETY, '--unified=0', '--no-color', f'{baseline}...{branch}')
    removed, added = set(), set()
    for line in diff.splitlines():
        # file headers are exactly '+++ b/...' / '--- a/...'; a content line like
        # '++++ titulo' starts with four pluses and must stay in the sets
        if line.startswith('+++ ') and not line.startswith('++++'):
            continue
        if line.startswith('--- ') and not line.startswith('----'):
            continue
        if line.startswith('+'):
            added.update(TOKEN.findall(line))
            added.update(t for t in SHORT_TOKEN.findall(line) if t not in SHORT_STOP)
        elif line.startswith('-'):
            removed.update(TOKEN.findall(line))
            removed.update(t for t in SHORT_TOKEN.findall(line) if t not in SHORT_STOP)
    return removed - added, added - removed


def is_core(path, patterns):
    try:
        authorized(path, patterns)
    except Denied:
        return False
    return True


class MergeSimulation:
    """Merge branches onto a throwaway tree; new objects go to a temporary directory."""

    def __init__(self, repo, baseline):
        self.repo, self.baseline = repo, baseline
        self.temp = tempfile.mkdtemp(prefix='teseo-merge-')
        common = git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        self.env = git_environment()
        self.env['GIT_OBJECT_DIRECTORY'] = self.temp
        self.env['GIT_ALTERNATE_OBJECT_DIRECTORIES'] = str(Path(common) / 'objects')
        self.tree = git(repo, 'rev-parse', f'{baseline}^{{tree}}')

    def merge(self, branch):
        """Return (clean, conflicting paths)."""
        if not TRUSTED_GIT:
            raise Blocked('TRUSTED_GIT_UNAVAILABLE')
        command = git_command(self.repo) + ['merge-tree', '--write-tree', '--name-only', '-z',
                                            '--no-messages', f'--merge-base={self.baseline}',
                                            self.tree, branch]
        try:
            process = subprocess.run(command, capture_output=True, env=self.env, check=False,
                                     timeout=GIT_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            raise Blocked('GIT_TIMEOUT: merge-tree') from exc
        fields = process.stdout.split(b'\0')
        if process.returncode in (0, 1) and fields and fields[0]:
            self.tree = fields[0].decode()
            conflicts = [f.decode('utf-8', 'replace') for f in fields[1:] if f]
            return not conflicts, conflicts
        raise Blocked('merge-tree failed: ' + process.stderr.decode('utf-8', 'replace')[:300])

    def close(self):
        shutil.rmtree(self.temp, ignore_errors=True)


def propose_order(branches, core, related, declared):
    """Declared constraints first, then the core, then the least coupled, then by name.

    Defense in depth: plan() validates before calling, but this is a public API."""
    if not all(isinstance(branch, str) for branch in branches):
        raise Blocked('BRANCHES_MUST_BE_STRINGS')
    branch_set = set(branches)
    seen_pairs = set()
    deduped = []
    for first, second in declared:
        if first == second:
            raise Blocked('SELF_DEPENDENCY')
        if first not in branch_set or second not in branch_set:
            raise Blocked(f'UNKNOWN_BRANCH_IN_DECLARED:{first}->{second}')
        if (first, second) not in seen_pairs:
            seen_pairs.add((first, second))
            deduped.append((first, second))  # a repeated constraint is a typo, not a cycle
    declared = deduped
    waiting_for = {b: set() for b in branches}
    unlocks = {b: [] for b in branches}
    for before, after in declared:
        waiting_for[after].add(before)
        unlocks[before].append(after)
    rank = lambda b: (not core[b], len(related[b]), b)  # noqa: E731
    ready = [(rank(b), b) for b in branches if not waiting_for[b]]
    heapq.heapify(ready)
    order = []
    while ready:
        _, branch = heapq.heappop(ready)
        order.append(branch)
        for other in unlocks[branch]:
            waiting_for[other].discard(branch)
            if not waiting_for[other]:
                heapq.heappush(ready, (rank(other), other))
    if len(order) != len(branches):
        raise Blocked('DEPENDENCY_CYCLE: ' + ', '.join(sorted(set(branches) - set(order))))
    return order


def propose_batches(order, core, related):
    """Only branches independent of everything share a batch.

    A core change, a branch with a detected relation and a declared constraint are
    each verified alone: when the gate turns red, the culprit is the batch itself.
    """
    batches, closed = [], []
    for branch in order:
        if core[branch] or related[branch] or not batches or closed[-1]:
            batches.append([branch])
            closed.append(bool(core[branch] or related[branch]))
        else:
            batches[-1].append(branch)
    return batches


def criticality(impact, broken, refs=()):
    """What a change can do to the program, from what reaches it."""
    if broken:
        return 'BREAKS_IMPORT'
    if refs:
        return 'BREAKS_REFERENCE'
    return impact['grade']   # KERNEL, SHARED, LOCAL, ISOLATED or UNKNOWN


def kernel_report(graph, threshold, source, limitations=LIMITATIONS):
    derived = bool(graph.files)
    return {'status': 'DERIVED' if derived else 'UNVERIFIED',
            'reason': None if derived else 'no module found: nothing is inferred',
            'source': source, 'threshold': threshold, 'modules': len(graph.files),
            # What the scan could not see is part of the result: a kernel derived from
            # ten unresolved dynamic imports is weaker than one derived from none.
            'resolution': graph.resolution, 'blind_spots': graph.blind_spots,
            'entrypoints': [{'file': f, 'reaches': len(graph.parents[f])} for f in graph.entries],
            'unimported': graph.unimported,
            'kernel': [{'module': f, 'entrypoints': round(ratio, 3), 'dependents': len(graph.dependents(f))}
                       for f, ratio in graph.kernel(threshold).items()],
            'limitations': list(limitations)}


def _module_specs_for(path: str) -> set[str]:
    """Candidate import specifiers that could refer to a newly added source file."""
    p = PurePosixPath(path)
    specs = {path}
    no_ext = str(p.with_suffix(''))
    specs.add(no_ext)
    specs.add('./' + no_ext)
    specs.add('./' + p.stem)
    if p.suffix == '.py':
        parts = list(p.with_suffix('').parts)
        if parts and parts[-1] == '__init__':
            parts = parts[:-1]
        if parts:
            specs.add('.'.join(parts))
            if len(parts) == 1:
                specs.add(parts[0])
    return specs


def _matches_added_module(importer: str, spec: str, added_index: dict[str, set[str]]) -> list[str]:
    """Return newly added files from another branch that could satisfy an unresolved import spec."""
    if not isinstance(spec, str) or not spec:
        return []
    hits = set()
    if spec in added_index:
        hits.update(added_index[spec])
    if '.' in spec and not spec.startswith('.'):
        parent_spec = spec.rsplit('.', 1)[0]
        if parent_spec in added_index:
            hits.update(added_index[parent_spec])
    if spec.startswith('./') or spec.startswith('../'):
        base_dir = PurePosixPath(importer).parent
        rel = base_dir / spec
        parts = []
        valid = True
        for seg in rel.parts:
            if seg == '..':
                if not parts:
                    valid = False
                    break
                parts.pop()
            elif seg not in ('', '.'):
                parts.append(seg)
        if valid and parts:
            norm = '/'.join(parts)
            if norm in added_index:
                hits.update(added_index[norm])
    return sorted(hits)


def branch_impact(graph, kernel_files, changed, threshold, tip=None):
    """What a branch does to the program.

    Span: which entry modules reach the change, how many modules depend on it and
    how deep. Trace: one import chain per entry module. kernel_files lists the
    changed files that are kernel (derived from the imports, or declared). With
    the branch's own graph (tip) it also says which project imports stopped
    resolving, which exported symbols disappeared while another module still
    imports them by name, and which entry modules would stop loading because of
    the imports.
    """
    impact = graph.impact(sorted(changed), threshold)
    report = {'criticality': impact['grade'],
              'kernel_files': sorted(set(kernel_files)),
              'span': impact['span'], 'trace': impact['trace'], 'trace_truncated': impact['trace_truncated'],
              'per_file': impact['per_file'],
              'broken_imports': None, 'new_unresolved_imports': None, 'stops_loading': None, 'unusable': None,
              'broken_references': None}
    if tip is not None:
        broken, new = unresolved_internals(graph, tip)
        down = set()
        for item in broken:
            down.update(tip.risks({item['importer']}))
        report['broken_imports'] = [{**item, 'takes_down': tip.risks({item['importer']})} for item in broken]
        report['new_unresolved_imports'] = new[:MAX_TRACES]
        report['stops_loading'] = sorted(down)
        # Unusable: an import that no longer resolves sits on the path of every entry module.
        report['unusable'] = bool(broken) and bool(tip.entries) and len(down) == len(tip.entries)
        refs, symbol_checks = broken_references(graph, tip)
        report['broken_references'] = refs
        report['symbol_checks'] = symbol_checks  # False: the graphs carry no symbol information
        report['criticality'] = criticality(impact, broken, refs)
    return report


def plan(repo, baseline, branches, core_patterns=(), before=(), graph=None, threshold=KERNEL_THRESHOLD,
         code_graph=None, analyzer=None):
    """Propose an integration order. One of three sources builds the graph:
    the built-in scan (default), a graph.json from code-graph (baseline only),
    or code-graph itself run on the baseline and on every branch tip (opt-in:
    it executes node and the analyzer the caller names).
    """
    branches = list(branches)
    repo = Path(repo).resolve()
    if not branches or len(set(branches)) != len(branches):
        raise Blocked('BRANCHES_MISSING_OR_REPEATED')
    core_patterns = list(core_patterns)
    for pattern in core_patterns:
        components(pattern)  # syntax only: the glob has to be a canonical path pattern
    if not 0 < threshold <= 1:
        raise Blocked('INVALID_KERNEL_THRESHOLD')
    if not all(isinstance(branch, str) for branch in branches):
        raise Blocked('BRANCHES_MUST_BE_STRINGS')
    declared = []
    for first, second in before:
        if first not in branches or second not in branches:
            raise Blocked('BEFORE_REFERENCES_UNKNOWN_BRANCH')
        if first == second:
            raise Blocked('SELF_DEPENDENCY')
        if (first, second) not in declared:
            declared.append((first, second))  # a repeated constraint is a typo, not a cycle

    changes = {b: changed_files(repo, baseline, b) for b in branches}
    deltas = {b: token_delta(repo, baseline, b) for b in branches}
    # The kernel is what (almost) every entry module of the baseline imports: it
    # comes from the code, not from directories someone has to name.
    if sum(source is not None for source in (graph, code_graph, analyzer)) > 1:
        raise Blocked('ONE_GRAPH_SOURCE_AT_A_TIME')
    if graph is not None:
        base, tips, source, limits = graph, False, 'external graph', LIMITATIONS
    elif code_graph is not None:
        base = ImportGraph.from_code_graph(code_graph)
        tips, source, limits = False, 'code-graph graph.json (baseline only)', LIMITATIONS + CODE_GRAPH_LIMITATIONS
    elif analyzer is not None:
        base = code_graph_from_git(repo, baseline, analyzer)
        tips, source = True, 'code-graph run on the baseline and on every branch tip'
        limits = LIMITATIONS + CODE_GRAPH_LIMITATIONS
    else:
        base, tips, source, limits = ImportGraph(sources_of(repo, baseline)), True, 'built-in scan of the baseline', LIMITATIONS
    kernel = base.kernel(threshold)
    derived_kernel = {b: sorted(p for p in changes[b] if p in kernel) for b in branches}
    declared_matched = {b: sorted(p for p in changes[b] if is_core(p, core_patterns)) for b in branches}
    core = {b: derived_kernel[b] + declared_matched[b] for b in branches}
    relations = []
    related = {b: set() for b in branches}   # never share a batch
    coupled = {b: set() for b in branches}   # detected coupling only, used to rank
    for i, a in enumerate(branches):
        for b in branches[i + 1:]:
            overlap = sorted(set(changes[a]) & set(changes[b]))
            b_needs = sorted(deltas[b][1] & deltas[a][0])  # b starts using what a stops using
            a_needs = sorted(deltas[a][1] & deltas[b][0])
            if overlap or b_needs or a_needs:
                relation = {'a': a, 'b': b}
                if overlap:
                    relation['overlap'] = overlap
                if b_needs:
                    relation['b_starts_using_what_a_removes'] = b_needs
                if a_needs:
                    relation['a_starts_using_what_b_removes'] = a_needs
                relations.append(relation)
                related[a].add(b)
                related[b].add(a)
                coupled[a].add(b)
                coupled[b].add(a)
    for a, b in declared:
        related[a].add(b)
        related[b].add(a)

    # Span, trace and broken imports per branch. A branch's own graph is read
    # from its tip when the source can produce it; an imported graph.json says
    # nothing about the tips, so no import is called broken.
    def tip_of(branch):
        if not tips:
            return None
        return code_graph_from_git(repo, branch, analyzer) if analyzer else ImportGraph(sources_of(repo, branch))
    tip_graphs = {b: tip_of(b) for b in branches}
    impact = {b: branch_impact(base, core[b], changes[b], threshold, tip_graphs[b]) for b in branches}

    # Greenfield / new-module cross-branch coupling: if branch B has an unresolved
    # import matching a new file added by branch A (absent from baseline), A and B
    # are coupled and A integrates before B in separate batches.
    inferred_order = list(declared)
    if tips:
        added_by_branch = {b: set(changes[b]) - set(base.files) for b in branches}
        added_index_by_branch = {}
        for b, added_files in added_by_branch.items():
            idx: dict[str, set[str]] = {}
            for path in added_files:
                for sp in _module_specs_for(path):
                    idx.setdefault(sp, set()).add(path)
            added_index_by_branch[b] = idx
        cross_pairs = []
        for b in branches:
            tg = tip_graphs[b]
            if tg is None:
                continue
            for a in branches:
                if a == b or not added_by_branch[a]:
                    continue
                matched = set()
                for importer, imports in tg.raw.items():
                    for _kind, spec, target, _flag, _line, _guarded in imports:
                        if target is None:
                            matched.update(_matches_added_module(importer, spec, added_index_by_branch[a]))
                if matched:
                    cross_pairs.append((a, b, sorted(matched)))
        for a, b, matched in cross_pairs:
            relations.append({'a': a, 'b': b, 'b_imports_new_module_from_a': matched})
            related[a].add(b)
            related[b].add(a)
            coupled[a].add(b)
            coupled[b].add(a)
        cross_edges = {(a, b) for a, b, _ in cross_pairs}
        for a, b, _ in cross_pairs:
            if (b, a) not in cross_edges and (b, a) not in inferred_order and (a, b) not in inferred_order:
                inferred_order.append((a, b))

    critical = {b: bool(core[b]) or impact[b]['criticality'] in ('KERNEL', 'BREAKS_IMPORT', 'BREAKS_REFERENCE')
                for b in branches}
    order = propose_order(branches, critical, coupled, inferred_order)
    batches = propose_batches(order, critical, related)
    reasons = {}
    for branch in branches:
        notes = []
        found = impact[branch]
        derived = derived_kernel[branch]
        declared_files = declared_matched[branch]  # not `declared`: that is the order-constraint list
        reached = f"{found['span']['entrypoints']} of {found['span']['of']} entry modules"
        if derived:
            notes.append(f"KERNEL: {', '.join(derived)} reached by {reached}")
        if declared_files:
            notes.append('declared core: ' + ', '.join(declared_files))
        if found['criticality'] == 'BREAKS_IMPORT':
            notes.append(f"leaves {len(found['broken_imports'])} project import(s) unresolved; "
                         f"stops loading: {', '.join(found['stops_loading']) or 'nothing reachable'}")
            if found['unusable']:
                notes.append('every entry module stops loading: the program would be unusable')
        elif found['criticality'] == 'BREAKS_REFERENCE':
            for ref in found['broken_references']:
                notes.append(f"removes symbol {ref['symbol']} of {ref['module']}, still imported by "
                             f"{', '.join(ref['consumers'])}: compile will tell")
        elif not derived and found['criticality'] in ('KERNEL', 'SHARED'):
            notes.append(f"reached by {reached} ({found['criticality']})")
        if found.get('new_unresolved_imports'):
            notes.append(f"adds {len(found['new_unresolved_imports'])} unresolved new import(s): compile will tell")
        for a, b in declared:
            if b == branch:
                notes.append(f'declared after {a}')
            if a == branch:
                notes.append(f'declared before {b}')
        overlap = sorted(r['a'] if r['b'] == branch else r['b'] for r in relations
                         if 'overlap' in r and branch in (r['a'], r['b']))
        if overlap:
            notes.append('overlaps with ' + ', '.join(overlap))
        for r in relations:
            if r['b'] == branch and 'b_starts_using_what_a_removes' in r:
                notes.append('starts using what ' + r['a'] + ' removes: compile will tell')
            if r['a'] == branch and 'a_starts_using_what_b_removes' in r:
                notes.append('starts using what ' + r['b'] + ' removes: compile will tell')
            if r['a'] == branch and 'b_starts_using_what_a_removes' in r:
                notes.append('removes what ' + r['b'] + ' starts using: compile will tell')
            if r['b'] == branch and 'a_starts_using_what_b_removes' in r:
                notes.append('removes what ' + r['a'] + ' starts using: compile will tell')
            if r['b'] == branch and 'b_imports_new_module_from_a' in r:
                notes.append(f"imports new module(s) from {r['a']} ({', '.join(r['b_imports_new_module_from_a'])}): integrate {r['a']} first")
            if r['a'] == branch and 'b_imports_new_module_from_a' in r:
                notes.append(f"adds new module(s) imported by {r['b']} ({', '.join(r['b_imports_new_module_from_a'])})")
        reasons[branch] = notes or ['independent of every other branch']

    version = git_version(repo)
    simulation = {'status': 'NOT_TESTED',
                  'reason': f'git {version[0]}.{version[1]}: merge-tree --write-tree --merge-base needs 2.40'}
    if version >= MERGE_TREE_WRITE_TREE:
        baseline_oid = git(repo, 'rev-parse', '--verify', f'{baseline}^{{commit}}')
        merger = MergeSimulation(repo, baseline_oid)
        try:
            steps = []
            for number, batch in enumerate(batches, 1):
                for branch in batch:
                    if git(repo, 'merge-base', baseline_oid, branch) != baseline_oid:
                        # A rebased branch does not descend from the baseline:
                        # simulating with a forced merge-base silently dropped
                        # the baseline's own changes (false clean, git-verified).
                        steps.append({'batch': number, 'branch': branch, 'clean': None,
                                      'conflicts': ['BASELINE_DIVERGED: not simulated; rebase onto the baseline first']})
                        continue
                    clean, conflicts = merger.merge(branch)
                    steps.append({'batch': number, 'branch': branch, 'clean': clean,
                                  'conflicts': conflicts})
            simulation = {'status': 'SIMULATED', 'steps': steps,
                          'clean': all(step['clean'] for step in steps)}
        finally:
            merger.close()
    return {'status': 'PROPOSAL', 'baseline': baseline, 'branches': list(branches),
            'kernel': kernel_report(base, threshold, source, limits),
            'changes': changes, 'core': core, 'core_patterns': core_patterns,
            'impact': impact, 'relations': relations, 'order': order, 'batches': batches, 'reasons': reasons,
            'simulation': simulation, 'gate': GATE,
            'limitations': ['Advisory only: the coordinator approves the order and performs the integration',
                            'The kernel is derived from static imports: a dynamic import or an alias the scan cannot see hides a dependency',
                            'Symbol-level break detection is a heuristic (attribute access, dynamic dispatch and star-imports are invisible): it prioritizes the compile gate, it never replaces it',
                            'A graph.json imported with --code-graph knows the baseline only: no import is reported as broken for a branch',
                            'A module is critical by what reaches it, not by what the change does to it: the gate after every batch is not optional',
                            'Identifier overlap is a textual heuristic: it yields candidates, not confirmed conflicts',
                            'Files marked export-ignore in .gitattributes are not in the graph: git archive leaves them out']}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--repo', required=True)
    ap.add_argument('--baseline', required=True, help='commit every branch started from')
    ap.add_argument('--branches', required=True, help='comma-separated branch names')
    ap.add_argument('--core-paths', help='file with one glob per line: added to the kernel derived from the code')
    ap.add_argument('--before', action='append', default=[], help='A,B: A must integrate before B')
    ap.add_argument('--graph', help='JSON with "edges": [[importer, imported], ...] and optional "entrypoints"; '
                                    'replaces the import scan of the baseline')
    ap.add_argument('--code-graph', help='graph.json written by devcicm/code-graph (analyze.mjs --externals); '
                                        'baseline only, any language it reads')
    ap.add_argument('--run-code-graph', help='path to code-graph analyze.mjs: runs it on the baseline and on every '
                                           'branch tip (executes node and that analyzer)')
    ap.add_argument('--kernel-threshold', type=float, default=KERNEL_THRESHOLD,
                    help='share of entry modules that must reach a module for it to be kernel (default 0.9)')
    a = ap.parse_args()
    try:
        patterns = []
        if a.core_paths:
            patterns = [line.strip() for line in Path(a.core_paths).read_text(encoding='utf-8').splitlines()
                        if line.strip() and not line.startswith('#')]
        before = [tuple(item.split(',', 1)) for item in a.before if item]
        graph = None
        if a.graph:
            document = json.loads(Path(a.graph).read_text(encoding='utf-8'))
            graph = ImportGraph.from_edges(document['edges'], document.get('entrypoints'))
        code_graph = json.loads(Path(a.code_graph).read_text(encoding='utf-8')) if a.code_graph else None
        result = plan(a.repo, a.baseline, [b for b in a.branches.split(',') if b], patterns, before,
                      graph, a.kernel_threshold, code_graph, a.run_code_graph)
    except (Blocked, Denied, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError,
            RecursionError, AttributeError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
