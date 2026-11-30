#!/usr/bin/env python3
"""Teseo v2.5: process trace, spans and piece inventory of a refactor run.

Validation and summary only: it reads what the run recorded and says whether it
holds together. The evaluator agent corroborates a run with this, with
evidence_graph, verify_invariants and the guard's Git identity — never with the
executor's word (gobernanza: whoever executed cannot certify their own work).

The process trace (TRACE-LEDGER.jsonl) is the record of what everyone did
during the run's lifetime: spans for the run, its phases and sprints, its
steps, gates and verdicts, chained by hash like the mutation ledger it
references. The inventory (INVENTARIO-PIEZAS.jsonl) is the shelf: every piece
of the refactor with its state and its location, so any piece can be found
again by id. A piece may be planned without a shelf slot; once it exists, it
must be on one.
"""
from __future__ import annotations
import argparse
from datetime import datetime
import json
import math
from pathlib import Path, PurePosixPath
import re
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from path_policy import components, Denied
from teseo_runner import row_digest  # one canonical form for both chains (D-01)

EVENTS = {'RUN_START', 'SPAN_START', 'SPAN_END', 'GATE_RESULT', 'EVAL_VERDICT', 'REHYDRATE', 'INCIDENT',
          'OPER'}
OPERATIONS = {'created', 'edited', 'modified'}
INCIDENT_STATUSES = {'OPEN', 'MITIGATED', 'CLOSED', 'PREVENTED'}
RUN_STATE_VERSION = 'teseo-run-state-v1'
RUN_STATE_STATUS = {'PLANNING', 'EXECUTING', 'PENDING_VERIFICATION', 'BLOCKED', 'CLOSED'}
TERMINAL_PIECE_STATES = {'VERIFIED', 'RETIRED', 'CONSUMED', 'MERGED'}
SPAN_KINDS = {'RUN', 'PHASE', 'SPRINT', 'STEP', 'GATE', 'EVAL'}
ROLES = {'executor', 'coordinator', 'evaluator'}
VERDICTS = {'VERIFIED', 'PARTIAL', 'BLOCKED'}
PHASE = re.compile(r'^(0[A-G]|[1-5])$')
INVENTORY_KINDS = {'FINDING', 'SEGMENT', 'STEP', 'BATCH', 'BACKUP', 'WORKTREE', 'ARTIFACT', 'DOC'}
STATES = {
    'FINDING': {'CANDIDATE', 'CONFIRMED', 'NOT_APPLICABLE', 'PLANNED', 'APPLIED', 'VERIFIED', 'RETIRED'},
    'SEGMENT': {'PLANNED', 'APPLIED', 'VERIFIED', 'RETIRED'},
    'STEP': {'PLANNED', 'APPLIED', 'RECOVERED', 'VERIFIED'},
    'BATCH': {'PLANNED', 'INTEGRATED', 'VERIFIED', 'RED'},
    'BACKUP': {'HELD', 'CONSUMED'},
    'WORKTREE': {'ACTIVE', 'MERGED', 'RETIRED'},
    'ARTIFACT': {'DRAFT', 'FINAL'},
    'DOC': {'DRAFT', 'FINAL'},
}
PLACED_STATES = set().union(*STATES.values()) - {'CANDIDATE', 'NOT_APPLICABLE', 'PLANNED', 'DRAFT'}
EVIDENCE_STATES = {'CONFIRMED', 'APPLIED', 'RECOVERED', 'VERIFIED', 'INTEGRATED', 'RED',
                   'CONSUMED', 'MERGED', 'RETIRED', 'FINAL'}
LOCATION_KINDS = {'commit', 'ledger', 'path', 'backup', 'worktree', 'doc'}
# A piece that asserts something happened must carry the evidence of it.
EVIDENCE_FOR = {'APPLIED': 'COMMITTED', 'VERIFIED': 'COMMITTED', 'RECOVERED': 'RECOVER'}


class ContractError(ValueError):
    pass


ISO_STRICT = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}'
                       r'(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})')


