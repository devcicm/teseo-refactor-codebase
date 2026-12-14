#!/usr/bin/env python3
"""environment_probe.py — inventario operacional genérico READ-ONLY.

No presupone lenguaje, DB, framework ni hardware. Observa plataforma,
executables conocidos y artefactos de dependencia/build. La presencia de un
artefacto es evidencia candidata, NO prueba de que sea una dimensión activa E(P).
"""
from __future__ import annotations
import argparse, hashlib, json, locale, os, platform, re, shutil, sys, urllib.parse
from pathlib import Path
from path_policy import CONFINEMENT, read_confined, Denied

SKIP_DIRS={'.git','.hg','.svn','node_modules','vendor','dist','build','target','bin','obj','.venv','venv','__pycache__','.next','.cache'}
TOOLS={
 'python':['python','--version'], 'python3':['python3','--version'], 'node':['node','--version'],
 'java':['java','-version'], 'dotnet':['dotnet','--version'], 'go':['go','version'],
 'rustc':['rustc','--version'], 'cargo':['cargo','--version'], 'gcc':['gcc','--version'],
 'clang':['clang','--version'], 'php':['php','--version'], 'ruby':['ruby','--version'],
 'npm':['npm','--version'], 'pnpm':['pnpm','--version'], 'yarn':['yarn','--version'],
 'pip':['pip','--version'], 'poetry':['poetry','--version'], 'uv':['uv','--version'],
 'mvn':['mvn','--version'], 'gradle':['gradle','--version']}
ARTIFACT_NAMES={
 'package.json','package-lock.json','npm-shrinkwrap.json','pnpm-lock.yaml','yarn.lock',
 'pyproject.toml','requirements.txt','poetry.lock','uv.lock','Pipfile','Pipfile.lock',
 'pom.xml','build.gradle','build.gradle.kts','gradle.lockfile','go.mod','go.sum',
 'Cargo.toml','Cargo.lock','composer.json','composer.lock','Gemfile','Gemfile.lock',
 'packages.lock.json','Directory.Packages.props','Makefile','CMakeLists.txt','Dockerfile'}
ARTIFACT_SUFFIXES={'.sln','.csproj','.fsproj','.vbproj'}
ENV_FILES={'.env','.env.local','.env.development','.env.production','.env.staging','.env.test','.env.example'}
ENV_MODE_KEYS={'NODE_ENV','ASPNETCORE_ENVIRONMENT','DOTNET_ENVIRONMENT','APP_ENV','FLASK_ENV',
               'RAILS_ENV','DJANGO_SETTINGS_MODULE','ENVIRONMENT','ENV'}
PROD_MODE_VALUES={'prod','production','live','prd'}
DB_KEY_RE=re.compile(r'(?:^|_)(?:DATABASE|DB|POSTGRES|PG|MYSQL|MARIADB|MSSQL|SQLSERVER|MONGO|MONGODB|REDIS|SQLITE)(?:_|$)|CONNECTION_?STRING',re.I)
PROD_HOST_HINTS=('prod','production','live','rds.amazonaws.com','database.windows.net',
                 'supabase.co','neon.tech','planetscale','cloudsql','render.com','railway.app')
LOOPBACK_HOSTS={'localhost','127.0.0.1','::1','0.0.0.0'}
ENV_LINE_RE=re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$')


