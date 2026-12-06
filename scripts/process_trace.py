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
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from path_policy import components, is_link_or_junction, Denied
from teseo_runner import row_digest  # one canonical form for both chains (D-01)

EVENTS = {'RUN_START', 'SPAN_START', 'SPAN_END', 'GATE_RESULT', 'EVAL_VERDICT', 'REHYDRATE', 'INCIDENT',
          'OPER'}
OPERATIONS = {'created', 'edited', 'modified'}
INCIDENT_STATUSES = {'OPEN', 'MITIGATED', 'CLOSED', 'PREVENTED'}
RUN_STATE_VERSION = 'teseo-run-state-v1'
RUN_STATE_STATUS = {'PLANNING', 'EXECUTING', 'PENDING_VERIFICATION', 'BLOCKED', 'CLOSED'}
RUN_STATE_TRANSITIONS = {
    'PLANNING': {'PLANNING', 'EXECUTING', 'BLOCKED'},
    'EXECUTING': {'EXECUTING', 'PENDING_VERIFICATION', 'BLOCKED', 'CLOSED'},
    'PENDING_VERIFICATION': {'PENDING_VERIFICATION', 'EXECUTING', 'BLOCKED', 'CLOSED'},
    'BLOCKED': {'BLOCKED', 'PLANNING', 'EXECUTING', 'PENDING_VERIFICATION'},
    'CLOSED': set(),  # terminal: a closed run cannot be reopened or mutated
}
RUN_MODES = {'brownfield', 'greenfield'}
TERMINAL_PIECE_STATES = {'VERIFIED', 'RETIRED', 'CONSUMED', 'MERGED', 'RECOVERED', 'ARCHIVED', 'CONSERVED'}
CLOSED_PIECE_STATES = TERMINAL_PIECE_STATES | {'FINAL', 'NOT_APPLICABLE'}
SPAN_KINDS = {'RUN', 'PHASE', 'SPRINT', 'STEP', 'GATE', 'EVAL'}
ROLES = {'executor', 'coordinator', 'evaluator'}
VERDICTS = {'VERIFIED', 'PARTIAL', 'BLOCKED'}
PHASE = re.compile(r'^(0[A-G]|[1-5])$')
PHASE_SPAN = re.compile(r'^(?:FASE|PHASE)[-_]?(0[A-G]|[1-5])(?:[-_].+)?$', re.IGNORECASE)
SHA256_HEX = re.compile(r'^[a-f0-9]{64}$')
VERDICT_LINE = re.compile(
    r'^\s*(?:[-*]\s*)?(?:\*\*|`)?(?:estado|veredicto|verdict)(?:\*\*|`)?\s*:\s*(?:\*\*|`)?(VERIFIED|PARTIAL|BLOCKED)(?:\*\*|`)?\b',
    re.IGNORECASE | re.MULTILINE,
)
DISPOSITION_FIELDS = ('what', 'purpose', 'usedFor', 'whyObsolete')
DISPOSITION_ACTIONS = {'ELIMINAR', 'CONSERVAR', 'ARCHIVAR'}
INVENTORY_KINDS = {'FINDING', 'SEGMENT', 'STEP', 'BATCH', 'BACKUP', 'WORKTREE', 'ARTIFACT', 'DOC', 'UNUSED'}
STATES = {
    'FINDING': {'CANDIDATE', 'CONFIRMED', 'NOT_APPLICABLE', 'PLANNED', 'APPLIED', 'VERIFIED', 'RETIRED'},
    'SEGMENT': {'PLANNED', 'APPLIED', 'VERIFIED', 'RETIRED'},
    'STEP': {'PLANNED', 'APPLIED', 'RECOVERED', 'VERIFIED'},
    'BATCH': {'PLANNED', 'INTEGRATED', 'VERIFIED', 'RED'},
    'BACKUP': {'HELD', 'CONSUMED'},
    'WORKTREE': {'ACTIVE', 'MERGED', 'RETIRED'},
    'ARTIFACT': {'DRAFT', 'FINAL'},
    'DOC': {'DRAFT', 'FINAL'},
    'UNUSED': {'CANDIDATE', 'CONFIRMED', 'RETIRED', 'ARCHIVED', 'CONSERVED'},
}
PIECE_TRANSITIONS = {
    'FINDING': {
        'CANDIDATE': {'CANDIDATE', 'CONFIRMED', 'NOT_APPLICABLE'},
        'CONFIRMED': {'CONFIRMED', 'PLANNED', 'NOT_APPLICABLE', 'RETIRED'},
        'PLANNED': {'PLANNED', 'APPLIED', 'RETIRED'},
        'APPLIED': {'APPLIED', 'VERIFIED', 'RETIRED'},
        'VERIFIED': {'VERIFIED', 'RETIRED'},
        'NOT_APPLICABLE': set(),
        'RETIRED': set(),
    },
    'SEGMENT': {
        'PLANNED': {'PLANNED', 'APPLIED', 'RETIRED'},
        'APPLIED': {'APPLIED', 'VERIFIED', 'RETIRED'},
        'VERIFIED': {'VERIFIED', 'RETIRED'},
        'RETIRED': set(),
    },
    'STEP': {
        'PLANNED': {'PLANNED', 'APPLIED', 'VERIFIED'},
        'APPLIED': {'APPLIED', 'VERIFIED', 'RECOVERED'},
        'VERIFIED': {'VERIFIED', 'RECOVERED'},
        'RECOVERED': set(),  # closed: re-applying requires a new stepId
    },
    'BATCH': {
        'PLANNED': {'PLANNED', 'INTEGRATED', 'RED'},
        'INTEGRATED': {'INTEGRATED', 'VERIFIED', 'RED'},
        'RED': {'RED', 'PLANNED'},  # a red batch must be replanned, never promoted directly to VERIFIED
        'VERIFIED': {'VERIFIED'},
    },
    'BACKUP': {
        'HELD': {'HELD', 'CONSUMED'},
        'CONSUMED': set(),
    },
    'WORKTREE': {
        'ACTIVE': {'ACTIVE', 'MERGED', 'RETIRED'},
        'MERGED': {'MERGED', 'RETIRED'},
        'RETIRED': set(),
    },
    'ARTIFACT': {
        'DRAFT': {'DRAFT', 'FINAL'},
        'FINAL': {'FINAL'},
    },
    'DOC': {
        'DRAFT': {'DRAFT', 'FINAL'},
        'FINAL': {'FINAL'},
    },
    'UNUSED': {
        'CANDIDATE': {'CANDIDATE', 'CONFIRMED'},
        'CONFIRMED': {'CONFIRMED', 'RETIRED', 'ARCHIVED', 'CONSERVED'},
        'RETIRED': set(),
        'ARCHIVED': set(),
        'CONSERVED': set(),
    },
}