def _timestamp(value):
    """Own shape check before fromisoformat: 3.11+ accepts forms
    ('2026-01-01T00:00+00') that 3.9 rejects, and the gate must be
    reproducible across interpreters."""
    if not isinstance(value, str) or not ISO_STRICT.fullmatch(value):
        raise ContractError('BAD_TIMESTAMP')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ContractError('NAIVE_TIMESTAMP')
    return parsed


def _reject_constant(name):
    raise ValueError('NON_FINITIVE_CONSTANT: ' + name)


def read_events(path):
    """(rows, warnings). CRLF line endings are normalized (a Windows editor must
    not turn every row into tampering); a torn tail is reported, never written
    back: the validator is read-only. NaN/Infinity literals are rejected."""
    raw = Path(path).read_bytes().replace(b'\r\n', b'\n')
    decode = raw.decode('utf-8-sig')
    rows, warnings = [], []
    lines = decode.split('\n')
    terminated = decode.endswith('\n')
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line, parse_constant=_reject_constant))
        except ValueError as exc:
            is_last = index == len(lines) - 1
            if is_last and not terminated and 'NON_FINITIVE' not in str(exc):
                warnings.append(f'{index}:TORN_TAIL_IGNORED')
                break
            raise ContractError(f'{index}:CORRUPT_LINE') from exc
    if rows and decode.endswith(chr(13)) and not any(w.endswith('TORN_TAIL_IGNORED') for w in warnings):
        # a lone CR at the end: an append interrupted between CR and LF. The row
        # parsed (CR is JSON whitespace) but it was never durably terminated.
        warnings.append(f'{len(lines) - 1}:UNTERMINATED_TAIL')
    return rows, warnings


