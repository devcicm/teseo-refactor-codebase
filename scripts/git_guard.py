#!/usr/bin/env python3
"""Teseo 2.4: inspección Git y detección READ-ONLY de deriva.

No aplica un sandbox; NO intercepta comandos de otros agentes. El contrato se
considera confiable sólo cuando lo proporciona un coordinador externo al repo.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from path_policy import authorized, components, Denied, is_link_or_junction

TRUSTED_GIT = '/usr/bin/git' if Path('/usr/bin/git').is_file() else None
GIT_TIMEOUT = 20
# Options every command that renders a patch must carry. The repository's own
# configuration (.git/config plus .gitattributes) may name an external diff or a
# textconv program, and 'diff.external=false' does not disable it: git runs a
# program called "false" and the diff fails.
PATCH_SAFETY = ('--no-ext-diff', '--no-textconv')

UNTRUSTED_GIT_ENV = (
    'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE',
    'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
    'GIT_CONFIG_COUNT', 'GIT_CONFIG_PARAMETERS', 'GIT_CONFIG',
    'GIT_CONFIG_GLOBAL', 'GIT_CONFIG_SYSTEM', 'GIT_TEMPLATE_DIR'
)


class Blocked(Exception):
    pass


def git_environment():
    env = dict(os.environ)
    for key in list(env):
        if key.startswith('GIT_'):
            env.pop(key, None)
    env['GIT_CONFIG_NOSYSTEM'] = '1'
    env['GIT_CONFIG_GLOBAL'] = os.devnull
    env['GIT_CONFIG_SYSTEM'] = os.devnull
    env['GIT_NO_REPLACE_OBJECTS'] = '1'
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return env


def git_command(repo):
    """Shared prefix: fixed-path git, no fsmonitor or hooks.

    'status', 'rev-parse' and friends never render patches, so they need nothing
    else. A command that does (diff, log -p, show) has to add PATCH_SAFETY.
    """
    return [TRUSTED_GIT, '-C', str(repo), '--no-optional-locks',
            '-c', 'core.fsmonitor=false',
            '-c', 'core.hooksPath=/dev/null',
            '-c', 'core.untrackedCache=false',
            '--no-pager']


def git_run(repo, *args):
    """Run TRUSTED_GIT. Timeouts and git failures surface as Blocked, never as tracebacks."""
    if not TRUSTED_GIT or not os.path.isabs(TRUSTED_GIT):
        raise Blocked('TRUSTED_GIT_UNAVAILABLE')
    try:
        command = git_command(repo) + list(args)
        return subprocess.run(command, capture_output=True, env=git_environment(),
                              check=False, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise Blocked(f'GIT_TIMEOUT: git {args[0]} exceeded {GIT_TIMEOUT}s') from exc


def git(repo, *args, ok=True):
    process = git_run(repo, *args)
    if ok and process.returncode:
        raise Blocked(f'git {args[0]} failed: {process.stderr.decode(errors="replace")[:300]}')
    return process.stdout.decode('utf-8', errors='replace').strip()


def identity(root):
    root = Path(root).resolve()
    if not root.is_dir():
        raise Blocked('NOT_A_DIRECTORY')
    git_root = Path(git(root, 'rev-parse', '--show-toplevel')).resolve()
    git_dir = Path(git(root, 'rev-parse', '--absolute-git-dir')).resolve()
    git_common = Path(git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')).resolve()
    branch = git(root, 'symbolic-ref', '-q', 'HEAD', ok=False)
    head_proc = git_run(root, 'rev-parse', '--verify', 'HEAD')
    if head_proc.returncode != 0:
        if branch:
            return dict(worktree=str(git_root), gitDir=str(git_dir),
                        gitCommonDir=str(git_common), branch=branch,
                        HEAD=None, detached=False, unborn=True)
        raise Blocked(f'git rev-parse failed: {head_proc.stderr.decode(errors="replace")[:300]}')
    oid = head_proc.stdout.decode('utf-8', errors='replace').strip()
    return dict(worktree=str(git_root), gitDir=str(git_dir),
                gitCommonDir=str(git_common), branch=branch,
                HEAD=oid, detached=not bool(branch))


def neutralized_filters(repo):
    """'-c' arguments that disable every clean/smudge/process filter git would apply.

    'git status' hashes stat-dirty files through their clean filter, so repository
    configuration (git-lfs and similar tools work this way) can name an external
    program that a status would otherwise run. Listing config keys executes
    nothing; an emptied filter with required=false becomes a no-op.
    """
    config = git_run(repo, 'config', '--null', '--name-only', '--get-regexp', r'^filter\.')
    if config.returncode not in (0, 1):
        raise Blocked('GIT_CONFIG_UNREADABLE: ' + config.stderr.decode(errors='replace')[:300])
    names = set()
    for key in re.split(r'[\0\n]', config.stdout.decode('utf-8', errors='replace')):
        parts = key.strip().split('.', 2)
        if len(parts) == 3 and parts[2] in ('clean', 'smudge', 'process'):
            names.add(parts[1])
    arguments = []
    for name in sorted(names):
        for key in ('clean', 'smudge', 'process'):
            arguments += ['-c', f'filter.{name}.{key}=']
        arguments += ['-c', f'filter.{name}.required=false']
    return arguments


def safe_patterns(patterns):
    if not isinstance(patterns, list) or not patterns:
        raise Blocked('EMPTY_SCOPE')
    for pat in patterns:
        try:
            components(pat)
        except Denied as e:
            raise Blocked(str(e)) from e
    return patterns


def gitlink_paths(repo):
    """Relative directories recorded as gitlinks (mode 160000). Reads the index only."""
    links = set()
    for entry in git(repo, 'ls-files', '--stage', '-z').split('\0'):
        if entry.startswith('160000 '):
            links.add(entry.split('\t', 1)[1])
    return links


def check_path(root, relpath, patterns, gitlinks=()):
    try:
        authorized(relpath, patterns)
        # A submodule directory is another repository that this guard does not
        # inspect; it must not silently accept a target inside one.
        if any(relpath == link or relpath.startswith(link + '/') for link in gitlinks):
            raise Blocked('SUBMODULE_PATH_UNSUPPORTED')
        rel = components(relpath)
        current = Path(root).resolve()
        for item in rel:
            current = current / item
            if current.is_symlink():
                raise Blocked('SYMLINK_PATH')
        target = current.resolve()
        if not target.is_relative_to(Path(root).resolve()):
            raise Blocked('OUTSIDE_WORKTREE')
    except Denied as e:
        raise Blocked(str(e)) from e
    return relpath


def status_paths(repo):
    """Parse porcelain-v1 -z. No repo-provided fsmonitor, hooks or filters executed.

    Submodules are ignored on purpose: recursing into them would apply their own
    configuration (filters, fsmonitor), which lives outside this repository's guard.
    """
    process = git_run(repo, *neutralized_filters(repo), 'status', '--porcelain=v1', '-z',
                      '--untracked-files=all', '--ignore-submodules=all')
    if process.returncode:
        raise Blocked('git status failed: ' + process.stderr.decode(errors='replace')[:300])
    toks = process.stdout.split(b'\0')
    out = []
    i = 0
    while i < len(toks) and toks[i]:
        item = toks[i]
        if len(item) < 4 or item[2:3] != b' ':
            raise Blocked('UNEXPECTED_PORCELAIN')
        xy = item[:2]
        out.append(item[3:].decode(errors='surrogateescape'))
        i += 1
        if b'R' in xy or b'C' in xy:
            if i >= len(toks) or not toks[i]:
                raise Blocked('UNEXPECTED_PORCELAIN_RENAME')
            out.append(toks[i].decode(errors='surrogateescape'))
            i += 1
    return sorted(set(out))


def check_contract(contract, mode, target=None):
    if not isinstance(contract, dict) or contract.get('protocol') not in ('teseo-v2.4', 'teseo-v2.5'):
        raise Blocked('INVALID_CONTRACT_VERSION')
    repo = contract.get('repository', {})
    if not isinstance(repo, dict):
        raise Blocked('INCOMPLETE_IDENTITY')
    must = ('refactorWorktree', 'gitDir', 'gitCommonDir', 'expectedBranch', 'lastVerifiedCommit')
    if not all(isinstance(repo.get(k), str) and repo[k] for k in must):
        raise Blocked('INCOMPLETE_IDENTITY')
    root = Path(repo['refactorWorktree'])
    if not root.is_absolute():
        raise Blocked('NON_ABSOLUTE_WORKTREE')
    actual = identity(root)
    if actual.get('unborn') or not actual.get('HEAD'):
        raise Blocked('UNBORN_HEAD: create an initial baseline commit before opening a contract')
    expected = {
        'worktree': str(root.resolve()),
        'gitDir': str(Path(repo['gitDir']).resolve()),
        'gitCommonDir': str(Path(repo['gitCommonDir']).resolve()),
        'branch': repo['expectedBranch'],
        'HEAD': repo['lastVerifiedCommit'],
    }
    for k, v in expected.items():
        if actual[k] != v:
            raise Blocked(f'{k.upper()}_DRIFT expected={v!r} actual={actual[k]!r}')
    scope = contract.get('scope', {})
    patterns = safe_patterns(scope.get('allowedPaths') if isinstance(scope, dict) else None)
    gitlinks = gitlink_paths(root)
    if target:
        check_path(root, target, patterns, gitlinks)
    dirty = status_paths(root)
    violations = []
    for p in dirty:
        try:
            check_path(root, p, patterns, gitlinks)
        except Blocked as ex:
            violations.append({'path': p, 'reason': str(ex)})
    if violations:
        raise Blocked('DIRTY_OUTSIDE_SCOPE: ' + json.dumps(violations, ensure_ascii=False))
    limitations = ['Does not inspect ignored files', 'Not a write interceptor',
                   'TOCTOU possible without a trusted runner']
    result = {'result': 'VERIFIED_PREFLIGHT' if mode == 'preflight' else 'VERIFIED_POSTFLIGHT',
              'identity': actual, 'target': target, 'dirtyTrackedAndUntracked': dirty,
              'limitations': limitations}
    if gitlinks:
        limitations.append('Submodules are neither inspected nor recursed into')
        result['submodules'] = sorted(gitlinks)
    return result


WINDOWS_TRUSTED_GIT_CANDIDATES = (
    r'C:\Program Files\Git\cmd\git.exe',
    r'C:\Program Files\Git\bin\git.exe',
    r'C:\Program Files (x86)\Git\cmd\git.exe',
)


def _find_windows_custody_git() -> str | None:
    if os.name != 'nt':
        return TRUSTED_GIT if (TRUSTED_GIT and os.path.isabs(TRUSTED_GIT) and os.path.exists(TRUSTED_GIT)) else None
    for cand in WINDOWS_TRUSTED_GIT_CANDIDATES:
        p = Path(cand)
        if p.is_file() and not is_link_or_junction(p):
            return str(p)
    return None


def windows_custody_inspect(repo: Path, *, require_clean: bool = False) -> dict:
    """Opt-in read-only preflight for Windows CUSTODIA_GIT_AUTORIZADA (ceiling: PARTIAL).

    Uses only fixed system Git paths (never repo-local binaries) with hooks/fsmonitor
    disabled, and explicitly declares confinement='WINDOWS_CUSTODIA_GIT_AUTORIZADA'
    and ceiling='PARTIAL' (never claims POSIX OS confinement).
    """
    git_bin = _find_windows_custody_git()
    if not git_bin:
        raise Blocked('WINDOWS_TRUSTED_GIT_NOT_FOUND')
    root = Path(repo)
    if is_link_or_junction(root) or not root.is_dir():
        raise Blocked('INVALID_REPO_PATH')
    root_res = root.resolve()
    prefix = [
        git_bin, '-C', str(root_res), '--no-optional-locks',
        '-c', 'core.fsmonitor=false',
        '-c', f'core.hooksPath={os.devnull}',
        '-c', 'core.untrackedCache=false',
        '--no-pager',
    ]

    def _run_bytes(*args: str) -> bytes:
        proc = subprocess.run(
            prefix + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=git_environment(), timeout=GIT_TIMEOUT, check=False,
        )
        if proc.returncode != 0:
            raise Blocked(f'GIT_FAILED:{args[0]}:{proc.stderr.decode("utf-8", "replace").strip()[:200]}')
        return proc.stdout

    toplevel = _run_bytes('rev-parse', '--show-toplevel').decode('utf-8', 'replace').strip()
    head = _run_bytes('rev-parse', 'HEAD').decode('utf-8', 'replace').strip()
    br_proc = subprocess.run(
        prefix + ['symbolic-ref', '--short', 'HEAD'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=git_environment(), timeout=GIT_TIMEOUT, check=False,
    )
    branch = br_proc.stdout.decode('utf-8', 'replace').strip() if br_proc.returncode == 0 else 'DETACHED'
    porcelain = _run_bytes('status', '--porcelain=v1', '-z', '-uall')
    dirty: list[str] = []
    toks = porcelain.split(b'\x00')
    i = 0
    while i < len(toks):
        tok = toks[i]
        if not tok:
            i += 1
            continue
        xy = tok[:2].decode('ascii', 'replace')
        path_b = tok[3:]
        dirty.append(path_b.decode('utf-8', 'replace'))
        i += 2 if (xy[0] in 'RC' or xy[1] in 'RC') else 1
    dirty = sorted(set(dirty))
    if require_clean and dirty:
        raise Blocked('REPO_NOT_CLEAN: ' + json.dumps(dirty, ensure_ascii=False))
    return {
        'result': 'PARTIAL_WINDOWS_CUSTODY',
        'confinement': 'WINDOWS_CUSTODIA_GIT_AUTORIZADA',
        'ceiling': 'PARTIAL',
        'gitBinary': git_bin,
        'identity': {'worktree': toplevel, 'branch': branch, 'HEAD': head},
        'dirtyTrackedAndUntracked': dirty,
        'clean': not dirty,
        'limitations': [
            'No POSIX flock/O_NOFOLLOW write confinement on Windows native',
            'Requires explicit owner authorization (CUSTODIA_GIT_AUTORIZADA)',
            'No repo-provided fsmonitor, hooks or filters executed',
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    inp = sub.add_parser('inspect', help='read-only worktree identity/status')
    inp.add_argument('--repo', required=True)
    inp.add_argument('--require-clean', action='store_true',
                     help='fail with BLOCKED:REPO_NOT_CLEAN if any tracked or untracked changes exist')
    wc = sub.add_parser('windows-custody', help='opt-in Windows CUSTODIA_GIT_AUTORIZADA preflight (ceiling: PARTIAL)')
    wc.add_argument('--repo', required=True)
    wc.add_argument('--require-clean', action='store_true')
    for name in ('preflight', 'postflight'):
        p = sub.add_parser(name, help='detect drift with trusted external contract (read-only)')
        p.add_argument('--contract', required=True)
        p.add_argument('--target', help='relative path of intended edit')
    args = parser.parse_args()
    try:
        if args.cmd == 'inspect':
            root = Path(args.repo)
            gitlinks = gitlink_paths(root)
            dirty = status_paths(root)
            if args.require_clean and dirty:
                raise Blocked('REPO_NOT_CLEAN: ' + json.dumps(dirty, ensure_ascii=False))
            result = {'identity': identity(root), 'dirtyTrackedAndUntracked': dirty,
                      'clean': not dirty,
                      'note': 'No repo-provided fsmonitor, hooks or filters executed'}
            if gitlinks:
                result['submodules'] = sorted(gitlinks)
        elif args.cmd == 'windows-custody':
            result = windows_custody_inspect(Path(args.repo), require_clean=args.require_clean)
        else:
            c = json.loads(Path(args.contract).read_text(encoding='utf-8'))
            result = check_contract(c, args.cmd, args.target)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (Blocked, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError) as ex:
        print(json.dumps({'result': 'BLOCKED', 'reason': str(ex)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