def allowed_run_transition(current_status: str, next_status: str) -> bool:
    return next_status in RUN_STATE_TRANSITIONS.get(current_status, set())


def allowed_piece_transition(kind: str, current_state: str, next_state: str) -> bool:
    return next_state in PIECE_TRANSITIONS.get(kind, {}).get(current_state, set())
PLACED_STATES = set().union(*STATES.values()) - {'CANDIDATE', 'NOT_APPLICABLE', 'PLANNED', 'DRAFT'}
EVIDENCE_STATES = {'CONFIRMED', 'APPLIED', 'RECOVERED', 'VERIFIED', 'INTEGRATED', 'RED',
                   'CONSUMED', 'MERGED', 'RETIRED', 'ARCHIVED', 'CONSERVED', 'FINAL'}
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


def _recorded_phases(trace_rows):
    """Phases explicitly opened by PHASE spans in the trace."""
    phases = set()
    for row in trace_rows:
        if not isinstance(row, dict) or row.get('event') != 'SPAN_START' or row.get('span') != 'PHASE':
            continue
        refs = row.get('refs')
        if isinstance(refs, dict) and isinstance(refs.get('phase'), str) and PHASE.fullmatch(refs['phase']):
            phases.add(refs['phase'])
            continue
        span_id = row.get('spanId')
        if isinstance(span_id, str):
            match = PHASE_SPAN.fullmatch(span_id.strip())
            if match:
                phases.add(match.group(1).upper())
    return phases


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _declared_verdict_in_file(raw: bytes) -> str | None:
    """Extract an explicit verdict declared inside the evaluator artifact, if any."""
    text = raw.decode('utf-8', errors='replace').strip()
    if text.startswith('{'):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and isinstance(obj.get('verdict'), str):
                v = obj['verdict'].strip().upper()
                if v in VERDICTS:
                    return v
        except ValueError:
            pass
    matches = [m.group(1).upper() for m in VERDICT_LINE.finditer(text)]
    if len(set(matches)) == 1:
        return matches[0]
    return None


