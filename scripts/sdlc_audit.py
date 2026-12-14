#!/usr/bin/env python3
"""Teseo v2.5: automated SDLC & ISO/IEC 25010 operational alignment auditor.

Audits the presence and deterministic validity of Teseo lifecycle artifacts
across Phases 0A-5 (greenfield and brownfield) and summarizes coverage against
ISO/IEC 25010 quality characteristics.

Honest disclaimer: operational engineering alignment with ISO/IEC 25010
(referencing ISO/IEC/IEEE 12207). Does NOT constitute formal ISO certification.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
import contract_check  # noqa: E402
import environment_probe  # noqa: E402
import git_guard  # noqa: E402
import migration_audit  # noqa: E402
import process_trace  # noqa: E402
import security_slo_audit  # noqa: E402
import teseo_vocab  # noqa: E402
import workflow_check  # noqa: E402

ISO_PHASES = (
    ('0A_0B', 'Discovery y Arqueologia AS-IS', ['analyzability', 'compatibility']),
    ('0C_0D', 'Salud Pre-Refactor y Entorno E(P)', ['reliability', 'security']),
    ('0E_0G', 'Segmentacion y Custodia', ['modularity', 'modifiability']),
    ('1', 'Deconstruccion, Contratos y Flujos', ['functional_suitability', 'testability']),
    ('2_3', 'Auditoria y Plan', ['maintainability', 'analyzability']),
    ('4', 'Ejecucion Incremental y Compuertas', ['modifiability', 'testability', 'reliability']),
    ('5', 'Evaluacion Externa y AS-BUILT', ['analyzability', 'reliability', 'functional_suitability']),
)


def _check_non_empty_file(path: Path | None) -> bool:
    return path is not None and path.is_file() and not path.is_symlink() and path.stat().st_size > 0


def audit_sdlc(
    *,
    project_root: Path | None = None,
    state_dir: Path | None = None,
    evaluator_dir: Path | None = None,
    as_is: Path | None = None,
    as_built: Path | None = None,
    plan_doc: Path | None = None,
    contract_file: Path | None = None,
    workflow_registry: Path | None = None,
) -> dict:
    phases = []
    iso_rollup: dict[str, list[str]] = {}

    def record_phase(pid: str, title: str, iso_chars: list[str], status: str, evidence: list[str], problems: list[str]):
        phases.append({
            'phase': pid,
            'title': title,
            'iso25010': iso_chars,
            'status': status,
            'evidence': evidence,
            'problems': sorted(set(problems)),
        })
        for ch in iso_chars:
            iso_rollup.setdefault(ch, []).append(status)

    # Phase 0A-0B: AS-IS doc + project root
    p0ab_ev, p0ab_prob = [], []
    if _check_non_empty_file(as_is):
        p0ab_ev.append(f'as_is:{as_is.name}')
    else:
        p0ab_prob.append('MISSING_AS_IS_ARCHITECTURE')
    if project_root and project_root.is_dir():
        p0ab_ev.append(f'project:{project_root.name}')
    else:
        p0ab_prob.append('MISSING_PROJECT_ROOT')
    record_phase('0A_0B', ISO_PHASES[0][1], ISO_PHASES[0][2], 'VERIFIED' if not p0ab_prob else 'BLOCKED', p0ab_ev, p0ab_prob)

    # Phase 0C-0D: Passive environment & DB safety probe
    p0cd_ev, p0cd_prob = [], []
    if project_root and project_root.is_dir():
        env_rep = environment_probe.probe(project_root)
        safety = env_rep.get('env_and_database', {})
        s_status = safety.get('safety_status', 'UNKNOWN')
        p0cd_ev.append(f'env_safety:{s_status}')
        if s_status == 'BLOCKED_PRODUCTION_OR_REMOTE_TARGET':
            p0cd_prob.append('UNSAFE_PRODUCTION_OR_REMOTE_ENV')
        elif safety.get('missing_required_env_keys'):
            p0cd_prob.append('INCOMPLETE_CONFIG_ASK_OWNER')
        sec_rep = security_slo_audit.audit_project(project_root)
        p0cd_ev.append(f'security:{sec_rep["status"]}')
        if sec_rep['status'] == 'BLOCKED':
            p0cd_prob.extend(sec_rep['problems'])
        mig_rep = migration_audit.audit_migrations(project_root)
        p0cd_ev.append(f'migrations:{mig_rep["status"]}')
        if mig_rep['status'] == 'BLOCKED':
            p0cd_prob.extend(mig_rep['problems'])
        p0cd_status = 'BLOCKED' if p0cd_prob else 'VERIFIED'
    else:
        p0cd_status = 'UNVERIFIED'
        p0cd_prob.append('PROJECT_ROOT_UNAVAILABLE_FOR_ENV_PROBE')
    record_phase('0C_0D', ISO_PHASES[1][1], ISO_PHASES[1][2], p0cd_status, p0cd_ev, p0cd_prob)

    # Phase 0E-0G: Contract custody (RUN-CONTRACT.json must be valid JSON with supported protocol)
    p0eg_ev, p0eg_prob = [], []
    run_contract = (state_dir / 'RUN-CONTRACT.json') if state_dir else None
    if _check_non_empty_file(run_contract):
        try:
            rc_obj = json.loads(run_contract.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            rc_obj = None
            p0eg_prob.append('INVALID_RUN_CONTRACT_JSON')
        if isinstance(rc_obj, dict):
            proto = rc_obj.get('protocol')
            if proto not in ('teseo-v2.5', 'teseo-v2.4'):
                p0eg_prob.append(f'BAD_RUN_CONTRACT_PROTOCOL:{proto}')
            else:
                p0eg_ev.append(f'RUN-CONTRACT.json:{proto}')
        elif rc_obj is not None:
            p0eg_prob.append('RUN_CONTRACT_NOT_OBJECT')
        p0eg_status = 'BLOCKED' if p0eg_prob else 'VERIFIED'
    else:
        p0eg_prob.append('MISSING_RUN_CONTRACT')
        p0eg_status = 'BLOCKED'
    record_phase('0E_0G', ISO_PHASES[2][1], ISO_PHASES[2][2], p0eg_status, p0eg_ev, p0eg_prob)

    # Phase 1: Contracts & multi-workflow business-logic registry
    p1_ev, p1_prob = [], []
    checked_p1 = 0
    if _check_non_empty_file(contract_file):
        checked_p1 += 1
        try:
            c_obj = json.loads(contract_file.read_text(encoding='utf-8-sig'))
            c_res = contract_check.validate_contract_alignment(c_obj)
            p1_ev.append(f'service_contract:{c_res["status"]}')
            if c_res['status'] == 'BLOCKED':
                p1_prob.extend(c_res['problems'])
        except (OSError, ValueError, contract_check.ContractError) as exc:
            p1_prob.append(f'INVALID_CONTRACT_JSON:{exc}')
    if _check_non_empty_file(workflow_registry):
        checked_p1 += 1
        try:
            w_obj = json.loads(workflow_registry.read_text(encoding='utf-8-sig'))
            w_res = workflow_check.validate_registry(w_obj)
            p1_ev.append(f'workflow_registry:{w_res["status"]}')
            if w_res['status'] == 'BLOCKED':
                p1_prob.extend(w_res['problems'])
        except (OSError, ValueError, workflow_check.WorkflowError) as exc:
            p1_prob.append(f'INVALID_WORKFLOW_REGISTRY_JSON:{exc}')
    if checked_p1 == 0:
        p1_status = 'UNVERIFIED'
        p1_prob.append('NO_CONTRACTS_OR_WORKFLOWS_PROVIDED')
    else:
        p1_status = 'BLOCKED' if p1_prob else 'VERIFIED'
    record_phase('1', ISO_PHASES[3][1], ISO_PHASES[3][2], p1_status, p1_ev, p1_prob)

    # Phase 2-3: Plan / audit artifact
    p23_ev, p23_prob = [], []
    if _check_non_empty_file(plan_doc):
        p23_ev.append(f'plan:{plan_doc.name}')
        p23_status = 'VERIFIED'
    else:
        p23_prob.append('MISSING_AUDIT_OR_PLAN_DOC')
        p23_status = 'PARTIAL'
    record_phase('2_3', ISO_PHASES[4][1], ISO_PHASES[4][2], p23_status, p23_ev, p23_prob)

    # Phase 4 & Phase 5: Trace, inventory, RUN-STATE, external evaluator & AS-BUILT
    p4_ev, p4_prob = [], []
    p5_ev, p5_prob = [], []
    trace_p = (state_dir / 'TRACE-LEDGER.jsonl') if state_dir else None
    inv_p = (state_dir / 'INVENTARIO-PIEZAS.jsonl') if state_dir else None
    snap_p = (state_dir / 'RUN-STATE.json') if state_dir else None
    if _check_non_empty_file(trace_p) and inv_p is not None and inv_p.is_file() and not inv_p.is_symlink() and _check_non_empty_file(snap_p):
        rows, torn = process_trace.read_events(trace_p)
        t_res = process_trace.validate_trace(
            rows,
            evaluator_dir=evaluator_dir,
            root=project_root,
            trace_path=trace_p,
        )
        inv_rows, inv_torn = process_trace.read_events(inv_p)
        ledger_p = (state_dir / 'ledger.jsonl') if (state_dir / 'ledger.jsonl').is_file() else None
        inv_res = process_trace.validate_inventory(inv_rows, ledger=ledger_p, root=project_root, trace_rows=rows)
        try:
            snap_obj = process_trace.load_run_state(snap_p)
            snap_res = process_trace.validate_run_state(snap_obj, inv_rows, rows)
        except (OSError, ValueError, process_trace.ContractError) as exc:
            snap_res = {'status': 'BLOCKED', 'problems': [f'RUN_STATE_INVALID:{exc}']}

        p4_ev.append(f'trace:{t_res["status"]}')
        p4_ev.append(f'inventory:{inv_res["status"]}')
        p4_ev.append(f'run_state:{snap_res["status"]}')
        if torn or inv_torn:
            p4_prob.append('STATE_TORN_TAIL')
        if t_res['status'] == 'BLOCKED':
            p4_prob.extend(t_res.get('problems', ['TRACE_BLOCKED']))
        if inv_res['status'] == 'BLOCKED':
            p4_prob.extend(inv_res.get('problems', ['INVENTORY_BLOCKED']))
        if snap_res['status'] == 'BLOCKED':
            p4_prob.extend(snap_res.get('problems', ['RUN_STATE_BLOCKED']))
        p4_status = (
            'BLOCKED' if p4_prob
            else 'PARTIAL' if 'PARTIAL' in (t_res['status'], inv_res['status'], snap_res['status'])
            else 'VERIFIED'
        )

        # Phase 5 checks external evaluator corroboration (must have non-BLOCKED verdict) + AS-BUILT
        verdicts = [
            str(r.get('refs', {}).get('verdict', '')).upper()
            for r in rows if r.get('event') == 'EVAL_VERDICT' and isinstance(r.get('refs'), dict)
        ]
        if evaluator_dir and evaluator_dir.is_dir():
            p5_ev.append(f'evaluator_dir:{evaluator_dir.name}')
            if not verdicts:
                p5_prob.append('MISSING_CORROBORATED_EVAL_VERDICT')
            elif 'BLOCKED' in verdicts or verdicts[-1] == 'BLOCKED':
                p5_prob.append('EVAL_VERDICT_IS_BLOCKED')
            elif t_res.get('evaluator_provenance') == 'SELF_DECLARED_IN_TRACE':
                p5_prob.append('UNCORROBORATED_EVAL_VERDICT')
        else:
            p5_prob.append('MISSING_EXTERNAL_EVALUATOR_DIR')
        if _check_non_empty_file(as_built):
            p5_ev.append(f'as_built:{as_built.name}')
        else:
            p5_prob.append('MISSING_AS_BUILT_ARCHITECTURE')
        if t_res['status'] == 'BLOCKED':
            p5_prob.append('TRACE_NOT_VALID')
        p5_status = 'BLOCKED' if p5_prob else 'PARTIAL' if p4_status == 'PARTIAL' else 'VERIFIED'
    else:
        p4_prob.append('MISSING_STATE_LEDGER_OR_INVENTORY')
        p4_status = 'BLOCKED'
        p5_prob.append('MISSING_STATE_FOR_CLOSURE')
        p5_status = 'BLOCKED'
    record_phase('4', ISO_PHASES[5][1], ISO_PHASES[5][2], p4_status, p4_ev, p4_prob)
    record_phase('5', ISO_PHASES[6][1], ISO_PHASES[6][2], p5_status, p5_ev, p5_prob)

    iso_summary = {}
    for ch, statuses in sorted(iso_rollup.items()):
        if 'BLOCKED' in statuses:
            iso_summary[ch] = 'BLOCKED'
        elif 'UNVERIFIED' in statuses:
            iso_summary[ch] = 'UNVERIFIED'
        elif 'PARTIAL' in statuses:
            iso_summary[ch] = 'PARTIAL'
        else:
            iso_summary[ch] = 'VERIFIED'

    all_statuses = [p['status'] for p in phases]
    if 'BLOCKED' in all_statuses:
        overall = 'BLOCKED'
    elif 'UNVERIFIED' in all_statuses:
        overall = 'UNVERIFIED'
    elif 'PARTIAL' in all_statuses:
        overall = 'PARTIAL'
    else:
        overall = 'VERIFIED'

    custody_level, custody_detail = teseo_vocab.resolve_custody_level(project_root, git_guard)
    return {
        'status': overall,
        'technicalParity': overall,
        'custodyLevel': custody_level,
        'custodyDetail': custody_detail,
        'scope': 'TESEO_SDLC_ISO25010_OPERATIONAL_ALIGNMENT',
        'certificationClaim': False,
        'disclaimer': 'Alineacion operativa verificable con ISO/IEC 25010 (ref. ISO/IEC/IEEE 12207); no es certificacion ISO acreditada.',
        'phases': phases,
        'iso25010Summary': iso_summary,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--project', '--repo', dest='project', type=Path)
    ap.add_argument('--state-dir', type=Path)
    ap.add_argument('--evaluator-dir', type=Path)
    ap.add_argument('--as-is', type=Path)
    ap.add_argument('--as-built', type=Path)
    ap.add_argument('--plan', type=Path)
    ap.add_argument('--contract', type=Path)
    ap.add_argument('--workflow-registry', type=Path)
    a = ap.parse_args(argv)
    try:
        report = audit_sdlc(
            project_root=a.project,
            state_dir=a.state_dir,
            evaluator_dir=a.evaluator_dir,
            as_is=a.as_is,
            as_built=a.as_built,
            plan_doc=a.plan,
            contract_file=a.contract,
            workflow_registry=a.workflow_registry,
        )
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report['status'] == 'VERIFIED':
        return 0
    if report['status'] == 'BLOCKED':
        return 2
    return 1


if __name__ == '__main__':
    sys.exit(main())