def validate_trace(rows, catalog=None):
    """Chain, roles and span nesting of a process trace."""
    problems, warnings = [], []
    head = None
    started, parents, started_at, ended_at = {}, {}, {}, {}
    root = None
    last_ts = None
    verdicts = []
    for index, row in enumerate(rows):
        tag = f'{index}'
        if not isinstance(row, dict):
            problems.append(f'{tag}:NOT_AN_OBJECT')
            continue
        try:
            digest = row_digest(row)
        except ValueError:
            # a non-finite metric cannot even be hashed: tag it instead of crashing
            problems.append(f'{tag}:BAD_METRICS')
            continue
        if row.get('hash') != digest:
            problems.append(f'{tag}:TAMPERED')
            continue
        if row.get('prev') != head:
            problems.append(f'{tag}:CHAIN_BROKEN')
            continue
        head = row['hash']
        try:
            moment = _timestamp(row.get('ts'))
        except (ContractError, ValueError) as exc:
            problems.append(f'{tag}:{exc}')
            continue
        if last_ts is not None and moment < last_ts:
            problems.append(f'{tag}:TIMESTAMP_BACKWARDS')
        last_ts = moment
        event = row.get('event')
        role = row.get('role')
        if event not in EVENTS:
            warnings.append(f'{tag}:UNKNOWN_EVENT')
        if role not in ROLES:
            problems.append(f'{tag}:UNKNOWN_ROLE')
        trace_id = row.get('traceId')
        if not isinstance(trace_id, str) or not trace_id:
            problems.append(f'{tag}:MISSING_TRACE_ID')
        elif root is not None and trace_id != root:
            problems.append(f'{tag}:FOREIGN_TRACE_ID')
        metrics = row.get('metrics', {})
        if metrics and (not isinstance(metrics, dict)
                        or any(not isinstance(v, (int, float)) or isinstance(v, bool)
                                or not math.isfinite(v) for v in metrics.values())):
            problems.append(f'{tag}:BAD_METRICS')
        evidence = row.get('evidence', [])
        if evidence and (not isinstance(evidence, list)
                         or any(not isinstance(e, str) or not e for e in evidence)):
            problems.append(f'{tag}:BAD_EVIDENCE')
        span_id = row.get('spanId')
        if root is None and event != 'RUN_START':
            # a story that does not start at its beginning can hide anything before it
            problems.append(f'{tag}:ROOT_NOT_FIRST')
        if event == 'RUN_START':
            if root is not None:
                problems.append(f'{tag}:SECOND_ROOT')
            else:
                root = trace_id
        elif event == 'SPAN_START':
            kind = row.get('span')
            parent = row.get('parent')
            if kind not in SPAN_KINDS:
                problems.append(f'{tag}:UNKNOWN_SPAN_KIND')
            if not isinstance(span_id, str) or not span_id or span_id in started:
                problems.append(f'{tag}:BAD_OR_DUPLICATE_SPAN')
                continue
            if parent != root and parent not in started:
                problems.append(f'{tag}:ORPHAN_SPAN')
            started[span_id], parents[span_id], started_at[span_id] = moment, parent, moment
        elif event == 'SPAN_END':
            if span_id not in started or span_id in ended_at:
                problems.append(f'{tag}:END_WITHOUT_START')
                continue
            open_children = [s for s, p in parents.items()
                             if s in started and s not in ended_at and _ancestor(p, parents, span_id)]
            if open_children:
                problems.append(f"{tag}:UNCLOSED_CHILDREN:{','.join(sorted(open_children)[:3])}")
            ended_at[span_id] = moment
        elif event == 'EVAL_VERDICT':
            if role != 'evaluator':
                problems.append(f'{tag}:VERDICT_NOT_INDEPENDENT')
            if row.get('refs', {}).get('verdict') not in VERDICTS:
                problems.append(f'{tag}:BAD_VERDICT')
            elif root is not None:
                verdicts.append({'span': span_id, 'verdict': row['refs']['verdict'], 'ts': row.get('ts')})
        elif event == 'GATE_RESULT':
            refs = row.get('refs', {})
            gate_name = refs.get('gate') if isinstance(refs, dict) else None
            if not isinstance(gate_name, str) or not gate_name.strip() or refs.get('result') not in ('PASS', 'FAIL', 'BLOCKED'):
                problems.append(f'{tag}:INCOMPLETE_GATE')
        elif event == 'OPER':
            # Every file operation declares, at the moment it happens, what piece it
            # belongs to and where the file lives: no operation without a shelf slot.
            refs = row.get('refs', {})
            if not isinstance(refs, dict):
                problems.append(f'{tag}:INCOMPLETE_OPERATION')
                continue
            if refs.get('op') not in OPERATIONS:
                problems.append(f'{tag}:BAD_OPERATION')
            if not isinstance(refs.get('pieceId'), str) or not refs['pieceId']:
                problems.append(f'{tag}:OPERATION_WITHOUT_PIECE')
            if not isinstance(refs.get('path'), str) or not refs['path']:
                problems.append(f'{tag}:OPERATION_WITHOUT_PATH')
            problem = _location(tag, {'location': refs.get('location')})
            if problem:
                problems.append(problem)
        elif event == 'INCIDENT':
            # Annotate the problem, its root cause and the solution applied,
            # classified by catalog type so patterns surface (mejora continua).
            refs = row.get('refs', {})
            if not isinstance(refs, dict):
                problems.append(f'{tag}:INCOMPLETE_INCIDENT')
                continue
            if not isinstance(refs.get('type'), str) or not refs['type']:
                problems.append(f'{tag}:INCIDENT_WITHOUT_TYPE')
            elif catalog is not None and refs['type'] not in catalog:
                problems.append(f"{tag}:TYPE_NOT_IN_CATALOG:{refs['type']}")
            if not isinstance(refs.get('problem'), str) or not refs['problem']:
                problems.append(f'{tag}:INCIDENT_WITHOUT_PROBLEM')
            status = refs.get('status')
            if status not in INCIDENT_STATUSES:
                problems.append(f'{tag}:BAD_INCIDENT_STATUS')
            if status != 'OPEN' and (not isinstance(refs.get('solution'), str) or not refs['solution']):
                problems.append(f'{tag}:INCIDENT_WITHOUT_SOLUTION')
            if status in ('CLOSED', 'PREVENTED') and (not isinstance(refs.get('cause'), str) or not refs['cause']):
                problems.append(f'{tag}:INCIDENT_WITHOUT_CAUSE')
    if root is None:
        warnings.append('NO_ROOT')
        foreign_ids = {r.get('traceId') for r in rows if isinstance(r, dict)}
        if len(foreign_ids) > 1:
            problems.append('MULTIPLE_TRACE_IDS')
    still_open = sorted(set(started) - set(ended_at))
    if still_open:
        warnings.append('UNCLOSED_SPANS:' + ','.join(still_open[:5]))
    durations = {s: round((ended_at[s] - started_at[s]).total_seconds(), 3) for s in ended_at}
    by_kind = {}
    for span_id in started:
        kind = next((r.get('span') for r in rows if r.get('spanId') == span_id and r.get('event') == 'SPAN_START'), None)
        by_kind.setdefault(kind, 0)
        by_kind[kind] += 1
    problems.sort()
    incidents = [{'type': r.get('refs', {}).get('type'), 'status': r.get('refs', {}).get('status'),
                  'span': r.get('spanId')} for r in rows if r.get('event') == 'INCIDENT' and isinstance(r.get('refs'), dict)]
    by_type = {}
    for incident in incidents:
        by_type[incident['type']] = by_type.get(incident['type'], 0) + 1
    recurring = sorted(t for t, n in by_type.items() if n >= 2)
    return {'status': 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED',
            'events': len(rows), 'spans': by_kind, 'durations_seconds': durations,
            'verdicts': verdicts, 'spans_open': still_open,
            'incidents': {'total': len(incidents), 'by_type': by_type,
                          'recurring_types': recurring, 'open': sum(1 for i in incidents if i['status'] == 'OPEN')},
            'problems': problems, 'warnings': warnings}


