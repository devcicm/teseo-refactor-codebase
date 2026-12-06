#!/usr/bin/env python3
"""Teseo v2.5: atomic local SQLite state snapshot, diff, and verified restore.

Uses sqlite3.Connection.backup() in read-only URI mode on capture so the source
database is never mutated or left with unexpected WAL files. Refuses remote
database URIs (postgres://, mysql://, mongodb://, redis://, etc.) honestly with
EXTERNAL_STATE_SNAPSHOT_UNSUPPORTED_REMOTE instead of faking external rollback.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import urllib.parse
sys.path.insert(0, str(Path(__file__).resolve().parent))
from path_policy import is_link_or_junction

SNAPSHOT_VERSION = 'teseo-sqlite-snapshot-v1'
REMOTE_SCHEME_RE = re.compile(r'^(postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|mssql|sqlserver|redis|rediss|amqp|amqps|kafka)://', re.I)


class SnapshotError(ValueError):
    pass


def _reject_remote_target(db_arg: str) -> Path:
    if not isinstance(db_arg, str) or not db_arg.strip():
        raise SnapshotError('EMPTY_DB_TARGET')
    if REMOTE_SCHEME_RE.match(db_arg.strip()):
        raise SnapshotError(f'EXTERNAL_STATE_SNAPSHOT_UNSUPPORTED_REMOTE:{db_arg.split("://", 1)[0]}')
    raw_p = Path(db_arg.strip())
    if is_link_or_junction(raw_p):
        raise SnapshotError('DB_PATH_IS_SYMLINK')
    for parent in raw_p.parents:
        if is_link_or_junction(parent):
            raise SnapshotError('DB_PATH_IS_SYMLINK')
    return raw_p.resolve()


def _check_safe_output_path(path: Path, label: str) -> Path:
    if not isinstance(path, (str, Path)):
        raise SnapshotError(f'INVALID_{label}')
    raw = Path(path)
    if is_link_or_junction(raw):
        raise SnapshotError(f'{label}_SYMLINK_REFUSED:{raw}')
    for parent in raw.parents:
        if is_link_or_junction(parent):
            raise SnapshotError(f'{label}_SYMLINK_REFUSED:{parent}')
    return raw.resolve()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_ro_uri(path: Path) -> str:
    return 'file:' + urllib.parse.quote(path.as_posix(), safe='/:') + '?mode=ro'


def _inspect_sqlite(path: Path) -> dict:
    if not path.is_file():
        raise SnapshotError(f'DB_FILE_NOT_FOUND:{path}')
    if path.stat().st_size == 0:
        raise SnapshotError(f'EMPTY_DB_FILE:{path}')
    conn = sqlite3.connect(_sqlite_ro_uri(path), uri=True)
    try:
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        tables = {}
        for name, ddl in rows:
            qname = '"' + name.replace('"', '""') + '"'
            count = cur.execute(f'SELECT COUNT(*) FROM {qname}').fetchone()[0]
            cols = cur.execute(f'PRAGMA table_info({qname})').fetchall()
            order_clause = ', '.join(str(i) for i in range(1, len(cols) + 1)) if cols else '1'
            # ORDER BY column positions works for both regular and WITHOUT ROWID tables.
            h = hashlib.sha256()
            for row in cur.execute(f'SELECT * FROM {qname} ORDER BY {order_clause}'):
                norm_row = [
                    {'__blob_sha256__': hashlib.sha256(v).hexdigest()} if isinstance(v, (bytes, bytearray, memoryview)) else v
                    for v in row
                ]
                h.update(json.dumps(norm_row, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
                h.update(b'\n')
            tables[name] = {
                'ddl': ddl or '',
                'rowCount': count,
                'rowsSha256': h.hexdigest(),
            }
        obj_rows = cur.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE type IN ('index','view','trigger') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        objects = {f'{otype}:{oname}': (osql or '') for otype, oname, osql in obj_rows}
        user_version = cur.execute('PRAGMA user_version').fetchone()[0]
        return {'tables': tables, 'objects': objects, 'userVersion': user_version}
    finally:
        conn.close()


def _write_temp_text(path: Path, text: str) -> Path:
    tmp = path.with_name(f'.{path.name}.{secrets.token_hex(8)}.tmp')
    try:
        with tmp.open('wb') as f:
            f.write(text.encode('utf-8'))
            f.flush()
            os.fsync(f.fileno())
        return tmp
    except BaseException:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise


def capture_snapshot(db_arg: str, out_db: Path, meta_path: Path) -> dict:
    src_path = _reject_remote_target(db_arg)
    if not src_path.is_file():
        raise SnapshotError(f'DB_FILE_NOT_FOUND:{src_path}')
    if src_path.stat().st_size == 0:
        raise SnapshotError(f'EMPTY_DB_FILE:{src_path}')
    out_db = _check_safe_output_path(out_db, 'SNAPSHOT_DB')
    meta_path = _check_safe_output_path(meta_path, 'SNAPSHOT_META')
    if out_db == src_path:
        raise SnapshotError('SNAPSHOT_PATH_EQUALS_SOURCE_DB')
    if meta_path.is_dir() or out_db.is_dir():
        raise SnapshotError('SNAPSHOT_OUTPUT_IS_DIRECTORY')
    out_db.parent.mkdir(parents=True, exist_ok=True)
    meta_path.parent.mkdir(parents=True, exist_ok=True)

    tmp_db = out_db.with_name(f'.{out_db.name}.{secrets.token_hex(8)}.tmp')
    tmp_meta: Path | None = None

    src_conn = sqlite3.connect(_sqlite_ro_uri(src_path), uri=True)
    dst_conn = None
    try:
        dst_conn = sqlite3.connect(str(tmp_db))
        src_conn.backup(dst_conn)
        dst_conn.commit()
    except BaseException:
        if dst_conn is not None:
            dst_conn.close()
            dst_conn = None
        if tmp_db.exists():
            try:
                tmp_db.unlink()
            except OSError:
                pass
        raise
    finally:
        if dst_conn is not None:
            dst_conn.close()
        src_conn.close()

    try:
        inspected = _inspect_sqlite(tmp_db)
        snap_sha = _sha256_file(tmp_db)
        meta = {
            'version': SNAPSHOT_VERSION,
            'engine': 'sqlite3',
            'sourceDb': str(src_path),
            'snapshotDb': str(out_db),
            'snapshotSha256': snap_sha,
            'tables': inspected['tables'],
            'objects': inspected['objects'],
            'userVersion': inspected['userVersion'],
        }
        tmp_meta = _write_temp_text(meta_path, json.dumps(meta, ensure_ascii=False, indent=2) + '\n')
        os.replace(tmp_db, out_db)
        os.replace(tmp_meta, meta_path)
    except BaseException:
        for leftover in (tmp_db, tmp_meta):
            if leftover is not None and leftover.exists():
                try:
                    leftover.unlink()
                except OSError:
                    pass
        raise
    return {'status': 'VERIFIED', 'action': 'capture', 'meta': meta}


def diff_snapshot(meta_path: Path, db_arg: str) -> dict:
    target = _reject_remote_target(db_arg)
    meta = json.loads(Path(meta_path).read_text(encoding='utf-8'))
    if not isinstance(meta, dict) or meta.get('version') != SNAPSHOT_VERSION:
        raise SnapshotError('BAD_SNAPSHOT_META_VERSION')
    expected_tables = meta.get('tables', {})
    expected_objects = meta.get('objects', {})
    inspected = _inspect_sqlite(target)
    current_tables = inspected['tables']
    current_objects = inspected['objects']

    diffs: list[str] = []
    for name in sorted(set(expected_tables) | set(current_tables)):
        if name not in current_tables:
            diffs.append(f'TABLE_DROPPED:{name}')
        elif name not in expected_tables:
            diffs.append(f'TABLE_ADDED:{name}')
        else:
            exp, cur = expected_tables[name], current_tables[name]
            if exp['ddl'] != cur['ddl']:
                diffs.append(f'SCHEMA_DRIFT:{name}')
            if exp['rowCount'] != cur['rowCount']:
                diffs.append(f'ROW_COUNT_DRIFT:{name}:before={exp["rowCount"]},after={cur["rowCount"]}')
            elif exp['rowsSha256'] != cur['rowsSha256']:
                diffs.append(f'ROW_CONTENT_DRIFT:{name}')
    for key in sorted(set(expected_objects) | set(current_objects)):
        if key not in current_objects:
            diffs.append(f'OBJECT_DROPPED:{key}')
        elif key not in expected_objects:
            diffs.append(f'OBJECT_ADDED:{key}')
        elif expected_objects[key] != current_objects[key]:
            diffs.append(f'OBJECT_DDL_DRIFT:{key}')
    if 'userVersion' in meta and meta['userVersion'] != inspected['userVersion']:
        diffs.append(f'USER_VERSION_DRIFT:before={meta["userVersion"]},after={inspected["userVersion"]}')
    return {
        'status': 'BLOCKED' if diffs else 'VERIFIED',
        'action': 'diff',
        'db': str(target),
        'diffs': diffs,
        'tablesChecked': len(expected_tables),
    }


def restore_snapshot(meta_path: Path, db_arg: str) -> dict:
    target = _reject_remote_target(db_arg)
    meta = json.loads(Path(meta_path).read_text(encoding='utf-8'))
    if not isinstance(meta, dict) or meta.get('version') != SNAPSHOT_VERSION:
        raise SnapshotError('BAD_SNAPSHOT_META_VERSION')
    snap_db = Path(meta['snapshotDb']).resolve()
    if not snap_db.is_file():
        raise SnapshotError(f'SNAPSHOT_FILE_MISSING:{snap_db}')
    actual_sha = _sha256_file(snap_db)
    if actual_sha != meta.get('snapshotSha256'):
        raise SnapshotError('SNAPSHOT_SHA256_MISMATCH')

    # ACID atomic restore: backup into randomized .tmp file, then os.replace()
    tmp_target = target.with_name(f'.{target.name}.{secrets.token_hex(8)}.tmp')
    src_conn = sqlite3.connect(_sqlite_ro_uri(snap_db), uri=True)
    dst_conn = None
    try:
        dst_conn = sqlite3.connect(str(tmp_target))
        src_conn.backup(dst_conn)
        dst_conn.commit()
    except BaseException:
        if dst_conn is not None:
            dst_conn.close()
            dst_conn = None
        if tmp_target.exists():
            try:
                tmp_target.unlink()
            except OSError:
                pass
        raise
    finally:
        if dst_conn is not None:
            dst_conn.close()
        src_conn.close()

    try:
        os.replace(tmp_target, target)
    except BaseException:
        if tmp_target.exists():
            try:
                tmp_target.unlink()
            except OSError:
                pass
        raise

    # Clean stale WAL/SHM sidecars if present so restored DB is consistent
    for suffix in ('-wal', '-shm'):
        sidecar = Path(str(target) + suffix)
        if sidecar.is_file() and not is_link_or_junction(sidecar):
            try:
                sidecar.unlink()
            except OSError:
                pass

    verify = diff_snapshot(meta_path, str(target))
    if verify['status'] != 'VERIFIED':
        raise SnapshotError('RESTORE_VERIFICATION_FAILED:' + ','.join(verify['diffs']))
    return {'status': 'VERIFIED', 'action': 'restore', 'db': str(target), 'restoredFrom': str(snap_db)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('capture')
    c.add_argument('--db', required=True)
    c.add_argument('--out', required=True, type=Path)
    c.add_argument('--meta', required=True, type=Path)

    d = sub.add_parser('diff')
    d.add_argument('--meta', required=True, type=Path)
    d.add_argument('--db', required=True)

    r = sub.add_parser('restore')
    r.add_argument('--meta', required=True, type=Path)
    r.add_argument('--db', required=True)

    a = ap.parse_args(argv)
    try:
        if a.cmd == 'capture':
            report = capture_snapshot(a.db, a.out, a.meta)
        elif a.cmd == 'diff':
            report = diff_snapshot(a.meta, a.db)
        else:
            report = restore_snapshot(a.meta, a.db)
    except (SnapshotError, sqlite3.Error, OSError, ValueError, KeyError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'VERIFIED' else 2


if __name__ == '__main__':
    sys.exit(main())
