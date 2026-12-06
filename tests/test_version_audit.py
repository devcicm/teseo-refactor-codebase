import json
import sys
import tempfile
import unittest
from pathlib import Path
from sys import path
path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import version_audit

def can_symlink():
    """Creating links needs a privilege on Windows; decide once per host."""
    try:
        with tempfile.TemporaryDirectory() as td:
            __import__('os').symlink('target',str(Path(td)/'link'))
        return True
    except (OSError,NotImplementedError,AttributeError):
        return False


class VersionContractTest(unittest.TestCase):
    def test_self_consistency(self):
        self.assertEqual([],version_audit.audit_self())
    def test_metadata_is_prerelease_not_stable(self):
        # 2.5.1-rc.1: candidato sobre la release 2.5.0 (quinto mandato, solo
        # procedimiento documentado). Se promueve con aceptacion explicita; el
        # protocolo conserva su identidad propia.
        v=json.loads((version_audit.ROOT/'VERSION.json').read_text(encoding='utf-8'))
        self.assertTrue(version_audit.SEMVER.fullmatch(v['release_version']))
        self.assertEqual(v['release_channel'],'release_candidate')
        self.assertIn('-rc.',v['release_version'])
        self.assertEqual(v['distribution_status'],'CANDIDATE_NOT_RELEASED')
        self.assertNotEqual(v['release_version'],v['protocol_version'])
    def test_canonical_catalog_immutable(self):
        v=json.loads((version_audit.ROOT/'VERSION.json').read_text(encoding='utf-8'))
        self.assertEqual(v['criteria']['count'],77)
        self.assertEqual(len(set(version_audit.ID.findall((version_audit.ROOT/v['criteria']['file']).read_text(encoding='utf-8'))) - {'N-01'}),77)
    def test_detects_changed_declared_version(self):
        with tempfile.TemporaryDirectory() as td:
            import shutil
            d=Path(td)
            is_src = version_audit._is_source_repo(version_audit.ROOT)
            base_files = ['SKILL.md','VERSION.json','CAPABILITIES.json'] + (['README.md','crear_skill_refactor_v2.5.py'] if is_src else [])
            for name in base_files:
                shutil.copy2(version_audit.ROOT/name,d/name)
            for directory in ['references','scripts','tests']:
                shutil.copytree(version_audit.ROOT/directory,d/directory)
            # encoding explicito: sin el, un Windows estandar escribe cp1252 y el
            # auditor (que lee UTF-8) ve un documento ilegible en vez de otra version.
            target_doc = 'README.md' if is_src else 'SKILL.md'
            (d/target_doc).write_text('# Teseo — refactor v0.0.0\n',encoding='utf-8')
            self.assertIn(f'VERSION_MISMATCH_{target_doc}',version_audit.audit_self(d))
    def test_self_check_verifies_guard_protocols_by_behaviour(self):
        # Text matching in the source cannot tell what the guard accepts.
        with tempfile.TemporaryDirectory() as td:
            import shutil
            d=Path(td)
            is_src = version_audit._is_source_repo(version_audit.ROOT)
            base_files = ['SKILL.md','VERSION.json','CAPABILITIES.json'] + (['README.md','crear_skill_refactor_v2.5.py'] if is_src else [])
            for name in base_files:
                shutil.copy2(version_audit.ROOT/name,d/name)
            for directory in ['references','scripts','tests']:
                shutil.copytree(version_audit.ROOT/directory,d/directory)
            guard=(d/'scripts'/'git_guard.py').read_text(encoding='utf-8')
            (d/'scripts'/'git_guard.py').write_text(guard.replace("('teseo-v2.4', 'teseo-v2.5')","('teseo-v2.4')"),encoding='utf-8')
            self.assertIn('GUARD_REJECTS_teseo-v2.5',version_audit.audit_self(d))
    def test_static_project_inventory(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            (root/'package.json').write_text('{"version":"1.2.3","engines":{"node":">=20"}}')
            x=version_audit.inventory_project(root)
            self.assertEqual(x['items'][0]['declared_version'],'1.2.3')
            self.assertEqual(x['items'][0]['effective_runtime'],'UNVERIFIED')
            self.assertTrue(x['limitations'])  # what is not looked at is said, not implied
    def test_inventory_reports_nested_workspace_manifests(self):
        # A monorepo declares its versions inside its workspaces, not only at the root.
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            (root/'package.json').write_text('{"version":"1.0.0"}')
            (root/'packages'/'a').mkdir(parents=True);(root/'packages'/'a'/'package.json').write_text('{"version":"2.0.0"}')
            (root/'services'/'api').mkdir(parents=True);(root/'services'/'api'/'Api.csproj').write_text('<Project/>')
            (root/'node_modules'/'dep').mkdir(parents=True)
            (root/'node_modules'/'dep'/'package.json').write_text('{"version":"9.9.9"}')   # a dependency, not the project
            deep=root/'a'/'b'/'c'/'d'/'e';deep.mkdir(parents=True)
            (deep/'package.json').write_text('{"version":"0.0.1"}')                          # beyond the bound
            x=version_audit.inventory_project(root)
            self.assertEqual([i['path'] for i in x['items']],['package.json','packages/a/package.json','services/api/Api.csproj'])
            self.assertEqual([i.get('declared_version') for i in x['items']],['1.0.0','2.0.0',None])
            self.assertFalse(x['truncated'])
    @unittest.skipUnless(can_symlink(),'symlinks unavailable on this host')
    def test_inventory_ignores_symlink(self):
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as ext:
            root=Path(td);target=Path(ext)/'package.json';target.write_text('{"version":"99.0.0"}')
            (root/'package.json').symlink_to(target)
            self.assertFalse(version_audit.inventory_project(root)['items'])
    def test_inventory_reports_pyproject_gap_instead_of_crashing(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            (root/'pyproject.toml').write_text('[project]\nname="x"\nversion="1.2.3"\n')
            item=version_audit.inventory_project(root)['items'][0]
            if sys.version_info>=(3,11):
                self.assertEqual(item['declared_version'],'1.2.3')
            else:
                # tomllib is 3.11+: a missing parser is a reportable gap, not a traceback.
                self.assertEqual(item['parse_status'],'UNVERIFIED')
                self.assertIn('3.11',item['parse_reason'])
    @unittest.skipUnless(version_audit._is_source_repo(version_audit.ROOT), 'packager only exists in source repo')
    def test_package_ships_every_reference_file(self):
        # 2.5.0 shipped without references/cataloga-problemas.json, which
        # SKILL.md, plantillas.md and process_trace.py --catalog rely on.
        import importlib.util
        spec=importlib.util.spec_from_file_location('teseo_packager',version_audit.ROOT/'crear_skill_refactor_v2.5.py')
        packager=importlib.util.module_from_spec(spec);spec.loader.exec_module(packager)
        shipped={p.relative_to(version_audit.ROOT).as_posix() for p in packager.source_files()}
        refs={p.relative_to(version_audit.ROOT).as_posix() for p in (version_audit.ROOT/'references').iterdir() if p.is_file()}
        self.assertEqual(set(),refs-shipped)
    def test_semver_rejects_incomplete_version(self):
        self.assertIsNone(version_audit.SEMVER.fullmatch('2.5'))
        self.assertIsNotNone(version_audit.SEMVER.fullmatch('2.5.0-rc.1'))

if __name__=='__main__':unittest.main()
