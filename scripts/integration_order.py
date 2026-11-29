#!/usr/bin/env python3
"""Teseo v2.5: propose an integration order for branches refactored in parallel.

Read-only. Nothing is merged into the repository: conflicts are simulated with
'git merge-tree' against a throwaway object directory. The output is a proposal
with its reasons, for the coordinator to approve. After every batch it must
compile, run the assertions and re-pin the remaining worktrees to the new
verified commit.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parent))
from git_guard import (GIT_TIMEOUT, PATCH_SAFETY, TRUSTED_GIT, Blocked, git, git_command,
                       git_environment)
from path_policy import authorized, components, Denied

TOKEN = re.compile(r'[A-Za-z_][A-Za-z0-9_]{2,}')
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
        files[path] = status[0]
        index += 3 if status[0] in 'RC' else 2  # a rename or copy carries the old path too
    return files


def token_delta(repo, baseline, branch):
    """Identifiers a branch stops using and identifiers it starts using (heuristic)."""
    diff = git(repo, 'diff', *PATCH_SAFETY, '--unified=0', '--no-color', f'{baseline}...{branch}')
    removed, added = set(), set()
    for line in diff.splitlines():
        if line.startswith(('+++', '---')):
            continue
        if line.startswith('+'):
            added.update(TOKEN.findall(line))
        elif line.startswith('-'):
            removed.update(TOKEN.findall(line))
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
    """Declared constraints first, then the core, then the least coupled, then by name."""
    waiting_for = {b: set() for b in branches}
    unlocks = {b: [] for b in branches}
    for before, after in declared:
        waiting_for[after].add(before)
        unlocks[before].append(after)
    rank = lambda b: (not core[b], len(related[b]), b)  # noqa: E731
    ready = sorted((b for b in branches if not waiting_for[b]), key=rank)
    order = []
    while ready:
        branch = ready.pop(0)
        order.append(branch)
        for other in unlocks[branch]:
            waiting_for[other].discard(branch)
            if not waiting_for[other]:
                ready.append(other)
        ready.sort(key=rank)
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


def plan(repo, baseline, branches, core_patterns=(), before=()):
    repo = Path(repo).resolve()
    if not branches or len(set(branches)) != len(branches):
        raise Blocked('BRANCHES_MISSING_OR_REPEATED')
    core_patterns = list(core_patterns)
    for pattern in core_patterns:
        components(pattern)  # syntax only: the glob has to be a canonical path pattern
    declared = []
    for first, second in before:
        if first not in branches or second not in branches:
            raise Blocked('BEFORE_REFERENCES_UNKNOWN_BRANCH')
        declared.append((first, second))

    changes = {b: changed_files(repo, baseline, b) for b in branches}
    deltas = {b: token_delta(repo, baseline, b) for b in branches}
    core = {b: sorted(p for p in changes[b] if is_core(p, core_patterns)) for b in branches}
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

    order = propose_order(branches, core, coupled, declared)
    batches = propose_batches(order, core, related)
    reasons = {}
    for branch in branches:
        notes = []
        if core[branch]:
            notes.append(f'core first: {len(core[branch])} file(s) under the declared core')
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
        reasons[branch] = notes or ['independent of every other branch']

    version = git_version(repo)
    simulation = {'status': 'NOT_TESTED',
                  'reason': f'git {version[0]}.{version[1]}: merge-tree --write-tree --merge-base needs 2.40'}
    if version >= MERGE_TREE_WRITE_TREE:
        merger = MergeSimulation(repo, baseline)
        try:
            steps = []
            for number, batch in enumerate(batches, 1):
                for branch in batch:
                    clean, conflicts = merger.merge(branch)
                    steps.append({'batch': number, 'branch': branch, 'clean': clean,
                                  'conflicts': conflicts})
            simulation = {'status': 'SIMULATED', 'steps': steps,
                          'clean': all(step['clean'] for step in steps)}
        finally:
            merger.close()
    return {'status': 'PROPOSAL', 'baseline': baseline, 'branches': list(branches),
            'changes': changes, 'core': core, 'core_patterns': core_patterns,
            'relations': relations, 'order': order, 'batches': batches, 'reasons': reasons,
            'simulation': simulation, 'gate': GATE,
            'limitations': ['Advisory only: the coordinator approves the order and performs the integration',
                            'Core means the paths declared with --core-paths; nothing else is inferred',
                            'Identifier overlap is a textual heuristic: it yields candidates, not confirmed conflicts',
                            'A branch that merges cleanly can still break the build: the gate after every batch is not optional']}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--repo', required=True)
    ap.add_argument('--baseline', required=True, help='commit every branch started from')
    ap.add_argument('--branches', required=True, help='comma-separated branch names')
    ap.add_argument('--core-paths', help='file with one glob per line: the kernel/cores of the system')
    ap.add_argument('--before', action='append', default=[], help='A,B: A must integrate before B')
    a = ap.parse_args()
    try:
        patterns = []
        if a.core_paths:
            patterns = [line.strip() for line in Path(a.core_paths).read_text(encoding='utf-8').splitlines()
                        if line.strip() and not line.startswith('#')]
        before = [tuple(item.split(',', 1)) for item in a.before if item]
        result = plan(a.repo, a.baseline, [b for b in a.branches.split(',') if b], patterns, before)
    except (Blocked, Denied, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
