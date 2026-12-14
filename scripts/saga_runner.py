#!/usr/bin/env python3
"""Teseo v2.5: deterministic SAGA orchestrator with reverse compensation & retry.

Guarantees that multi-step workflows never leave partial state behind:
  - Input sanity filter: every step must declare a unique non-empty id, an action
    callable, and an explicit compensating callable.
  - On failure at step k: executes compensations in strict reverse order
    (k-1 -> ... -> 0) to restore the prior verified state.
  - Supports bounded retries (max_retries) ONLY after full compensation succeeds.
  - If any compensation fails, halts immediately with status BLOCKED and reason
    COMPENSATION_FAILED (never fakes rollback or silently retries).
"""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import state_snapshot  # noqa: E402
from teseo_vocab import (  # noqa: E402
    KNOWN_VALIDATOR_STATUSES as KNOWN_STATUSES,
    PASS_STATUSES,
    validate_optional_schema_version,
)

RESERVED_STEP_IDS = frozenset({'__validate__'})
MAX_ALLOWED_RETRIES = 10


class SagaError(ValueError):
    pass


class _InvalidValidatorOutput(SagaError):
    pass


@dataclass(frozen=True)
class SagaStep:
    step_id: str
    action: Callable[[dict[str, Any]], Any]
    compensate: Callable[[dict[str, Any]], Any]


def _persist_saga_result(state_dir: Path | None, span_id: str | None, result: dict[str, Any]) -> None:
    if state_dir is None:
        return
    import teseo_state  # noqa: E402
    ref_id = span_id if isinstance(span_id, str) and span_id.strip() else 'saga-run'
    summary = (
        f"status={result.get('status')} attempts={result.get('attempts')} "
        f"compensated={result.get('compensated')} reason={result.get('reason', 'OK')}"
    )
    tags = ['saga', str(result.get('status', 'UNKNOWN')).lower()]
    if result.get('reason'):
        tags.append(str(result['reason']).lower())
    teseo_state.record_domain_memory(
        Path(state_dir), 'saga', ref_id, 'scripts/saga_runner.py', summary, tags=tags,
    )


def _check_retry_and_idempotency(
    max_retries: int,
    idempotency_key: str | None,
    idempotency_store: set[str] | None,
) -> dict[str, Any] | None:
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise SagaError('INVALID_MAX_RETRIES')
    if max_retries > MAX_ALLOWED_RETRIES:
        raise SagaError(f'RETRY_STORM_LIMIT_EXCEEDED:{max_retries}>{MAX_ALLOWED_RETRIES}')
    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise SagaError('INVALID_IDEMPOTENCY_KEY')
        if idempotency_store is not None:
            if not isinstance(idempotency_store, set):
                raise SagaError('INVALID_IDEMPOTENCY_STORE')
            if idempotency_key in idempotency_store:
                return {
                    'status': 'VERIFIED',
                    'idempotentReplay': True,
                    'idempotencyKey': idempotency_key,
                    'attempts': 0,
                    'compensated': False,
                    'history': [],
                }
    return None