def _ancestor(span, parents, target):
    seen = set()
    while span is not None and span not in seen:
        if span == target:
            return True
        seen.add(span)
        span = parents.get(span)
    return False


def _location(index, row):
    """The location of a piece, well formed. (kind, ref) or a problem tag."""
    location = row.get('location') if isinstance(row, dict) else None
    if not isinstance(location, dict) or location.get('kind') not in LOCATION_KINDS:
        return f'{index}:MISSING_OR_UNKNOWN_LOCATION'
    kind, ref = location['kind'], location.get('ref')
    if kind == 'commit' and not (isinstance(ref, str) and re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}', ref)):
        return f'{index}:BAD_COMMIT_REF'
    if kind == 'ledger' and not (isinstance(ref, int) and not isinstance(ref, bool) and ref > 0):
        return f'{index}:BAD_LEDGER_REF'
    if kind == 'backup' and not (isinstance(ref, str) and re.fullmatch(r'before-[0-9a-f]{32}', ref)):
        return f'{index}:BAD_BACKUP_REF'
    if kind == 'path':
        try:
            components(ref)
        except Denied:
            return f'{index}:BAD_PATH_REF'
    if kind in ('worktree', 'doc') and (not isinstance(ref, str) or not ref.strip()):
        return f'{index}:BAD_{kind.upper()}_REF'
    return None


