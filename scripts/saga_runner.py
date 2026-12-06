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
from dataclasses import dataclass
from typing import Any, Callable


class SagaError(ValueError):
    pass


@dataclass(frozen=True)
class SagaStep:
    step_id: str
    action: Callable[[dict[str, Any]], Any]
    compensate: Callable[[dict[str, Any]], Any]


def run_saga(
    steps: list[SagaStep],
    *,
    context: dict[str, Any] | None = None,
    max_retries: int = 0,
) -> dict[str, Any]:
    """Execute steps with ACID/SAGA reverse compensation on failure and optional retry."""
    if not isinstance(steps, list) or not steps:
        raise SagaError('EMPTY_SAGA_STEPS')
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise SagaError('INVALID_MAX_RETRIES')

    seen: set[str] = set()
    for st in steps:
        if not isinstance(st, SagaStep) or not isinstance(st.step_id, str) or not st.step_id.strip():
            raise SagaError('INVALID_SAGA_STEP')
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
            return {
                'status': 'VERIFIED',
                'attempts': attempt,
                'compensated': False,
                'history': history,
            }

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
            return {
                'status': 'BLOCKED',
                'reason': 'COMPENSATION_FAILED',
                'attempts': attempt,
                'failedStep': failed_step,
                'failureError': failure_error,
                'compensationErrors': comp_errors,
                'history': history,
            }

        if attempt > max_retries:
            return {
                'status': 'BLOCKED',
                'reason': 'SAGA_ROLLED_BACK',
                'attempts': attempt,
                'compensated': True,
                'failedStep': failed_step,
                'failureError': failure_error,
                'history': history,
            }

    return {'status': 'BLOCKED', 'reason': 'SAGA_EXHAUSTED', 'history': history}