def run_saga(
    steps: list[SagaStep],
    *,
    context: dict[str, Any] | None = None,
    max_retries: int = 0,
    state_dir: Path | None = None,
    span_id: str | None = None,
    idempotency_key: str | None = None,
    idempotency_store: set[str] | None = None,
) -> dict[str, Any]:
    """Execute steps with ACID/SAGA reverse compensation, idempotency guard & bounded retry."""
    if not isinstance(steps, list) or not steps:
        raise SagaError('EMPTY_SAGA_STEPS')
    replay = _check_retry_and_idempotency(max_retries, idempotency_key, idempotency_store)
    if replay is not None:
        return replay
    if context is not None and not isinstance(context, dict):
        raise SagaError('INVALID_CONTEXT')

    seen: set[str] = set()
    for st in steps:
        if not isinstance(st, SagaStep) or not isinstance(st.step_id, str) or not st.step_id.strip():
            raise SagaError('INVALID_SAGA_STEP')
        if st.step_id in RESERVED_STEP_IDS:
            raise SagaError(f'RESERVED_STEP_ID:{st.step_id}')
        if st.step_id in seen:
            raise SagaError(f'DUPLICATE_SAGA_STEP:{st.step_id}')
        if not callable(st.action) or not callable(st.compensate):
            raise SagaError(f'STEP_MISSING_CALLABLE:{st.step_id}')
        seen.add(st.step_id)

    ctx = {} if context is None else context
    history: list[dict[str, Any]] = []

    for attempt in range(1, max_retries + 2):
        completed: list[SagaStep] = []
        failed_step: str | None = None
        failure_error: str | None = None

        for st in steps:
            try:
                st.action(ctx)
                completed.append(st)
                history.append({'attempt': attempt, 'stepId': st.step_id, 'phase': 'EXECUTE', 'status': 'OK'})
            except Exception as exc:
                failed_step = st.step_id
                failure_error = f'{type(exc).__name__}:{exc}'
                history.append({
                    'attempt': attempt, 'stepId': st.step_id, 'phase': 'EXECUTE',
                    'status': 'FAIL', 'error': failure_error,
                })
                break

        if failed_step is None:
            if idempotency_key is not None and idempotency_store is not None:
                idempotency_store.add(idempotency_key)
            res = {
                'status': 'VERIFIED',
                'attempts': attempt,
                'compensated': False,
                'history': history,
            }
            if idempotency_key is not None:
                res['idempotencyKey'] = idempotency_key
            _persist_saga_result(state_dir, span_id, res)
            return res

        # Reverse compensation: undo completed steps from last to first
        comp_errors: list[str] = []
        for st in reversed(completed):
            try:
                st.compensate(ctx)
                history.append({'attempt': attempt, 'stepId': st.step_id, 'phase': 'COMPENSATE', 'status': 'OK'})
            except Exception as exc:
                err = f'{st.step_id}:{type(exc).__name__}:{exc}'
                comp_errors.append(err)
                history.append({
                    'attempt': attempt, 'stepId': st.step_id, 'phase': 'COMPENSATE',
                    'status': 'FAIL', 'error': err,
                })

        if comp_errors:
            res = {
                'status': 'BLOCKED',
                'reason': 'COMPENSATION_FAILED',
                'attempts': attempt,
                'failedStep': failed_step,
                'failureError': failure_error,
                'compensationErrors': comp_errors,
                'history': history,
            }
            _persist_saga_result(state_dir, span_id, res)
            return res

        if attempt > max_retries:
            res = {
                'status': 'BLOCKED',
                'reason': 'SAGA_ROLLED_BACK',
                'attempts': attempt,
                'compensated': True,
                'failedStep': failed_step,
                'failureError': failure_error,
                'history': history,
            }
            _persist_saga_result(state_dir, span_id, res)
            return res

    return {'status': 'BLOCKED', 'reason': 'SAGA_EXHAUSTED', 'history': history}