def _classify_db_origin(raw_value: str) -> dict:
    """Classify a database URL/host WITHOUT ever returning credentials or raw secrets."""
    val = raw_value.strip().strip('"').strip("'")
    low = val.lower()
    if not val:
        return {'engine': 'unknown', 'origin_class': 'EMPTY', 'redacted_target': ''}
    if low.startswith('sqlite') or low.endswith(('.db', '.sqlite', '.sqlite3')) or ':memory:' in low:
        return {'engine': 'sqlite', 'origin_class': 'LOCAL_FILE', 'redacted_target': 'sqlite:local'}
    engine = 'unknown'
    host = ''
    if '://' in val:
        try:
            parsed = urllib.parse.urlparse(val)
            scheme = (parsed.scheme or '').split('+')[0].lower()
            engine = scheme or 'unknown'
            host = (parsed.hostname or '').lower()
            port = f':{parsed.port}' if parsed.port else ''
            redacted = f'{engine}://[REDACTED]@{host}{port}/[REDACTED]' if host else f'{engine}://[REDACTED]'
        except ValueError:
            redacted = '[REDACTED_URI]'
    else:
        # Key=Value ADO.NET / SQL Server / plain hostname style.
        m_host = re.search(r'(?:Server|Data Source|Host)\s*=\s*([^;,\s]+)', val, re.I)
        host = (m_host.group(1) if m_host else (val if re.fullmatch(r'[A-Za-z0-9._-]+', val) else '')).lower()
        engine = 'sqlserver' if m_host else 'unknown'
        redacted = f'{engine}:{host}' if host else '[REDACTED]'
    if host in LOOPBACK_HOSTS or host.endswith('.local'):
        origin = 'LOOPBACK'
    elif any(hint in host or hint in low for hint in PROD_HOST_HINTS):
        origin = 'PRODUCTION_NAMED'
    elif host:
        origin = 'REMOTE_HOST'
    else:
        origin = 'UNVERIFIED_TARGET'
    return {'engine': engine, 'origin_class': origin, 'redacted_target': redacted}


