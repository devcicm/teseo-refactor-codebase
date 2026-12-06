#!/usr/bin/env python3
"""Teseo v2.5 scoped comparison of explicit observed invariants.

No dynamic Python evaluation, no shell execution. A passing result only
verifies the named observations, never universal program equivalence.

Implemented comparators: exact, normalized, ordered, unordered, schema,
numeric_tolerance and resource_non_regression.
"""
from __future__ import annotations
import argparse
import json
import math
from pathlib import Path
import re

COMPARATORS = (
    'exact', 'normalized', 'ordered', 'unordered', 'schema',
    'numeric_tolerance', 'resource_non_regression',
)


class ContractError(ValueError):
    pass


def canonical(value) -> str:
    """Type-strict JSON form: 1, 1.0 and true are different observations."""
    try:
        return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except ValueError as exc:
        raise ContractError('NON_JSON_OBSERVATION') from exc


def _schema_of(value):
    """Strict structural JSON schema: distinguishes bool, int, float, str, list, dict, null."""
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'boolean'
    if isinstance(value, int):
        return 'integer'
    if isinstance(value, float):
        return 'number'
    if isinstance(value, str):
        return 'string'
    if isinstance(value, list):
        # Structural schema of a collection: unique element schemas (length-independent).
        seen = {}
        for v in value:
            s = _schema_of(v)
            seen[canonical(s)] = s
        return ['array', [seen[k] for k in sorted(seen)]]
    if isinstance(value, dict):
        return {k: _schema_of(v) for k, v in sorted(value.items())}
    raise ContractError('NON_JSON_OBSERVATION')


def _apply_normalizer(value, compiled_rules):
    if isinstance(value, str):
        out = value
        for rx, repl in compiled_rules:
            try:
                out = rx.sub(repl, out)
            except re.error as exc:
                raise ContractError('INVALID_NORMALIZER_REPLACEMENT') from exc
        return out
    if isinstance(value, list):
        return [_apply_normalizer(v, compiled_rules) for v in value]
    if isinstance(value, dict):
        return {k: _apply_normalizer(v, compiled_rules) for k, v in value.items()}
    return value


def _compile_normalizer_rules(spec):
    rules = spec.get('rules')
    if not isinstance(rules, list) or not rules:
        raise ContractError('NORMALIZED_REQUIRES_RULES')
    compiled = []
    for r in rules:
        if not isinstance(r, dict):
            raise ContractError('BAD_NORMALIZER_RULE')
        pat = r.get('pattern')
        repl = r.get('replacement')
        just = r.get('justification')
        counter = r.get('counterexample')
        if (not isinstance(pat, str) or not pat or not isinstance(repl, str)
                or not isinstance(just, str) or not just.strip()
                or not isinstance(counter, str) or not counter):
            raise ContractError('INCOMPLETE_NORMALIZER_RULE')
        try:
            rx = re.compile(pat)
        except re.error as exc:
            raise ContractError('INVALID_NORMALIZER_REGEX') from exc
        if rx.search(counter) is not None:
            raise ContractError('NORMALIZER_COUNTEREXAMPLE_MATCHED')
        compiled.append((rx, repl))
    return compiled


def compare(spec, before, after):
    kind = spec.get('comparator')
    if kind == 'exact':
        return canonical(before) == canonical(after)
    if kind == 'normalized':
        rules = _compile_normalizer_rules(spec)
        return canonical(_apply_normalizer(before, rules)) == canonical(_apply_normalizer(after, rules))
    if kind == 'ordered':
        if not isinstance(before, list) or not isinstance(after, list):
            raise ContractError('ORDERED_REQUIRES_ARRAYS')
        return canonical(before) == canonical(after)
    if kind == 'unordered':
        if not isinstance(before, list) or not isinstance(after, list):
            raise ContractError('UNORDERED_REQUIRES_ARRAYS')
        return sorted(canonical(v) for v in before) == sorted(canonical(v) for v in after)
    if kind == 'schema':
        return canonical(_schema_of(before)) == canonical(_schema_of(after))
    if kind == 'numeric_tolerance':
        epsilon = spec.get('epsilon')
        if not isinstance(epsilon, (int, float)) or isinstance(epsilon, bool) or not math.isfinite(epsilon) or epsilon < 0:
            raise ContractError('INVALID_EPSILON')
        if isinstance(before, bool) or isinstance(after, bool) or not isinstance(before, (int, float)) or not isinstance(after, (int, float)):
            raise ContractError('INVALID_NUMERIC_OBSERVATION')
        try:
            return math.isfinite(before) and math.isfinite(after) and abs(before - after) <= epsilon
        except OverflowError as exc:
            raise ContractError('NUMERIC_OVERFLOW') from exc
    if kind == 'resource_non_regression':
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in (before, after)):
            raise ContractError('INVALID_RESOURCE_OBSERVATION')
        limit = spec.get('maxIncrease', 0)
        if not isinstance(limit, (int, float)) or isinstance(limit, bool) or not math.isfinite(limit) or limit < 0:
            raise ContractError('INVALID_RESOURCE_TOLERANCE')
        return after <= before + limit
    raise ContractError('UNSUPPORTED_COMPARATOR')


