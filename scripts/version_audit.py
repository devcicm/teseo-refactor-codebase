#!/usr/bin/env python3
"""Version & purpose gate: static evidence only, no project executables launched.

The self-check validates Teseo's claims/identities. Project inventory reports
candidate declarations; never equates manifest text with effective runtime.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$')
ID = re.compile(r'\b(?:N|D|FE|BE|ALG|RES|OBJ)-\d\d\b')
SUPPORTED = {'TESTED_SCOPE','IMPLEMENTED_LIMITED','DOCUMENTED_PROCEDURE','NOT_IMPLEMENTED'}


def _load_json(path):
    if path.is_symlink() or path.stat().st_size > 500_000:
        raise ValueError('unsafe metadata file')
    return json.loads(path.read_text(encoding='utf-8-sig'))


def _is_source_repo(root: Path) -> bool:
    return (root / 'crear_skill_refactor_v2.5.py').is_file() and (root / 'README.md').is_file()


def audit_self(root=ROOT):
    root=Path(root).resolve()
    errors=[]
    is_source = _is_source_repo(root)
    try:
        v=_load_json(root/'VERSION.json');c=_load_json(root/'CAPABILITIES.json')
        ver=v['release_version']; protocol=v['protocol_version']
        if not SEMVER.fullmatch(ver):errors.append('INVALID_SEMVER')
        if v['release_channel']=='release_candidate' and '-' not in ver:
            errors.append('CANDIDATE_MUST_HAVE_PRERELEASE')
        if not re.fullmatch(r'teseo-v\d+\.\d+',protocol):errors.append('INVALID_PROTOCOL_ID')
        if protocol not in v['guard_compatible_protocols']:errors.append('GUARD_PROTOCOL_NOT_SUPPORTED')
        doc_keys = ['SKILL.md', 'README.md'] if is_source else ['SKILL.md']
        for key in doc_keys:
            content=(root/key).read_text(encoding='utf-8')
            if f'v{ver}' not in content[:4500]:errors.append('VERSION_MISMATCH_'+key)
        criteria=(root/v['criteria']['file']).read_bytes()
        if hashlib.sha256(criteria).hexdigest()!=v['criteria']['sha256']:errors.append('CATALOG_SHA_DRIFT')
        ids=set(ID.findall(criteria.decode('utf-8'))) - {'N-01'}  # N-01 fue retirado en el catalogo historico
        if len(ids)!=v['criteria']['count'] or len(ids)!=77:errors.append('CATALOG_COUNT_DRIFT')
        if c.get('version_source')!='VERSION.json':errors.append('CAPABILITY_VERSION_SOURCE_DRIFT')
        known=set()
        for cap in c['capabilities']:
            code=cap['id']
            if code in known:errors.append('DUPLICATE_CAPABILITY_'+code)
            known.add(code)
            if cap['status'] not in SUPPORTED:errors.append('INVALID_CAPABILITY_STATUS_'+code)
            if not cap.get('claim'):errors.append('MISSING_CLAIM_'+code)
            if cap['status']!='NOT_IMPLEMENTED' and not cap['evidence']:
                errors.append('MISSING_EVIDENCE_'+code)
            for item in cap['evidence']:
                p=root/item
                if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(root):
                    errors.append('MISSING_EVIDENCE_FILE_'+code+':'+item)
        if is_source:
            package=(root/'crear_skill_refactor_v2.5.py').read_text(encoding='utf-8')
            if 'release_version()' not in package or 'VERSION.json' not in package:
                errors.append('PACKAGER_NOT_VERSION_DRIVEN')
        runner=(root/'scripts/teseo_runner.py').read_text(encoding='utf-8')
        guard=(root/'scripts/git_guard.py').read_text(encoding='utf-8')
        if "'teseo-v2.5'" not in runner:errors.append('RUNNER_PROTOCOL_MISMATCH')
        for supported in v['guard_compatible_protocols']:
            if repr(supported) not in guard:errors.append('GUARD_PROTOCOL_MISMATCH_'+supported)
        if "pre['protocol']='teseo-v2.4'" in runner:errors.append('HIDDEN_PROTOCOL_REWRITE')
        # Behavioural check: the guard must pass its own version gate for every
        # declared protocol and reject an undeclared one. Matching text in the
        # source proves nothing about what the guard accepts. Loaded from the
        # audited tree by path: a cached "git_guard" module could be another file.
        import importlib.util
        loaded=importlib.util.spec_from_file_location('teseo_audit_git_guard',root/'scripts'/'git_guard.py')
        git_guard=importlib.util.module_from_spec(loaded);loaded.loader.exec_module(git_guard)
        for supported in v['guard_compatible_protocols']:
            try:git_guard.check_contract({'protocol':supported,'repository':{}},'preflight')
            except git_guard.Blocked as ex:
                if str(ex)!='INCOMPLETE_IDENTITY':errors.append('GUARD_REJECTS_'+supported)
            else:errors.append('GUARD_REJECTS_'+supported)
        try:git_guard.check_contract({'protocol':'teseo-v0.0','repository':{}},'preflight')
        except git_guard.Blocked as ex:
            if str(ex)!='INVALID_CONTRACT_VERSION':errors.append('GUARD_ACCEPTS_UNDECLARED_PROTOCOL')
        else:errors.append('GUARD_ACCEPTS_UNDECLARED_PROTOCOL')
    except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
        errors.append('METADATA_UNREADABLE:'+type(exc).__name__)
    return errors


MANIFESTS=(
    'package.json','pyproject.toml','Cargo.toml','go.mod','composer.json',
    'gradle.properties','pom.xml','Dockerfile','global.json','.tool-versions',
    '.nvmrc','.node-version','.python-version','Gemfile',
    'package-lock.json','pnpm-lock.yaml','yarn.lock','poetry.lock','Cargo.lock',
)
MANIFEST_SUFFIXES=('.csproj',)
# Dependencies, build output and VCS trees are not the project's own declarations.
SKIP_DIRS={'.git','.hg','.svn','node_modules','vendor','dist','build','target',
           'bin','obj','.venv','venv','__pycache__','.next','.cache'}
MAX_DEPTH=4      # directories below the root: monorepos nest workspaces a few levels down
MAX_ITEMS=500

def manifest_files(root):
    """Own manifests: the root first, then nested workspaces within a bounded depth."""
    found=[]
    for base,dirs,files in os.walk(root):
        depth=len(Path(base).relative_to(root).parts)
        dirs[:]=sorted(d for d in dirs if d not in SKIP_DIRS and not (Path(base)/d).is_symlink())
        if depth>=MAX_DEPTH:dirs[:]=[]
        for name in sorted(files):
            if name in MANIFESTS or name.lower().endswith(MANIFEST_SUFFIXES):found.append(Path(base)/name)
    return found

def inventory_project(root):
    root=Path(root).resolve(strict=True)
    if not root.is_dir(): raise ValueError('PROJECT_NOT_DIRECTORY')
    items=[];truncated=False
    # A monorepo declares its versions inside its workspaces, not only at the root.
    for p in manifest_files(root):
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(root):continue
        if len(items)>=MAX_ITEMS:truncated=True;break
        size=p.stat().st_size
        relative=p.relative_to(root).as_posix()
        if size>500_000:
            items.append({'path':relative,'status':'SKIPPED_OVERSIZE'})
            continue
        h=hashlib.sha256(p.read_bytes()).hexdigest()
        entry={'path':relative,'sha256':h,'status':'DECLARED_CANDIDATE','effective_runtime':'UNVERIFIED'}
        if p.name=='package.json':
            try:
                o=_load_json(p)
                if not isinstance(o,dict):
                    entry['parse_status']='UNVERIFIED'
                else:
                    entry['declared_version']=o.get('version')
                    entry['engine_constraints']=o.get('engines',{}) if isinstance(o.get('engines'),dict) else {}
            except (ValueError,OSError):entry['parse_status']='UNVERIFIED'
        elif p.name=='pyproject.toml':
            try:
                import tomllib
            except ModuleNotFoundError:  # Python < 3.11: report the gap instead of crashing
                entry['parse_status']='UNVERIFIED';entry['parse_reason']='pyproject.toml needs Python 3.11+ (tomllib)'
            else:
                try:
                    o=tomllib.loads(p.read_text(encoding='utf-8'))
                    proj=o.get('project') if isinstance(o,dict) else None
                    if not isinstance(proj,dict):
                        entry['parse_status']='UNVERIFIED'
                    else:
                        entry['declared_version']=proj.get('version')
                        entry['python_constraint']=proj.get('requires-python')
                except (UnicodeError,ValueError,OSError):entry['parse_status']='UNVERIFIED'
        items.append(entry)
    return {'root':str(root),'source':'STATIC_MANIFEST_EVIDENCE',
            'warning':'No executable, database, runtime or deployment is invoked. Declarations are candidates; effective versions, behavior and purpose require independent evidence.',
            'limitations':['Dependency and build directories are skipped; nested workspaces are inventoried up to %d levels below the root'%MAX_DEPTH],
            'truncated':truncated,
            'items':items}


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--self-check',action='store_true')
    ap.add_argument('--project',type=Path)
    a=ap.parse_args()
    if a.self_check:
        errors=audit_self()
        scope = 'SOURCE_REPO' if _is_source_repo(ROOT) else 'INSTALLED_PACKAGE'
        print(json.dumps({'result':'PASS' if not errors else 'FAIL','scope':scope,'errors':errors},indent=2))
        if errors:return 2
    if a.project:
        try:
            print(json.dumps(inventory_project(a.project),ensure_ascii=False,indent=2))
        except (OSError, ValueError) as exc:
            print(json.dumps({'status':'BLOCKED','reason':str(exc)},ensure_ascii=False),file=sys.stderr)
            return 2
    if not a.self_check and a.project is None:
        ap.error('specify --self-check or --project PATH')
    return 0

if __name__=='__main__':sys.exit(main())