def _check_evaluator_dir(evaluator_dir, root=None, trace_path=None):
    """Validate that the evaluator's directory is genuinely separate from worktree and trace."""
    problems = []
    ev = Path(evaluator_dir)
    if is_link_or_junction(ev) or not ev.is_dir():
        return None, ['EVALUATOR_DIR_INVALID']
    ev_resolved = ev.resolve()
    if root is not None:
        root_resolved = Path(root).resolve()
        if _overlaps(ev_resolved, root_resolved):
            problems.append('EVALUATOR_DIR_OVERLAPS_WORKTREE')
    if trace_path is not None:
        trace_parent = Path(trace_path).resolve().parent
        if _overlaps(ev_resolved, trace_parent):
            problems.append('EVALUATOR_DIR_NOT_SEPARATE')
    if os.name == 'posix' and (ev_resolved.stat().st_mode & 0o022):
        problems.append('EVALUATOR_DIR_UNSAFE_PERMISSIONS')
    return ev_resolved, problems


def validate_trace(rows, catalog=None, evaluator_dir=None, root=None, trace_path=None):
    """Chain, roles and span nesting of a process trace."""
    problems, warnings = [], []
    eval_root = None
    root_resolved = Path(root).resolve() if root is not None else None
    trace_parent = Path(trace_path).resolve().parent if trace_path is not None else None
    if evaluator_dir is not None:
        eval_root, ev_problems = _check_evaluator_dir(evaluator_dir, root=root, trace_path=trace_path)
        problems.extend(ev_problems)
    head = None
    started, parents, started_at, ended_at = {}, {}, {}, {}
    root_id = None
    last_ts = None
    verdicts = []
    corroborated_verdicts = 0
    referenced_verdicts = 0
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
        elif root_id is not None and trace_id != root_id:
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
        if root_id is None and event != 'RUN_START':
            # a story that does not start at its beginning can hide anything before it
            problems.append(f'{tag}:ROOT_NOT_FIRST')
        if event == 'RUN_START':
            if root_id is not None:
                problems.append(f'{tag}:SECOND_ROOT')
            else:
                root_id = trace_id
        elif event == 'SPAN_START':
            kind = row.get('span')
            parent = row.get('parent')
            if kind not in SPAN_KINDS:
                problems.append(f'{tag}:UNKNOWN_SPAN_KIND')
            if not isinstance(span_id, str) or not span_id or span_id in started:
                problems.append(f'{tag}:BAD_OR_DUPLICATE_SPAN')
                continue
            if parent != root_id and parent not in started:
                problems.append(f'{tag}:ORPHAN_SPAN')
            elif parent in ended_at:
                problems.append(f'{tag}:PARENT_ALREADY_CLOSED')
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
            refs = row.get('refs', {}) if isinstance(row.get('refs'), dict) else {}
            if refs.get('verdict') not in VERDICTS:
                problems.append(f'{tag}:BAD_VERDICT')
            else:
                verdict_file = refs.get('verdictFile')
                verdict_sha = refs.get('verdictSha256')
                has_ref = (isinstance(verdict_file, str) and bool(verdict_file)
                           and isinstance(verdict_sha, str) and bool(SHA256_HEX.fullmatch(verdict_sha)))
                if has_ref:
                    try:
                        components(verdict_file)
                    except Denied:
                        problems.append(f'{tag}:BAD_VERDICT_FILE')
                        has_ref = False
                if has_ref:
                    referenced_verdicts += 1
                if evaluator_dir is not None:
                    if not has_ref:
                        problems.append(f'{tag}:EVAL_VERDICT_UNCORROBORATED')
                    elif eval_root is not None:
                        parts = components(verdict_file)
                        cur = eval_root
                        link_hit = False
                        for part in parts:
                            cur = cur / part
                            if is_link_or_junction(cur):
                                link_hit = True
                                break
                        target_file = cur
                        if (link_hit or not target_file.is_file()
                                or not target_file.resolve().is_relative_to(eval_root)
                                or (root_resolved is not None and target_file.resolve().is_relative_to(root_resolved))
                                or (trace_parent is not None and target_file.resolve().is_relative_to(trace_parent))):
                            problems.append(f'{tag}:EVAL_VERDICT_FILE_MISSING')
                        else:
                            raw_verdict = target_file.read_bytes()
                            actual_sha = hashlib.sha256(raw_verdict).hexdigest()
                            declared = _declared_verdict_in_file(raw_verdict)
                            if actual_sha != verdict_sha:
                                problems.append(f'{tag}:EVAL_VERDICT_HASH_MISMATCH')
                            elif declared is not None and declared != refs['verdict']:
                                problems.append(f'{tag}:EVAL_VERDICT_CONTENT_MISMATCH')
                            else:
                                corroborated_verdicts += 1
                if root_id is not None:
                    verdicts.append({'span': span_id, 'verdict': refs['verdict'], 'ts': row.get('ts')})
        elif event == 'GATE_RESULT':
            refs = row.get('refs', {})
            gate_name = refs.get('gate') if isinstance(refs, dict) else None
            if not isinstance(gate_name, str) or not gate_name.strip() or refs.get('result') not in ('PASS', 'FAIL', 'BLOCKED'):
                problems.append(f'{tag}:INCOMPLETE_GATE')
            elif refs.get('result') == 'PASS':
                # Prevent recording a 0-byte log SHA-256 (e3b0c442...) as a valid PASS gate.
                empty_sha = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
                ev_list = row.get('evidence', []) if isinstance(row.get('evidence'), list) else []
                if any(empty_sha in str(item).lower() for item in ev_list) or empty_sha in json.dumps(refs).lower():
                    problems.append(f'{tag}:EMPTY_LOG_HASH_MARKED_PASS')
        elif event == 'OPER':
            # Every file operation declares, at the moment it happens, what piece it
            # belongs to and where the file lives: no operation without a shelf slot.
            refs = row.get('refs', {})
            if not isinstance(refs, dict):
                problems.append(f'{tag}:INCOMPLETE_OPERATION')
                continue
            if refs.get('op') not in OPERATIONS:
                problems.append(f'{tag}:BAD_OPERATION')
            if not isinstance(refs.get('pieceId'), str) or not refs['pieceId'].strip():
                problems.append(f'{tag}:OPERATION_WITHOUT_PIECE')
            if not isinstance(refs.get('path'), str) or not refs['path'].strip():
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
            if not isinstance(refs.get('type'), str) or not refs['type'].strip():
                problems.append(f'{tag}:INCIDENT_WITHOUT_TYPE')
            elif catalog is not None and refs['type'] not in catalog:
                problems.append(f"{tag}:TYPE_NOT_IN_CATALOG:{refs['type']}")
            if not isinstance(refs.get('problem'), str) or not refs['problem'].strip():
                problems.append(f'{tag}:INCIDENT_WITHOUT_PROBLEM')
            status = refs.get('status')
            if status not in INCIDENT_STATUSES:
                problems.append(f'{tag}:BAD_INCIDENT_STATUS')
            if status != 'OPEN' and (not isinstance(refs.get('solution'), str) or not refs['solution'].strip()):
                problems.append(f'{tag}:INCIDENT_WITHOUT_SOLUTION')
            if status in ('CLOSED', 'PREVENTED') and (not isinstance(refs.get('cause'), str) or not refs['cause'].strip()):
                problems.append(f'{tag}:INCIDENT_WITHOUT_CAUSE')
    if root_id is None:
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
    if not verdicts:
        provenance = 'NONE'
    elif evaluator_dir is not None and corroborated_verdicts == len(verdicts):
        provenance = 'CORROBORATED_EXTERNAL'
    elif referenced_verdicts == len(verdicts):
        provenance = 'HASH_REFERENCED'
    else:
        provenance = 'SELF_DECLARED_IN_TRACE'
    return {'status': 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED',
            'events': len(rows), 'spans': by_kind, 'durations_seconds': durations,
            'verdicts': verdicts, 'evaluator_provenance': provenance,
            'spans_open': still_open,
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


def _validate_disposition(tag, disposition):
    """Validate mandatory metadata for unused/obsolete files in the manifest.

    Requires: what (que es), purpose (para que sirve), usedFor (para que se
    utilizo), whyObsolete (por que quedo desactualizado), and action
    (ELIMINAR | CONSERVAR | ARCHIVAR).
    """
    problems = []
    if not isinstance(disposition, dict):
        return [f'{tag}:MISSING_DISPOSITION']
    for field in DISPOSITION_FIELDS:
        val = disposition.get(field)
        if not isinstance(val, str) or not val.strip():
            problems.append(f'{tag}:BAD_DISPOSITION_{field.upper()}')
    action = disposition.get('action')
    if action not in DISPOSITION_ACTIONS:
        problems.append(f'{tag}:BAD_DISPOSITION_ACTION')
    return problems


def validate_inventory(rows, ledger=None, root=None, trace_rows=None):
    """Every piece: a known kind and state, evidence where it asserts something,
    and a shelf slot once it exists. Optional cross-checks against the mutation
    ledger, checkout and process trace."""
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
    placed_phases = set()
    placed_steps = []
    unused_by_action = {}
    unused_total = 0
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
        if kind == 'UNUSED':
            unused_total += 1
            if state != 'CANDIDATE' or 'disposition' in row:
                disp_problems = _validate_disposition(tag, row.get('disposition'))
                problems.extend(disp_problems)
                if not disp_problems:
                    act = row['disposition']['action']
                    unused_by_action[act] = unused_by_action.get(act, 0) + 1
        elif 'disposition' in row and row['disposition'] is not None:
            problems.extend(_validate_disposition(tag, row['disposition']))
        if state in PLACED_STATES:
            if isinstance(phase, str) and PHASE.fullmatch(phase):
                placed_phases.add(phase)
            problem = _location(index, row)
            if problem:
                problems.append(problem)
                continue
            kind_of, ref = row['location']['kind'], row['location']['ref']
            if kind == 'STEP':
                placed_steps.append((piece, kind_of))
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
    if trace_rows is not None:
        recorded_phases = _recorded_phases(trace_rows)
        if placed_phases:
            missing_phases = sorted(placed_phases - recorded_phases)
            if missing_phases:
                warnings.append('INVENTORY_PHASE_NOT_IN_TRACE:' + ','.join(missing_phases))
        oper_pieces = {
            r.get('refs', {}).get('pieceId') for r in trace_rows
            if isinstance(r, dict) and r.get('event') == 'OPER' and isinstance(r.get('refs'), dict)
        }
        step_spans = {
            r.get('spanId') for r in trace_rows
            if isinstance(r, dict) and r.get('event') == 'SPAN_START' and r.get('span') == 'STEP'
        }
        ledger_steps = set()
        if ledger_rows is not None:
            for r in ledger_rows:
                if r.get('op') in ('COMMITTED', 'RECOVER') and isinstance(r.get('stepId'), str):
                    ledger_steps.add(r['stepId'])
        untraced = []
        for piece_id, loc_kind in placed_steps:
            tail = piece_id.rsplit('/', 1)[-1]
            in_ledger = loc_kind == 'ledger' or piece_id in ledger_steps or tail in ledger_steps
            if not (in_ledger or piece_id in oper_pieces or piece_id in step_spans or tail in step_spans):
                untraced.append(piece_id)
        if untraced:
            warnings.append('UNTRACED_CODE_MUTATIONS:' + ','.join(sorted(untraced)[:5]))
    problems.sort()
    summary = {'status': 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED',
               'pieces': len(rows), 'problems': problems, 'warnings': warnings}
    if unused_total:
        summary['unused_manifest'] = {'total': unused_total, 'by_action': dict(sorted(unused_by_action.items()))}
    return summary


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
    if 'mode' in state and state['mode'] not in RUN_MODES:
        problems.append('BAD_MODE')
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
        recorded_phases = _recorded_phases(trace_rows)
        phase_val = state.get('phase')
        if status != 'PLANNING' and isinstance(phase_val, str) and PHASE.fullmatch(phase_val) and phase_val not in recorded_phases:
            warnings.append(f'PHASE_NOT_IN_TRACE:{phase_val}')
    if status == 'CLOSED':
        if pending:
            problems.append('CLOSED_WITH_PENDING')
        if inventory_rows is not None:
            open_pieces = []
            for row in inventory_rows:
                if not isinstance(row, dict) or not isinstance(row.get('pieceId'), str):
                    continue
                k, st = row.get('kind'), row.get('state')
                if k == 'BATCH' and st == 'RED':
                    problems.append('CLOSED_WITH_RED_BATCH')
                elif k == 'WORKTREE' and st == 'ACTIVE':
                    problems.append('CLOSED_WITH_ACTIVE_WORKTREE')
                elif k == 'BACKUP' and st == 'HELD':
                    continue  # unconsumed backups legitimately stay held after a clean run
                elif st not in CLOSED_PIECE_STATES:
                    open_pieces.append(row['pieceId'])
            if open_pieces:
                warnings.append('CLOSED_WITH_OPEN_PIECES:' + ','.join(sorted(open_pieces)[:5]))
        if trace_rows is not None:
            trace_summary = validate_trace(trace_rows)
            if trace_summary['problems']:
                problems.append('CLOSED_WITH_TRACE_PROBLEMS')
            if trace_summary['spans_open']:
                problems.append('CLOSED_WITH_OPEN_SPANS')
            if not trace_summary['verdicts']:
                problems.append('CLOSED_WITHOUT_EVAL_VERDICT')
            else:
                last_verdict = trace_summary['verdicts'][-1]['verdict']
                if last_verdict == 'BLOCKED':
                    problems.append('CLOSED_WITH_BLOCKED_VERDICT')
                declared_verdict = state.get('verdict')
                if declared_verdict is not None and declared_verdict != last_verdict:
                    problems.append('CLOSED_VERDICT_MISMATCH')
            if trace_summary['incidents']['open'] > 0:
                warnings.append(f"CLOSED_WITH_OPEN_INCIDENTS:{trace_summary['incidents']['open']}")
    if status == 'PENDING_VERIFICATION' and not state.get('verdictDueAt'):
        warnings.append('PENDING_WITHOUT_DEADLINE')
    problems.sort()
    return {'status': 'BLOCKED' if problems else 'PARTIAL' if warnings else 'VERIFIED',
            'runId': run_id, 'pending': len(pending),
            'problems': problems, 'warnings': warnings}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--state-dir', type=Path, help='durable state directory (auto-resolves TRACE-LEDGER, INVENTARIO-PIEZAS, RUN-STATE and optional ledger.jsonl)')
    ap.add_argument('--trace', help='TRACE-LEDGER.jsonl: the process trace of the run')
    ap.add_argument('--inventory', help='INVENTARIO-PIEZAS.jsonl: every piece with state and location')
    ap.add_argument('--ledger', help='mutation ledger of the run, to cross-check ledger line locations')
    ap.add_argument('--root', help='checkout to verify path locations against')
    ap.add_argument('--catalog', help='incident type catalog (cataloga-problemas.json): INCIDENT types must be declared here')
    ap.add_argument('--run-state', help='RUN-STATE.json: the where-am-I snapshot, cross-checked with --inventory and --trace')
    ap.add_argument('--evaluator-dir', help='external read-only evaluator directory to corroborate EVAL_VERDICT file hashes')
    a = ap.parse_args()
    if a.state_dir is not None:
        sd = Path(a.state_dir)
        if is_link_or_junction(sd) or not sd.is_dir():
            print(json.dumps({'status': 'BLOCKED', 'reason': 'INVALID_STATE_DIR'}))
            return 2
        if not a.trace and (sd / 'TRACE-LEDGER.jsonl').is_file():
            a.trace = str(sd / 'TRACE-LEDGER.jsonl')
        if not a.inventory and (sd / 'INVENTARIO-PIEZAS.jsonl').is_file():
            a.inventory = str(sd / 'INVENTARIO-PIEZAS.jsonl')
        if not a.run_state and (sd / 'RUN-STATE.json').is_file():
            a.run_state = str(sd / 'RUN-STATE.json')
        if not a.ledger and (sd / 'ledger.jsonl').is_file():
            a.ledger = str(sd / 'ledger.jsonl')
    if not a.trace and not a.inventory and not a.run_state:
        ap.error('specify --state-dir, --trace, --inventory and/or --run-state')
    try:
        result = {}
        statuses = []
        catalog = load_catalog(a.catalog) if a.catalog else None
        trace_rows = inventory_rows = None
        if a.trace:
            trace_rows, trace_warnings = read_events(a.trace)
            result['trace'] = validate_trace(trace_rows, catalog, evaluator_dir=a.evaluator_dir,
                                             root=a.root, trace_path=a.trace)
            result['trace']['warnings'] += trace_warnings
            if trace_warnings and result['trace']['status'] == 'VERIFIED':
                result['trace']['status'] = 'PARTIAL'
            statuses.append(result['trace']['status'])
        if a.inventory:
            inventory_rows, warnings = read_events(a.inventory)
            result['inventory'] = validate_inventory(inventory_rows, a.ledger, a.root, trace_rows=trace_rows)
            result['inventory']['warnings'] += warnings
            if warnings and result['inventory']['status'] == 'VERIFIED':
                result['inventory']['status'] = 'PARTIAL'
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
