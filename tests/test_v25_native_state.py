"""The state tooling must keep recording a run on a host where the runner is BLOCKED.

The Windows/WSL partition flow (references/adopcion-y-estado.md, section 6) rests on
three facts that this module pins: ``teseo_state.py`` initialises and records while
declaring the confinement it really has, ``process_trace.py`` validates what was
recorded, and a trace can come out structurally VERIFIED without any runner having
written a byte. That last fact is the reason the authorised mode has a verdict
ceiling. A fourth test keeps the rule and its only written exception together.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
STATE = SCRIPTS / 'teseo_state.py'
TRACE = SCRIPTS / 'process_trace.py'
CATALOG = ROOT / 'references' / 'cataloga-problemas.json'
ADOPTION = ROOT / 'references' / 'adopcion-y-estado.md'
SKILL = ROOT / 'SKILL.md'
# On POSIX the suite pins /usr/bin/git like the guard does; on Windows git is on PATH.
GIT = '/usr/bin/git' if Path('/usr/bin/git').is_file() else 'git'


def git(root, *args):
    return subprocess.run([GIT, '-C', str(root), '-c', 'user.name=fixture',
                           '-c', 'user.email=fixture@example.invalid', *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def tool(*argv):
    process = subprocess.run([sys.executable, *argv], capture_output=True, text=True)
    return process.returncode, process.stdout + process.stderr


class NativeStateWithoutRunnerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.worktree = base / 'wt'
        self.state = base / 'state'
        self.worktree.mkdir()
        self.state.mkdir(mode=0o700)
        git(self.worktree, 'init', '-q', '-b', 'main')
        (self.worktree / 'src').mkdir()
        (self.worktree / 'src' / 'one.txt').write_text('before\n', encoding='utf-8')
        git(self.worktree, 'add', '-A')
        git(self.worktree, 'commit', '-qm', 'baseline')

    def state_tool(self, *argv):
        code, output = tool(str(STATE), *argv, '--state-dir', str(self.state))
        self.assertEqual(code, 0, output[-600:])
        return json.loads(output)

    def event(self, name, span, role, parent=None, refs=None, evidence=(), kind=None):
        argv = ['event', '--event', name, '--span-id', span, '--role', role]
        if parent is not None:
            argv += ['--parent', parent]
        if kind is not None:
            argv += ['--span', kind]
        if refs is not None:
            argv += ['--refs-json', json.dumps(refs)]
        for item in evidence:
            argv += ['--evidence', item]
        report = self.state_tool(*argv)
        self.assertEqual(report['status'], 'RECORDED')
        return report

    def test_a_run_is_recorded_and_validated_without_any_runner(self):
        head = git(self.worktree, 'rev-parse', 'HEAD')
        report = self.state_tool('init-run', '--run-id', 'RUN-N', '--worktree', str(self.worktree),
                                 '--baseline', head, '--phase', '4')
        self.assertEqual(report['status'], 'INITIALIZED')
        # The tool says which confinement it really has: locks and dir_fd on POSIX, path checks elsewhere.
        self.assertIn(report['confinement'], ('POSIX_LOCK_DIRFD', 'PATH_CHECKS'))

        self.event('SPAN_START', 'FASE-4', 'coordinator', parent='RUN-N', kind='PHASE')
        piece = self.state_tool('upsert-piece', '--piece-id', 'STEP-1', '--kind', 'STEP', '--state', 'PLANNED',
                                '--phase', '4', '--location-kind', 'path', '--location-ref', 'src/one.txt',
                                '--root', str(self.worktree))
        self.assertEqual(piece['status'], 'ADDED')
        # The runner being unavailable is an incident of the catalog: a required resource is missing here.
        self.event('INCIDENT', 'FASE-4', 'executor', parent='RUN-N', refs={
            'type': 'RECURSO', 'problem': 'runner BLOCKED on this host',
            'cause': f'host platform is {os.name}', 'solution': 'the run is recorded without a runner',
            'status': 'CLOSED', 'pieceId': 'STEP-1'})

        # An edit made outside any runner. The trace can make it visible; it cannot vouch for it.
        (self.worktree / 'src' / 'one.txt').write_text('after\n', encoding='utf-8')
        git(self.worktree, 'commit', '-qam', 'step 1')
        self.event('OPER', 'STEP-1', 'executor', parent='FASE-4', refs={
            'op': 'edited', 'pieceId': 'STEP-1', 'path': 'src/one.txt',
            'location': {'kind': 'path', 'ref': 'src/one.txt'}})
        self.event('GATE_RESULT', 'GATE-1', 'coordinator', parent='FASE-4',
                   refs={'gate': 'oracle', 'result': 'PASS'}, evidence=('oracle.log',))
        self.event('SPAN_END', 'FASE-4', 'coordinator')

        new_head = git(self.worktree, 'rev-parse', 'HEAD')
        # The snapshot accepts the verified commit; unlike advance-contract it does not need a gate row.
        snapshot = self.state_tool('update-state', '--phase', '4', '--status', 'EXECUTING', '--last-verified', new_head)
        self.assertEqual(snapshot['status'], 'STATE_UPDATED')

        code, output = tool(str(TRACE), '--trace', str(self.state / 'TRACE-LEDGER.jsonl'),
                            '--inventory', str(self.state / 'INVENTARIO-PIEZAS.jsonl'),
                            '--run-state', str(self.state / 'RUN-STATE.json'), '--root', str(self.worktree))
        self.assertEqual(code, 0, output[-600:])
        validation = json.loads(output)
        self.assertEqual(validation['status'], 'VERIFIED')
        self.assertEqual(validation['trace']['incidents']['by_type'], {'RECURSO': 1})
        # Structural consistency is all this says: no evaluator has ruled and no runner ever wrote.
        self.assertEqual(validation['trace']['verdicts'], [])
        self.assertEqual(validation['trace']['evaluator_provenance'], 'NONE')
        self.assertFalse((self.state / 'ledger.jsonl').exists())

    def test_catalog_admits_the_partition_incident_types(self):
        types = {item['id']: item for item in json.loads(CATALOG.read_text(encoding='utf-8'))['types']}
        for code in ('COMANDO', 'ENTORNO', 'RECURSO'):
            self.assertTrue(types[code]['nombre'], code)
            self.assertTrue(types[code]['prevencion'], code)
            self.assertTrue(types[code]['ejemplo'], code)
        # A new type needs a checkable prevention, not an intention.
        self.assertIn('argv', types['COMANDO']['prevencion'])
        self.assertIn('/usr/bin/git', types['ENTORNO']['prevencion'])

    def test_the_rule_and_its_only_exception_travel_together(self):
        skill = SKILL.read_text(encoding='utf-8')
        adoption = ADOPTION.read_text(encoding='utf-8')
        # Short messages on purpose: a failed assertIn would dump the whole skill into the report.
        self.assertTrue('no habilitar escrituras directas como atajo' in skill, 'the rule left SKILL.md')
        self.assertTrue('CUSTODIA_GIT_AUTORIZADA' in skill, 'the exception is not declared in SKILL.md')
        self.assertTrue('CUSTODIA_GIT_AUTORIZADA' in adoption, 'the exception is not defined in adopcion-y-estado.md')
        # The exception is only an exception because its verdict ceiling is written next to it.
        self.assertTrue('Techo de veredicto: `PARTIAL`' in adoption, 'the verdict ceiling is not written')


if __name__ == '__main__':
    unittest.main()
