#!/usr/bin/env python3
"""Shared, conservative path policy. Refuses symlinks and ambiguous globs.

Write enforcement is POSIX-only. On unsupported platforms, callers must use an
OS sandbox or report UNSUPPORTED; they must not silently downgrade protection.
Read-only discovery may use the path-check fallback, but must report
CONFINEMENT next to its results.
"""
from __future__ import annotations
import fnmatch
from functools import lru_cache
import os
from pathlib import Path
import stat

POSIX_CONFINEMENT = os.name == 'posix' and hasattr(os, 'O_NOFOLLOW') and hasattr(os, 'O_DIRECTORY')
# POSIX_DIRFD: every directory is pinned by fd, no component can be swapped for a link.
# PATH_CHECKS: hosts without dir_fd/O_NOFOLLOW. lstat rejects links and reparse
# points, but a swap between lstat and open remains possible.
CONFINEMENT = 'POSIX_DIRFD' if POSIX_CONFINEMENT else 'PATH_CHECKS'

class Denied(Exception):
    pass

def is_link_or_junction(path: Path) -> bool:
    """True when path is a symlink or a Windows NTFS junction/reparse point."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_reparse_tag', 0):
        return True
    is_junc = getattr(os.path, 'isjunction', None)
    return bool(is_junc and is_junc(path))


def components(path: str) -> tuple[str, ...]:
    if not isinstance(path, str) or not path or '\\' in path or '\x00' in path:
        raise Denied('INVALID_PATH')
    # Checked on the raw string: PurePosixPath drops '.', so it cannot tell
    # 'src/./x' from 'src/x' and the ledger must not hold two spellings of one file.
    if path == '.' or path.startswith('/'):
        raise Denied('INVALID_PATH')
    segments = path.split('/')
    if any(seg in ('', '.') for seg in segments):
        raise Denied('NON_CANONICAL_PATH')
    if ':' in path:
        # a Windows drive letter smuggled as 'C:/x': on Windows the join in the
        # callers would discard the root and check an absolute path instead
        raise Denied('INVALID_PATH')
    for seg in segments:
        # '.git' is matched case-insensitively: on case-insensitive
        # filesystems '.GIT' is the repository directory.
        if seg == '..' or seg.lower() == '.git':
            raise Denied('INVALID_PATH')
    return tuple(segments)

def _match(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    # go is memoised: several '**' against a deep path would branch exponentially.
    @lru_cache(maxsize=None)
    def go(i: int, j: int) -> bool:
        if j == len(b):
            return i == len(a)
        if b[j] == '**':
            return go(i, j + 1) or (i < len(a) and go(i + 1, j))
        return i < len(a) and fnmatch.fnmatchcase(a[i], b[j]) and go(i + 1, j + 1)
    return go(0, 0)

@lru_cache(maxsize=8192)
def matches(relative: str, pattern: str) -> bool:
    """Component-aware glob: * never crosses '/'; ** may cross directories."""
    return _match(components(relative), components(pattern))

def authorized(relative: str, patterns: list[str]) -> bool:
    if not isinstance(patterns, list) or not patterns:
        raise Denied('EMPTY_SCOPE')
    for pat in patterns:
        components(pat)
    components(relative)
    if not any(matches(relative, pat) for pat in patterns):
        raise Denied(f'OUT_OF_SCOPE: {relative}')
    return True

def _open_directory(root: Path, parts: tuple[str, ...]) -> int:
    if not POSIX_CONFINEMENT:
        raise Denied('SECURE_DIRFD_UNSUPPORTED')
    root = Path(root)
    if root.is_symlink():
        raise Denied('SYMLINK_ROOT')
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in parts:
            nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise

def _read_leaf_fd(fd: int, name: str, max_bytes: int) -> bytes:
    try:
        f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0), dir_fd=fd)
        try:
            st = os.fstat(f)
            if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
                raise Denied('NOT_SMALL_REGULAR_FILE')
            data = bytearray()
            while True:
                chunk = os.read(f, min(65536, max_bytes + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise Denied('OVERSIZED_FILE')
            return bytes(data)
        finally:
            os.close(f)


    except OSError as exc:
        raise Denied(f'UNREADABLE: {exc}') from exc  # contract: callers trap Denied
def _read_leaf_path(root: Path, parts: tuple[str, ...], max_bytes: int) -> bytes:
    """PATH_CHECKS fallback for read-only discovery; weaker than the dirfd form."""
    if root.is_symlink():
        raise Denied('SYMLINK_ROOT')
    root_real = root.resolve()
    current = root
    for name in parts:
        current = current / name
        try:
            st = os.lstat(current)
        except OSError as exc:
            raise Denied(f'UNREADABLE: {exc}') from exc  # contract: callers trap Denied
        if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_reparse_tag', 0):
            raise Denied('SYMLINK_COMPONENT')
    if not current.resolve().is_relative_to(root_real):
        raise Denied('OUTSIDE_ROOT')
    try:
        with open(current, 'rb') as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
                raise Denied('NOT_SMALL_REGULAR_FILE')
            data = handle.read(max_bytes + 1)
    except OSError as exc:
        raise Denied(f'UNREADABLE: {exc}') from exc
    if len(data) > max_bytes:
        raise Denied('OVERSIZED_FILE')
    return data

def read_confined(root: Path, relative: str, max_bytes: int = 2_000_000) -> bytes:
    parts = components(relative)
    if POSIX_CONFINEMENT:
        fd = _open_directory(root, parts[:-1])
        try:
            return _read_leaf_fd(fd, parts[-1], max_bytes)
        finally:
            os.close(fd)
    return _read_leaf_path(Path(root), parts, max_bytes)

def open_parent_confined(root: Path, relative: str):
    """Return (dirfd, basename). Caller MUST close fd."""
    parts = components(relative)
    return _open_directory(root, parts[:-1]), parts[-1]


def open_or_create_parent_confined(root: Path, relative: str, mode: int = 0o755):
    """Return (dirfd, basename, created_dirs), creating missing parents under root.

    Every hop uses dir_fd + O_NOFOLLOW + O_DIRECTORY so a symlink component
    cannot escape root even when intermediate directories are created.
    On failure mid-way, removes any empty directories created during this call.
    Caller MUST close fd.
    """
    if not POSIX_CONFINEMENT:
        raise Denied('SECURE_DIRFD_UNSUPPORTED')
    parts = components(relative)
    root = Path(root)
    if root.is_symlink():
        raise Denied('SYMLINK_ROOT')
    created: list[str] = []
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise Denied(f'PARENT_OPEN_FAILED: {exc}') from exc
    try:
        prefix: list[str] = []
        for name in parts[:-1]:
            prefix.append(name)
            try:
                nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(name, mode, dir_fd=fd)
                    os.fsync(fd)
                    created.append('/'.join(prefix))
                except FileExistsError:
                    pass
                try:
                    nxt = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except OSError as exc:
                    raise Denied(f'PARENT_OPEN_FAILED: {exc}') from exc
            except OSError as exc:
                raise Denied(f'PARENT_OPEN_FAILED: {exc}') from exc
            os.close(fd)
            fd = nxt
        return fd, parts[-1], created
    except BaseException:
        os.close(fd)
        rmdir_empty_confined(root, created)
        raise


def rmdir_empty_confined(root: Path, relative_dirs: list[str]) -> None:
    """Best-effort removal of empty directories created by a step, deepest first."""
    if not POSIX_CONFINEMENT or not relative_dirs:
        return
    root = Path(root)
    if root.is_symlink():
        return
    for rel in reversed(relative_dirs):
        try:
            parts = components(rel)
            parent_fd = _open_directory(root, parts[:-1])
        except (Denied, OSError):
            continue
        try:
            os.rmdir(parts[-1], dir_fd=parent_fd)
            os.fsync(parent_fd)
        except OSError:
            pass
        finally:
            os.close(parent_fd)
