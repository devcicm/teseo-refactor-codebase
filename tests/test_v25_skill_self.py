"""Etapa 3 of the authorised plan (VISION-TESEO-Y-PLAN-ETAPAS-3-5.md) asked for a check
"against the skill itself": simulate renaming ``row_digest`` and see it flagged. The
check runs on a disposable copy of the sources and never touches this repository."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
GIT = '/usr/bin/git'
POSIX_PLANNER = os.name == 'posix' and Path(GIT).is_file()
SKIPPED_TOP = {'.git', 'dist', '__pycache__'}


def git(root, *args):
    return subprocess.run([GIT, '-C', str(root), '-c', 'user.name=fixture',
                           '-c', 'user.email=fixture@example.invalid', *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def copy_sources(target):
    for item in sorted(ROOT.rglob('*')):
        if not item.is_file():
            continue
        relative = item.relative_to(ROOT)
        if relative.parts[0] in SKIPPED_TOP or '__pycache__' in relative.parts:
            continue
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(item, destination)


@unittest.skipUnless(POSIX_PLANNER, 'the planner needs /usr/bin/git')
class SkillSelfReferenceBreakTest(unittest.TestCase):
    def test_renaming_row_digest_of_the_skill_itself_is_a_reference_break(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            copy_sources(repo)
            git(repo, 'init', '-q', '-b', 'main')
            git(repo, 'add', '-A')
            git(repo, 'commit', '-qm', 'baseline')
            git(repo, 'checkout', '-q', '-b', 'rename-row-digest')
            runner_file = repo / 'scripts' / 'teseo_runner.py'
            source = runner_file.read_text(encoding='utf-8')
            self.assertEqual(source.count('def row_digest('), 1)
            runner_file.write_text(source.replace('def row_digest(', 'def row_digest_renamed(', 1), encoding='utf-8')
            git(repo, 'commit', '-qam', 'rename row_digest without updating the importers')
            git(repo, 'checkout', '-q', 'main')

            process = subprocess.run(
                [sys.executable, str(SCRIPTS / 'integration_order.py'), '--repo', str(repo),
                 '--baseline', 'main', '--branches', 'rename-row-digest'],
                capture_output=True, text=True)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            plan = json.loads(process.stdout)
            impact = plan['impact']['rename-row-digest']

            # The module still imports; what broke is a name two other modules still import.
            self.assertEqual(impact['criticality'], 'BREAKS_REFERENCE')
            self.assertFalse(impact['unusable'])
            self.assertEqual({(item['module'], item['symbol']): sorted(item['consumers'])
                              for item in impact['broken_references']},
                             {('scripts/teseo_runner.py', 'row_digest'):
                              ['scripts/process_trace.py', 'scripts/teseo_state.py']})
            self.assertTrue(any('compile will tell' in reason
                                for reason in plan['reasons']['rename-row-digest']))


if __name__ == '__main__':
    unittest.main()