def _parse_env_file(text: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith('#'):
            continue
        m = ENV_LINE_RE.match(line)
        if m:
            pairs[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return pairs


def inspect_env_and_db(root: Path) -> dict:
    """Passive, redacted inventory of env vars & DB origins (NEVER exposes secret values)."""
    env_files_found: list[dict] = []
    mode_declarations: list[dict] = []
    db_origins: list[dict] = []
    risks: list[str] = []

    def _record_pairs(source_name: str, pairs: dict[str, str], is_example: bool = False):
        for key, val in sorted(pairs.items()):
            if key in ENV_MODE_KEYS:
                safe_val = val[:40]
                is_prod = any(tok in safe_val.lower() for tok in PROD_MODE_VALUES)
                mode_declarations.append({'source': source_name, 'key': key, 'value': safe_val, 'production_risk': is_prod})
                if is_prod and not is_example:
                    risks.append(f'PRODUCTION_ENV:{source_name}:{key}={safe_val}')
            if DB_KEY_RE.search(key):
                info = _classify_db_origin(val)
                entry = {'source': source_name, 'key': key, **info}
                db_origins.append(entry)
                if not is_example and info['origin_class'] in ('PRODUCTION_NAMED', 'REMOTE_HOST'):
                    risks.append(f'UNISOLATED_DB_ORIGIN:{source_name}:{key}:{info["origin_class"]}')

    # 1. Inspect top-level .env* files passively via read_confined (names + keys only; values redacted).
    example_keys: set[str] = set()
    configured_keys: set[str] = set()
    for name in sorted(ENV_FILES):
        p = root / name
        if p.is_file() and not p.is_symlink():
            try:
                raw = read_confined(root, name, max_bytes=200_000).decode('utf-8', errors='replace')
            except (OSError, Denied):
                continue
            pairs = _parse_env_file(raw)
            env_files_found.append({'path': name, 'keys': sorted(pairs.keys()), 'values_redacted': True})
            is_ex = name.endswith('.example')
            if is_ex:
                example_keys.update(pairs.keys())
            else:
                configured_keys.update(pairs.keys())
            _record_pairs(name, pairs, is_example=is_ex)

    # 2. Inspect active process environment (ONLY mode keys + DB keys; all other vars & secret values ignored).
    configured_keys.update(os.environ.keys())
    active_subset = {k: v for k, v in os.environ.items() if k in ENV_MODE_KEYS or DB_KEY_RE.search(k)}
    if active_subset:
        _record_pairs('process.env', active_subset, is_example=False)

    missing_required_env_keys = sorted(example_keys - configured_keys)
    if risks:
        safety_status = 'BLOCKED_PRODUCTION_OR_REMOTE_TARGET'
    elif missing_required_env_keys:
        safety_status = 'INCOMPLETE_CONFIG_ASK_OWNER'
    elif db_origins or mode_declarations:
        safety_status = 'LOCAL_ISOLATED'
    else:
        safety_status = 'NO_DB_OR_ENV_DETECTED'

    return {
        'env_files': env_files_found,
        'mode_declarations': mode_declarations,
        'database_origins': db_origins,
        'missing_required_env_keys': missing_required_env_keys,
        'risks': sorted(set(risks)),
        'safety_status': safety_status,
        'redaction_policy': 'Secret values and DB credentials are never recorded; only variable names, mode tags and redacted host/engine classifications appear.',
    }


def sha256(p:Path)->str:
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()

def installed_tools():
    """Passive presence-only inventory; never invoke a project-controlled executable."""
    result={}
    for name,args in TOOLS.items():
        candidate=shutil.which(args[0])
        if candidate:
            result[name]={'candidate_path':candidate,'executed':False,
                          'trust':'UNVERIFIED_PATH', 'version':'NOT_PROBED'}
    return result

def artifacts(root:Path, limit=500):
    rows=[]
    for base,dirs,files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (Path(base)/d).is_symlink()]
        for name in files:
            p=Path(base)/name
            if not p.is_symlink() and (name in ARTIFACT_NAMES or p.suffix.lower() in ARTIFACT_SUFFIXES):
                try:
                    relative=p.relative_to(root).as_posix()  # POSIX components: read_confined rejects backslashes
                    raw=read_confined(root, relative, max_bytes=10_000_000)
                    rows.append({'path':relative,'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()})
                except (OSError, Denied): continue
                if len(rows)>=limit: return rows+[{'truncated':True}]
    return sorted(rows,key=lambda x:x.get('path',''))

def _encoding_profile():
    pref = locale.getpreferredencoding(False) or 'unknown'
    stdout_enc = getattr(sys.stdout, 'encoding', None) or 'unknown'
    py_utf8 = os.environ.get('PYTHONUTF8', '')
    is_win = os.name == 'nt'
    non_utf8_risk = is_win and ('utf' not in pref.lower() or 'utf' not in stdout_enc.lower()) and py_utf8 != '1'
    return {
        'os_name': os.name,
        'system': platform.system(),
        'python_default_encoding': sys.getdefaultencoding(),
        'locale_preferred_encoding': pref,
        'filesystem_encoding': sys.getfilesystemencoding(),
        'stdout_encoding': stdout_enc,
        'pythonutf8_env': py_utf8 or None,
        'utf8_safe_by_default': not non_utf8_risk,
        'warnings': (['WINDOWS_NON_UTF8_LOCALE_RISK:use_explicit_utf8_and_utf8_sig_on_read'] if non_utf8_risk else []),
    }


def probe(root:Path):
    root=root.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f'ROOT_NOT_DIRECTORY: {root}')
    tools=installed_tools()
    env_db=inspect_env_and_db(root)
    return {
      'probe':'refactor-codebase-environment-v2.5','read_only_intent':True, 'external_commands_executed':0,
      'root':str(root),'cwd':os.getcwd(),
      'platform':{'system':platform.system(),'release':platform.release(),'machine':platform.machine(),'python_for_probe':platform.python_version()},
      'encoding_and_os': _encoding_profile(),
      'detected_tools':tools,'candidate_artifacts':artifacts(root),
      'env_and_database':env_db,
      'confinement':CONFINEMENT,
      'limitations':[] if CONFINEMENT=='POSIX_DIRFD' else ['Reads use path checks (lstat + resolve), not POSIX dirfd confinement: a swap between check and read is possible.'],
      'warning':'Discovery only: detected tools/artifacts are candidates. Activate E(P) dimensions only with project evidence.'}

def self_test():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        r=Path(td); (r/'package.json').write_text('{}',encoding='utf-8'); (r/'go.mod').write_text('module x',encoding='utf-8')
        d=probe(r); paths={x.get('path') for x in d['candidate_artifacts']}
        assert {'package.json','go.mod'} <= paths
        assert d['read_only_intent'] is True
    print('SELF-TEST OK')

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('root',nargs='?',default='.')
    ap.add_argument('--self-test',action='store_true')
    ap.add_argument('--check-safe-env',action='store_true',
                    help='exit 2 (BLOCKED) if production env vars or remote/production DB origins are detected')
    a=ap.parse_args()
    if a.self_test: return self_test()
    try:
        result = probe(Path(a.root))
    except OSError as exc:
        print(json.dumps({'status':'BLOCKED','reason':str(exc)},ensure_ascii=False),file=sys.stderr)
        return 2
    print(json.dumps(result,ensure_ascii=False,indent=2))
    if a.check_safe_env and result['env_and_database']['risks']:
        return 2
    return 0
if __name__=='__main__': sys.exit(main() or 0)