def run_declarative_plan(plan: dict[str, Any], *, state_dir: Path | None = None) -> dict[str, Any]:
    """Execute a declarative JSON SAGA plan (simulation/validation/idempotency CLI bridge)."""
    if not isinstance(plan, dict):
        raise SagaError('PLAN_NOT_OBJECT')
    ver_err = validate_optional_schema_version(plan, 'saga_plan')
    if ver_err:
        raise SagaError(ver_err)
    raw_steps = plan.get('steps')
    if not isinstance(raw_steps, list) or not raw_steps:
        raise SagaError('EMPTY_SAGA_STEPS')
    max_retries = plan.get('maxRetries', 0)
    idem_key = plan.get('idempotencyKey')
    span_id = plan.get('spanId')
    completed_keys = set(plan.get('completedIdempotencyKeys', [])) if isinstance(plan.get('completedIdempotencyKeys'), list) else None

    ctx: dict[str, Any] = {'events': []}
    steps: list[SagaStep] = []
    for item in raw_steps:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id'].strip():
            raise SagaError('INVALID_SAGA_STEP')
        sid = item['id']
        fail_times = item.get('failTimes', 0)
        if isinstance(fail_times, bool) or not isinstance(fail_times, int) or fail_times < 0:
            raise SagaError(f'INVALID_FAIL_TIMES:{sid}')
        counter = {'n': 0}

        def _make_action(step_id: str, limit: int, cnt: dict[str, int]):
            def _act(c: dict[str, Any]):
                cnt['n'] += 1
                c['events'].append(f'exec:{step_id}#{cnt["n"]}')
                if cnt['n'] <= limit:
                    raise RuntimeError(f'SIMULATED_FAIL:{step_id}')
            return _act

        def _make_comp(step_id: str):
            def _comp(c: dict[str, Any]):
                c['events'].append(f'comp:{step_id}')
            return _comp

        steps.append(SagaStep(sid, _make_action(sid, fail_times, counter), _make_comp(sid)))

    return run_saga(
        steps, context=ctx, max_retries=max_retries,
        state_dir=state_dir, span_id=span_id,
        idempotency_key=idem_key, idempotency_store=completed_keys,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--plan', required=True, type=Path, help='JSON declarative SAGA plan')
    ap.add_argument('--state-dir', type=Path, help='optional durable Teseo stateDir to persist SAGA record')
    a = ap.parse_args(argv)
    try:
        plan = json.loads(a.plan.read_text(encoding='utf-8-sig'))
        res = run_declarative_plan(plan, state_dir=a.state_dir)
    except (SagaError, OSError, ValueError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('status') == 'VERIFIED' else 2


if __name__ == '__main__':
    sys.exit(main())


def make_sqlite_snapshot_step(
    step_id: str,
    db_path: Path,
    snapshot_path: Path,
    meta_path: Path,
    action: Callable[[dict[str, Any]], Any],
) -> SagaStep:
    """Wrap an action on a local SQLite DB with automatic ACID snapshot + SAGA restore.

    If `action(ctx)` mutates the DB and then raises before returning, the snapshot is
    restored immediately so partial mutations never leak into retries or final state.
    """
    if not isinstance(step_id, str) or not step_id.strip() or step_id in RESERVED_STEP_IDS:
        raise SagaError('INVALID_SAGA_STEP')
    if not callable(action):
        raise SagaError(f'STEP_MISSING_CALLABLE:{step_id}')
    if not isinstance(db_path, (str, Path)) or not isinstance(snapshot_path, (str, Path)) or not isinstance(meta_path, (str, Path)):
        raise SagaError(f'INVALID_SNAPSHOT_PATHS:{step_id}')
    db_p = Path(db_path)
    snap_p = Path(snapshot_path)
    meta_p = Path(meta_path)

    def _exec(ctx: dict[str, Any]) -> Any:
        state_snapshot.capture_snapshot(str(db_p), snap_p, meta_p)
        try:
            return action(ctx)
        except BaseException:
            state_snapshot.restore_snapshot(meta_p, str(db_p))
            raise

    def _comp(_ctx: dict[str, Any]) -> Any:
        return state_snapshot.restore_snapshot(meta_p, str(db_p))

    return SagaStep(step_id=step_id, action=_exec, compensate=_comp)


def run_validated_saga(
    steps: list[SagaStep],
    validator: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    context: dict[str, Any] | None = None,
    max_retries: int = 0,
    on_retry: Callable[[int, dict[str, Any], dict[str, Any]], None] | None = None,
    state_dir: Path | None = None,
    span_id: str | None = None,
    idempotency_key: str | None = None,
    idempotency_store: set[str] | None = None,
) -> dict[str, Any]:
    """Execute a request -> SAGA steps -> validation -> rollback & iterative retry cycle.

    If execution succeeds, `validator(ctx)` is called and its result is sanity-checked.
    Any step exception OR non-passing validation status triggers strict reverse
    compensation of all completed steps before optionally calling `on_retry` and
    starting the next attempt.
    """
    if not isinstance(steps, list) or not steps:
        raise SagaError('EMPTY_SAGA_STEPS')
    if not callable(validator):
        raise SagaError('INVALID_VALIDATOR')
    if on_retry is not None and not callable(on_retry):
        raise SagaError('INVALID_ON_RETRY')
    replay = _check_retry_and_idempotency(max_retries, idempotency_key, idempotency_store)
    if replay is not None:
        return replay
    if context is not None and not isinstance(context, dict):
        raise SagaError('INVALID_CONTEXT')

    seen: set[str] = set()
    for st in steps:
        if not isinstance(st, SagaStep) or not isinstance(st.step_id, str) or not st.step_id.strip():
            raise SagaError('INVALID_SAGA_STEP')
        if st.step_id in RESERVED_STEP_IDS:
            raise SagaError(f'RESERVED_STEP_ID:{st.step_id}')
        if st.step_id in seen:
            raise SagaError(f'DUPLICATE_SAGA_STEP:{st.step_id}')
        if not callable(st.action) or not callable(st.compensate):
            raise SagaError(f'STEP_MISSING_CALLABLE:{st.step_id}')
        seen.add(st.step_id)

    ctx = {} if context is None else context
    history: list[dict[str, Any]] = []

    for attempt in range(1, max_retries + 2):
        completed: list[SagaStep] = []
        failed_step: str | None = None
        failure_error: str | None = None
        validation_result: dict[str, Any] | None = None

        for st in steps:
            try:
                st.action(ctx)
                completed.append(st)
                history.append({'attempt': attempt, 'stepId': st.step_id, 'phase': 'EXECUTE', 'status': 'OK'})
            except Exception as exc:
                failed_step = st.step_id
                failure_error = f'{type(exc).__name__}:{exc}'
                history.append({
                    'attempt': attempt, 'stepId': st.step_id, 'phase': 'EXECUTE',
                    'status': 'FAIL', 'error': failure_error,
                })
                break

        invalid_validator = False
        if failed_step is None:
            try:
                raw_val = validator(ctx)
                if not isinstance(raw_val, dict) or not isinstance(raw_val.get('status'), str) or raw_val['status'] not in KNOWN_STATUSES:
                    raise _InvalidValidatorOutput('INVALID_VALIDATOR_OUTPUT')
                validation_result = raw_val
                if raw_val['status'] in PASS_STATUSES:
                    if idempotency_key is not None and idempotency_store is not None:
                        idempotency_store.add(idempotency_key)
                    history.append({
                        'attempt': attempt, 'stepId': '__validate__', 'phase': 'VALIDATE',
                        'status': raw_val['status'],
                    })
                    res = {
                        'status': 'VERIFIED',
                        'attempts': attempt,
                        'compensated': False,
                        'validation': validation_result,
                        'history': history,
                    }
                    if idempotency_key is not None:
                        res['idempotencyKey'] = idempotency_key
                    _persist_saga_result(state_dir, span_id, res)
                    return res
                failed_step = '__validate__'
                failure_error = f"VALIDATION_{raw_val['status']}"
                history.append({
                    'attempt': attempt, 'stepId': '__validate__', 'phase': 'VALIDATE',
                    'status': raw_val['status'],
                })
            except _InvalidValidatorOutput as exc:
                invalid_validator = True
                failed_step = '__validate__'
                failure_error = str(exc)
                history.append({
                    'attempt': attempt, 'stepId': '__validate__', 'phase': 'VALIDATE',
                    'status': 'FAIL', 'error': failure_error,
                })
            except Exception as exc:
                failed_step = '__validate__'
                failure_error = f'{type(exc).__name__}:{exc}'
                history.append({
                    'attempt': attempt, 'stepId': '__validate__', 'phase': 'VALIDATE',
                    'status': 'FAIL', 'error': failure_error,
                })

        comp_errors: list[str] = []
        for st in reversed(completed):
            try:
                st.compensate(ctx)
                history.append({'attempt': attempt, 'stepId': st.step_id, 'phase': 'COMPENSATE', 'status': 'OK'})
            except Exception as exc:
                err = f'{st.step_id}:{type(exc).__name__}:{exc}'
                comp_errors.append(err)
                history.append({
                    'attempt': attempt, 'stepId': st.step_id, 'phase': 'COMPENSATE',
                    'status': 'FAIL', 'error': err,
                })

        if comp_errors:
            return {
                'status': 'BLOCKED',
                'reason': 'COMPENSATION_FAILED',
                'attempts': attempt,
                'failedStep': failed_step,
                'failureError': failure_error,
                'validation': validation_result,
                'compensationErrors': comp_errors,
                'history': history,
            }

        if invalid_validator:
            return {
                'status': 'BLOCKED',
                'reason': 'INVALID_VALIDATOR_OUTPUT',
                'attempts': attempt,
                'compensated': True,
                'failedStep': failed_step,
                'failureError': failure_error,
                'validation': validation_result,
                'history': history,
            }

        failure_info = {
            'attempt': attempt,
            'failedStep': failed_step,
            'failureError': failure_error,
            'validation': validation_result,
        }
        if attempt <= max_retries:
            if on_retry is not None:
                try:
                    on_retry(attempt, ctx, failure_info)
                except Exception as exc:
                    return {
                        'status': 'BLOCKED',
                        'reason': 'ON_RETRY_FAILED',
                        'attempts': attempt,
                        'compensated': True,
                        'failedStep': failed_step,
                        'failureError': f'{type(exc).__name__}:{exc}',
                        'validation': validation_result,
                        'history': history,
                    }
            continue

        reason = 'VALIDATION_FAILED_ROLLED_BACK' if failed_step == '__validate__' else 'SAGA_ROLLED_BACK'
        res = {
            'status': 'BLOCKED',
            'reason': reason,
            'attempts': attempt,
            'compensated': True,
            'failedStep': failed_step,
            'failureError': failure_error,
            'validation': validation_result,
            'history': history,
        }
        _persist_saga_result(state_dir, span_id, res)
        return res

    return {'status': 'BLOCKED', 'reason': 'SAGA_EXHAUSTED', 'history': history}


def run_declarative_plan(plan: dict[str, Any], *, state_dir: Path | None = None) -> dict[str, Any]:
    """Execute a declarative JSON SAGA plan (simulation/validation/idempotency CLI bridge)."""
    if not isinstance(plan, dict):
        raise SagaError('PLAN_NOT_OBJECT')
    ver_err = validate_optional_schema_version(plan, 'saga_plan')
    if ver_err:
        raise SagaError(ver_err)
    raw_steps = plan.get('steps')
    if not isinstance(raw_steps, list) or not raw_steps:
        raise SagaError('EMPTY_SAGA_STEPS')
    max_retries = plan.get('maxRetries', 0)
    idem_key = plan.get('idempotencyKey')
    span_id = plan.get('spanId')
    completed_keys = set(plan.get('completedIdempotencyKeys', [])) if isinstance(plan.get('completedIdempotencyKeys'), list) else None

    ctx: dict[str, Any] = {'events': []}
    steps: list[SagaStep] = []
    for item in raw_steps:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id'].strip():
            raise SagaError('INVALID_SAGA_STEP')
        sid = item['id']
        fail_times = item.get('failTimes', 0)
        if isinstance(fail_times, bool) or not isinstance(fail_times, int) or fail_times < 0:
            raise SagaError(f'INVALID_FAIL_TIMES:{sid}')
        counter = {'n': 0}

        def _make_action(step_id: str, limit: int, cnt: dict[str, int]):
            def _act(c: dict[str, Any]):
                cnt['n'] += 1
                c['events'].append(f'exec:{step_id}#{cnt["n"]}')
                if cnt['n'] <= limit:
                    raise RuntimeError(f'SIMULATED_FAIL:{step_id}')
            return _act

        def _make_comp(step_id: str):
            def _comp(c: dict[str, Any]):
                c['events'].append(f'comp:{step_id}')
            return _comp

        steps.append(SagaStep(sid, _make_action(sid, fail_times, counter), _make_comp(sid)))

    return run_saga(
        steps, context=ctx, max_retries=max_retries,
        state_dir=state_dir, span_id=span_id,
        idempotency_key=idem_key, idempotency_store=completed_keys,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--plan', required=True, type=Path, help='JSON declarative SAGA plan')
    ap.add_argument('--state-dir', type=Path, help='optional durable Teseo stateDir to persist SAGA record')
    a = ap.parse_args(argv)
    try:
        plan = json.loads(a.plan.read_text(encoding='utf-8-sig'))
        res = run_declarative_plan(plan, state_dir=a.state_dir)
    except (SagaError, OSError, ValueError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get('status') == 'VERIFIED' else 2


if __name__ == '__main__':
    sys.exit(main())