def validate_inventory(rows, ledger=None, root=None):
    """Every piece: a known kind and state, evidence where it asserts something,
    and a shelf slot once it exists. Optional cross-checks against the mutation
    ledger and a checkout."""
    problems, warnings = [], []
    ledger_rows = None
    if ledger is not None:
        ledger_rows = []
        for line in Path(ledger).read_bytes().split(b'\n'):
            if not line.strip():
                continue
            try:
                row = json.loads(line.decode('utf-8'))
            except ValueError as exc:
                raise ContractError('LEDGER_UNREADABLE') from exc
            if not isinstance(row, dict):
                raise ContractError('LEDGER_UNREADABLE')
            ledger_rows.append(row)
    seen = set()
    for index, row in enumerate(rows):
        tag = f'{index}'
        if not isinstance(row, dict):
            problems.append(f'{tag}:NOT_AN_OBJECT')
            continue
        piece, kind = row.get('pieceId'), row.get('kind')
        state, phase = row.get('state'), row.get('phase')
        if not isinstance(piece, str) or not piece:
            problems.append(f'{tag}:MISSING_PIECE_ID')
            continue
        if piece in seen:
            problems.append(f'{tag}:DUPLICATE_PIECE')
        seen.add(piece)
        if kind not in STATES:
            problems.append(f'{tag}:UNKNOWN_KIND')
            continue
        if state not in STATES[kind]:
            problems.append(f'{tag}:BAD_STATE')
            continue
        if not isinstance(phase, str) or not PHASE.fullmatch(phase):
            problems.append(f'{tag}:BAD_PHASE')
        evidence = row.get('evidence') or []
        if evidence and (not isinstance(evidence, list)
                         or any(not isinstance(e, str) or not e for e in evidence)):
            problems.append(f'{tag}:BAD_EVIDENCE')
        if state in EVIDENCE_STATES and (not isinstance(evidence, list) or not evidence):
            problems.append(f'{tag}:EVIDENCE_REQUIRED')
        if state in PLACED_STATES:
            problem = _location(index, row)
            if problem:
                problems.append(problem)
                continue
            kind_of, ref = row['location']['kind'], row['location']['ref']
            if ledger_rows is not None and kind_of == 'ledger':
                if ref > len(ledger_rows):
                    problems.append(f'{tag}:LEDGER_LINE_MISSING')
                else:
                    recorded = ledger_rows[ref - 1]
                    expected = EVIDENCE_FOR.get(state)
                    if expected and recorded.get('op') != expected:
                        problems.append(f'{tag}:LEDGER_MISMATCH')
                    piece_tail = piece.rsplit('/', 1)[-1]
                    if kind == 'STEP' and recorded.get('stepId') != piece_tail and not str(recorded.get('stepId', '')).endswith('/' + piece_tail):
                        problems.append(f'{tag}:LEDGER_PIECE_MISMATCH')
            if root is not None and kind_of == 'path' and not (Path(root) / ref).exists():
                problems.append(f'{tag}:LOCATION_MISSING')
        elif row.get('location') is not None:
            problem = _location(index, row)
            if problem:
                problems.append(problem)
    problems.sort()
    return {'status': 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED',
            'pieces': len(rows), 'problems': problems, 'warnings': warnings}


def load_catalog(path):
    """Type ids of the incident catalog: references/cataloga-problemas.json."""
    document = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    types = document.get('types') if isinstance(document, dict) else None
    if not isinstance(types, list) or not types:
        raise ContractError('BAD_CATALOG')
    ids = set()
    for entry in types:
        if (not isinstance(entry, dict)
                or not isinstance(entry.get('id'), str) or not entry['id'].strip()
                or not isinstance(entry.get('nombre'), str) or not entry['nombre'].strip()
                or not isinstance(entry.get('prevencion'), str) or not entry['prevencion'].strip()):
            raise ContractError('BAD_CATALOG')
        if entry['id'] in ids:
            raise ContractError('BAD_CATALOG')
        ids.add(entry['id'])
    return ids


def load_run_state(path):
    """RUN-STATE.json: the where-am-I-now snapshot of a run. One JSON document."""
    state = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(state, dict):
        raise ContractError('BAD_RUN_STATE')
    return state


