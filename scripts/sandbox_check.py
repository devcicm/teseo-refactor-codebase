#!/usr/bin/env python3
"""Teseo v2.5: OS sandbox wrapper verifier for gate commands.

Honest model: Python itself is NOT a kernel sandbox. This module verifies that
a gate command argv is wrapped in a real OS-level isolation mechanism (docker,
podman, bwrap, firejail, unshare) WITHOUT dangerous escape flags (--privileged,
--network=host, --pid=host, root host bind mounts), and passively checks host
binary availability (emitting RESOURCE_MISSING_ASK_PERMISSION if absent).
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import shutil
import sys

DANGEROUS_CONTAINER_FLAGS = {
    '--privileged',
    '--network=host',
    '--net=host',
    '--pid=host',
    '--ipc=host',
    '--uts=host',
}
SENSITIVE_HOST_MOUNTS = {'/', '/etc', '/proc', '/sys', '/dev', '/root', '/var/run/docker.sock', 'C:\\', 'C:/'}
CONTAINER_WRAPPERS = {'docker', 'podman'}
SANDBOX_WRAPPERS = {'docker', 'podman', 'bwrap', 'firejail', 'unshare'}


def _has_flag_value(argv: list[str], flag: str, expected: str) -> bool:
    for idx, tok in enumerate(argv):
        if tok == f'{flag}={expected}':
            return True
        if tok == flag and idx + 1 < len(argv) and argv[idx + 1] == expected:
            return True
    return False


def _is_sensitive_host_path(raw: str) -> bool:
    p = raw.strip().rstrip('/') or '/'
    if p in SENSITIVE_HOST_MOUNTS:
        return True
    return any(p.startswith(s + '/') for s in ('/etc', '/proc', '/sys', '/dev', '/root'))


def _has_root_bind_mount(argv: list[str]) -> bool:
    for idx, tok in enumerate(argv):
        val = None
        if tok.startswith('-v=') or tok.startswith('--volume='):
            val = tok.split('=', 1)[1]
        elif tok in ('-v', '--volume') and idx + 1 < len(argv):
            val = argv[idx + 1]
        if val is not None:
            host_src = val.split(':', 1)[0].strip()
            if _is_sensitive_host_path(host_src):
                return True
        mval = None
        if tok.startswith('--mount='):
            mval = tok.split('=', 1)[1]
        elif tok == '--mount' and idx + 1 < len(argv):
            mval = argv[idx + 1]
        if mval is not None:
            for part in mval.split(','):
                k, _, v = part.partition('=')
                if k.strip() in ('source', 'src') and _is_sensitive_host_path(v):
                    return True
    return False


def verify_argv(argv: list[str], *, check_binary: bool = False, which_fn=shutil.which) -> dict:
    if not isinstance(argv, list) or not argv or any(not isinstance(x, str) or not x for x in argv):
        return {'status': 'BLOCKED', 'wrapper': None, 'problems': ['BAD_ARGV']}

    exe = Path(argv[0]).name.lower()
    if exe.endswith('.exe'):
        exe = exe[:-4]

    if exe not in SANDBOX_WRAPPERS:
        return {
            'status': 'BLOCKED',
            'wrapper': None,
            'isolationLevel': 'NO_OS_SANDBOX',
            'problems': [f'NO_OS_SANDBOX_WRAPPER:{exe}'],
        }

    problems: list[str] = []
    if exe in CONTAINER_WRAPPERS:
        if len(argv) < 3 or argv[1] != 'run':
            problems.append(f'CONTAINER_MUST_USE_RUN:{exe}')
        for idx, tok in enumerate(argv[1:], start=1):
            if tok in DANGEROUS_CONTAINER_FLAGS:
                problems.append(f'UNSAFE_SANDBOX_FLAG:{tok}')
            elif tok == '--cap-add' or tok.startswith('--cap-add='):
                problems.append('UNSAFE_SANDBOX_FLAG:--cap-add')
            elif tok == '--device' or tok.startswith('--device='):
                problems.append('UNSAFE_SANDBOX_FLAG:--device')
            elif tok.startswith('--security-opt=') and 'unconfined' in tok.lower():
                problems.append(f'UNSAFE_SANDBOX_FLAG:{tok}')
            elif tok == '--security-opt' and idx + 1 < len(argv) and 'unconfined' in argv[idx + 1].lower():
                problems.append('UNSAFE_SANDBOX_FLAG:--security-opt=unconfined')
        if _has_flag_value(argv[1:], '--network', 'host') or _has_flag_value(argv[1:], '--net', 'host'):
            problems.append('UNSAFE_SANDBOX_FLAG:--network=host')
        if _has_root_bind_mount(argv[1:]):
            problems.append('UNSAFE_ROOT_BIND_MOUNT')
        if not (_has_flag_value(argv[1:], '--network', 'none') or _has_flag_value(argv[1:], '--net', 'none')):
            problems.append('CONTAINER_REQUIRES_NETWORK_NONE')
    elif exe == 'bwrap':
        if '--unshare-all' not in argv[1:] and '--unshare-net' not in argv[1:]:
            problems.append('BWRAP_REQUIRES_UNSHARE_NET_OR_ALL')
        for idx, tok in enumerate(argv[1:], start=1):
            if tok in ('--bind', '--dev-bind') and idx + 1 < len(argv) and _is_sensitive_host_path(argv[idx + 1]):
                problems.append(f'UNSAFE_BWRAP_WRITABLE_BIND:{argv[idx + 1]}')
    elif exe == 'firejail':
        if '--noprofile' in argv[1:]:
            problems.append('UNSAFE_SANDBOX_FLAG:--noprofile')
        if not _has_flag_value(argv[1:], '--net', 'none'):
            problems.append('FIREJAIL_REQUIRES_NET_NONE')
    elif exe == 'unshare':
        if '-n' not in argv[1:] and '--net' not in argv[1:]:
            problems.append('UNSHARE_REQUIRES_NET_NAMESPACE')

    if problems:
        return {
            'status': 'BLOCKED',
            'wrapper': exe,
            'isolationLevel': 'UNSAFE_WRAPPER',
            'problems': sorted(set(problems)),
        }

    if check_binary and which_fn(argv[0]) is None:
        return {
            'status': 'BLOCKED',
            'reason': 'RESOURCE_MISSING_ASK_PERMISSION',
            'wrapper': exe,
            'problems': [f'SANDBOX_BINARY_MISSING:{argv[0]}'],
            'permissionRequest': {
                'actionRequired': 'ASK_OWNER_PERMISSION',
                'autoInstallAllowed': False,
                'message': f'Falta el binario de sandbox "{argv[0]}". Solicitar permiso al dueno para instalarlo o proveer otro envoltorio OS.',
            },
        }

    return {
        'status': 'VERIFIED',
        'wrapper': exe,
        'isolationLevel': 'KERNEL_SANDBOX_DECLARED',
        'problems': [],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--check-binary', action='store_true', help='passively check wrapper binary in PATH')
    ap.add_argument('command', nargs=argparse.REMAINDER, help='command argv after --')
    a = ap.parse_args(argv)
    cmd = list(a.command)
    if cmd and cmd[0] == '--':
        cmd = cmd[1:]
    report = verify_argv(cmd, check_binary=a.check_binary)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'VERIFIED' else 2


if __name__ == '__main__':
    sys.exit(main())