def verify(contract, baseline, current, *, strict_critical=False):
    if not isinstance(contract, dict) or contract.get('version') != 'teseo-invariants-v2.5':
        raise ContractError('INVALID_SPEC')
    invariants = contract.get('invariants')
    # Shapes are validated up front: a malformed spec is an error, never a PARTIAL result.
    if not isinstance(invariants, list) or not isinstance(baseline, dict) or not isinstance(current, dict):
        raise ContractError('INVALID_SPEC')
    rows = []
    ids = set()
    for s in invariants:
        if not isinstance(s, dict):
            raise ContractError('INVALID_OR_DUPLICATE_ID')
        key = s.get('id')
        if not isinstance(key, str) or not key or key in ids:
            raise ContractError('INVALID_OR_DUPLICATE_ID')
        ids.add(key)
        if key not in baseline or key not in current:
            rows.append({'id': key, 'result': 'UNVERIFIED', 'reason': 'MISSING_OBSERVATION',
                         'critical': s.get('critical', True)})
            continue
        try:
            passcheck = compare(s, baseline[key], current[key])
        except (KeyError, ContractError) as err:
            rows.append({'id': key, 'result': 'UNVERIFIED', 'reason': str(err),
                         'critical': s.get('critical', True)})
            continue
        rows.append({'id': key, 'result': 'PASS' if passcheck else 'FAIL',
                     'critical': s.get('critical', True)})
    if not rows:
        return {'status': 'UNVERIFIED', 'evidence': rows, 'reason': 'NO_INVARIANTS'}
    if any(r['result'] == 'FAIL' and r['critical'] for r in rows):
        status = 'BLOCKED'
    elif strict_critical and any(r['result'] != 'PASS' and r['critical'] for r in rows):
        status = 'BLOCKED'
    elif any(r['result'] != 'PASS' for r in rows):
        status = 'PARTIAL'
    else:
        status = 'VERIFIED'
    return {'status': status, 'scope': 'ONLY_DECLARED_OBSERVATIONS', 'evidence': rows,
            'verified': sum(r['result'] == 'PASS' for r in rows), 'total': len(rows)}


def _reject_constant(text):
    raise ContractError('NON_STANDARD_JSON_CONSTANT: ' + text)


def _reject_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ContractError('DUPLICATE_KEY: ' + key)
        seen[key] = value
    return seen


def load_observation(path):
    """RFC 8259 strict: UTF-8, no NaN/Infinity, no duplicate keys."""
    return json.loads(Path(path).read_text(encoding='utf-8-sig'),
                      parse_constant=_reject_constant, object_pairs_hook=_reject_duplicates)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--contract', required=True)
    ap.add_argument('--baseline', required=True)
    ap.add_argument('--current', required=True)
    ap.add_argument('--strict-critical', action='store_true',
                    help='treat any UNVERIFIED critical invariant as BLOCKED instead of PARTIAL')
    a = ap.parse_args()
    try:
        r = verify(*[load_observation(f) for f in (a.contract, a.baseline, a.current)],
                   strict_critical=a.strict_critical)
    except (ValueError, OSError, RecursionError) as e:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(e)}))
        return 2
    print(json.dumps(r, indent=2))
    return 0 if r['status'] == 'VERIFIED' else 1


if __name__ == '__main__':
    raise SystemExit(main())