def validate_run_state(state, inventory_rows=None, trace_rows=None):
    """The snapshot a rehydration reads first: runId, phase, status, the frozen
    commits, and what is pending. Cross-checks against the inventory (every
    pending piece exists and is not already closed) and against the trace (same
    runId): the snapshot, the shelf and the story must tell one tale."""
    problems, warnings = [], []
    if not isinstance(state, dict):
        problems.append('NOT_AN_OBJECT')
        return {'status': 'BLOCKED', 'problems': problems, 'warnings': warnings}
    if state.get('version') != RUN_STATE_VERSION:
        problems.append('BAD_VERSION')
    run_id = state.get('runId')
    if not isinstance(run_id, str) or not run_id:
        problems.append('MISSING_RUN_ID')
    if not isinstance(state.get('phase'), str) or not PHASE.fullmatch(state['phase']):
        problems.append('BAD_PHASE')
    status = state.get('status')
    if status not in RUN_STATE_STATUS:
        problems.append('BAD_STATUS')
    for field in ('baselineCommit', 'lastVerifiedCommit'):
        ref = state.get(field)
        if not isinstance(ref, str) or not re.fullmatch(r'[a-f0-9]{40,64}', ref):
            problems.append(f'BAD_{field.upper()}')
    if not isinstance(state.get('worktree'), str) or not state['worktree']:
        problems.append('MISSING_WORKTREE')
    try:
        _timestamp(state.get('updatedAt'))
    except (ContractError, ValueError) as exc:
        problems.append(f'BAD_UPDATED_AT:{exc}')
    pending = state.get('pending', [])
    if not isinstance(pending, list):
        problems.append('BAD_PENDING')
        pending = []
    inventory_ids = {}
    if inventory_rows is not None:
        inventory_ids = {row.get('pieceId'): row for row in inventory_rows if isinstance(row, dict)}
    for index, item in enumerate(pending):
        tag = f'pending[{index}]'
        if not isinstance(item, dict) or not isinstance(item.get('pieceId'), str) or not item['pieceId']:
            problems.append(f'{tag}:BAD_PIECE')
            continue
        if not isinstance(item.get('why'), str) or not item['why']:
            problems.append(f'{tag}:MISSING_WHY')
        if inventory_rows is not None and item['pieceId'] not in inventory_ids:
            problems.append(f'{tag}:PIECE_NOT_ON_SHELF')
        elif inventory_rows is not None:
            piece_state = inventory_ids[item['pieceId']].get('state')
            if piece_state in TERMINAL_PIECE_STATES:
                warnings.append(f'{tag}:STALE_PIECE:{piece_state}')
    if trace_rows is not None:
        foreign = {r.get('traceId') for r in trace_rows if isinstance(r, dict) and r.get('traceId')}
        if foreign and (len(foreign) > 1 or foreign != {run_id}):
            problems.append('TRACE_RUN_ID_MISMATCH')
    if status == 'PENDING_VERIFICATION' and not state.get('verdictDueAt'):
        warnings.append('PENDING_WITHOUT_DEADLINE')
    problems.sort()
    return {'status': 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED',
            'runId': run_id, 'pending': len(pending),
            'problems': problems, 'warnings': warnings}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--trace', help='TRACE-LEDGER.jsonl: the process trace of the run')
    ap.add_argument('--inventory', help='INVENTARIO-PIEZAS.jsonl: every piece with state and location')
    ap.add_argument('--ledger', help='mutation ledger of the run, to cross-check ledger line locations')
    ap.add_argument('--root', help='checkout to verify path locations against')
    ap.add_argument('--catalog', help='incident type catalog (cataloga-problemas.json): INCIDENT types must be declared here')
    ap.add_argument('--run-state', help='RUN-STATE.json: the where-am-I snapshot, cross-checked with --inventory and --trace')
    a = ap.parse_args()
    if not a.trace and not a.inventory and not a.run_state:
        ap.error('specify --trace and/or --inventory and/or --run-state')
    try:
        result = {}
        statuses = []
        catalog = load_catalog(a.catalog) if a.catalog else None
        trace_rows = inventory_rows = None
        if a.trace:
            trace_rows, trace_warnings = read_events(a.trace)
            result['trace'] = validate_trace(trace_rows, catalog)
            result['trace']['warnings'] += trace_warnings
            statuses.append(result['trace']['status'])
        if a.inventory:
            inventory_rows, warnings = read_events(a.inventory)
            result['inventory'] = validate_inventory(inventory_rows, a.ledger, a.root)
            result['inventory']['warnings'] += warnings
            statuses.append(result['inventory']['status'])
        if a.run_state:
            result['run_state'] = validate_run_state(load_run_state(a.run_state), inventory_rows, trace_rows)
            statuses.append(result['run_state']['status'])
        result['status'] = ('BLOCKED' if 'BLOCKED' in statuses
                            else 'PARTIAL' if 'PARTIAL' in statuses else 'VERIFIED')
    except (ContractError, ValueError, OSError, KeyError, TypeError, RecursionError, AttributeError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'VERIFIED' else 1


if __name__ == '__main__':
    sys.exit(main())
