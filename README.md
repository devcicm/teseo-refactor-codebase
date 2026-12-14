# Teseo — Refactor Codebase Skill v2.5.2

Skill de **refactorización incremental con trazabilidad y comprobación de contratos**, fundamentada en el barco de Teseo. Independiente del lenguaje, framework, base de datos o sistema operativo analizado.

## Evolución v2.5.2 (release estable)

El catálogo **77 criterios originales** (N 10, D 6, FE 24, BE 22, ALG 5, RES 5, OBJ 5) se conserva sin renumeraciones. V2.5 agrega guardas ejecutables de alcance e integridad, pero **no implementa automáticamente los 77 criterios como transformaciones**.

- Arqueología top-down/bottom-up, diagramas ASCII AS-IS/AS-BUILT, segmentación y clasificación de evidencias.
- Baseline C(P), Q(P), E(P), análisis diferencial e integral de cambios acumulados.
- Máquina del tiempo de Git, worktrees de referencia/refactor, historia y diagnóstico.
- Discovery pasivo sin lanzar herramientas externas detectadas; lectura confinada que declara su nivel de confinamiento.
- Git guard resistente a fsmonitor, hooks y filtros (`clean`/`smudge`/`process`) configurados en el repositorio; matcher de rutas por componentes. Los comandos que pintan parches llevan `--no-ext-diff --no-textconv`.
- Runner acotado POSIX `teseo_runner.py`: escritura atómica de **archivo existente** (`WRITE`) conservando modo y dueño, creación exclusiva opt-in de archivos nuevos (`CREATE`, p. ej. en greenfield preventivo) sin sobrescribir, control de versión/hash, autorización con expiración, registro PREPARED/COMMITTED/RECOVER, y recuperación del before-image (o eliminación verificada por SHA-256 en `CREATE`).
- Gestor oficial de estado `teseo_state.py`: inicialización de run, registro validado de eventos encadenados (`event`, bloqueando auto-certificación del evaluador), veredictos ligados por SHA-256 a archivo externo (`record-verdict`), inventario (`upsert-piece`), snapshot (`update-state`), avance de contrato tras `GATE PASS` (`advance-contract`) y espejo sólo lectura verificado (`sync-mirror`).
- Verificación independiente *conceptual* de invariantes observados y validación estructural de Evidence Graph.
- Varios agentes en worktrees paralelos: el kernel se deriva de los imports del repo (módulos a los que llega (casi) todo punto de entrada, umbral 0,9); por cambio, criticidad, span y trazas, y si dejaría el programa sin arrancar. Lo que el escaneo no ve se mide, no se oculta. Para otros lenguajes (C#, Java, Go, Rust…) hace de lector `devcicm/code-graph`, que Teseo importa o ejecuta de forma opt-in. Con eso sale el orden de integración, con simulación de conflictos; cada lote se compila y se verifica antes de reanclar a los demás.
- Aserciones del código: inventario por lenguaje, qué flag puede apagarlas en ejecución, y qué se puede tocar de ellas en un refactor puro.
- Trazabilidad del ciclo de vida: la tarea registra su traza (spans de fases, sprints, pasos y compuertas, encadenada por hash) y el inventario de piezas (toda pieza existente con estado y ubicación); toda operación declara referencia y ubicación al hacerse, y todo problema se anota con causa, solución y tipo del catálogo — los recurrentes alimentan la retrospectiva (DMAIC, 5S, Kaizen). Un EVALUADOR externo y sólo lectura corrobora cada sprint sin frenar el trabajo — sólo la integración espera su veredicto.
- Compuerta con enforcement real: `gate_runner.py` ejecuta sólo el argv que el coordinador firmó en el contrato (timeout obligatorio, locks tomados, resultado y hash de salida en el ledger). No es un sandbox OS.
- Puntos ciegos con evidencia de runtime: si tus servicios emiten spans con atributos de código, `telemetry.py` los importa (lista blanca de atributos), detecta las aristas que el estático no ve y dice qué flujos dorados alcanza cada lote.
- Memoria y onboarding: el snapshot `RUN-STATE.json` se valida contra la traza y el estante al rehidratar; adopción por capas para proyectos existentes y modo preventivo para proyectos nuevos (`references/adopcion-y-estado.md`).

## Contrato verificable de versión y propósito

- **Release estable actual:** `2.5.2`, fuente única `VERSION.json`. Consolida el CLI unificado (`scripts/teseo.py` con perfiles `lightweight|standard|strict`, `doctor` de 2 ejes y `schemas`), el contrato semántico único (`scripts/teseo_vocab.py` + `references/contrato-semantico.md`), el gestor de ciclos de ramas/worktrees y guardia de puertos/PIDs zombi (`scripts/branch_lifecycle.py`), y las auditorías pasivas de migraciones y seguridad/SBOM/SLO; conserva el protocolo `teseo-v2.5` y el catálogo inmutable de 77 criterios.
- **Releases estables anteriores:** `2.5.1` y `2.5.0`. Promovidos tras rondas de refutación adversaria, piloto en campo y revalidación multiplataforma. Sus tags y artefactos no se sobrescriben.
- **Protocolo:** `teseo-v2.5` (no debe confundirse con versión de producto). El guard es compatible con contratos heredados `teseo-v2.4` y nuevos `teseo-v2.5`; el runner sólo acepta `teseo-v2.5`.
- **Catálogo:** 77 criterios documentados; no se afirman 77 automatizadores.
- **Capacidades reales:** `CAPABILITIES.json` separa implementado/probado, implementado limitado, documentación y pendiente.
- **Proyectos refactorizados:** la compuerta **Version-Purpose-Compatibility** separa promesas, implementación demostrada, versión declarada, resuelta y rango compatible. Ver `references/versionado-y-proposito.md`.

## Plataformas y matriz de Sistemas Operativos

- **Python ≥ 3.9**, sólo biblioteca estándar (`pyproject.toml` requiere 3.11+; antes se reporta como no analizado, sin fallar).
- **Verificación de entorno y codificación:** `python scripts/teseo.py doctor --repo <ruta>` evalúa automáticamente el SO, el perfil UTF-8 (`environment_probe.py -> encoding_and_os`), la **paridad técnica (`technicalParity`)** y el **nivel de custodia (`custodyLevel`)** por separado.

| Sistema Operativo | Nivel de Custodia (`custodyLevel`) | Mecanismo (`confinement`) | Qué opera de forma nativa | Notas operativas |
| :--- | :--- | :--- | :--- | :--- |
| **Linux / WSL2 (Ubuntu, Debian, etc.)** | `POSIX_FULL` | `POSIX_LOCK_DIRFD` / `POSIX_DIRFD` | **100% del protocolo:** `teseo_runner.py` (`WRITE`/`CREATE`/`RECOVER` con `O_NOFOLLOW` + `dir_fd` + `flock`), `git_guard.py` (`/usr/bin/git`), `worktree_guard.py`, `sandbox_check.py`, `branch_lifecycle.py` (incluye `check-ports` y `os.kill(pid,0)`), y todos los auditores/grafos. | Entorno recomendado para confinamiento OS completo. Nunca guardar `stateDir` en `/mnt/c` ni `/tmp`. |
| **macOS (POSIX)** | `POSIX_FULL` | `POSIX_LOCK_DIRFD` / `POSIX_DIRFD` | **100% del protocolo** (mismas garantías POSIX con `/usr/bin/git` ≥ 2.31 y `fcntl.flock`). | Evitar symlinks en worktrees/stateDir; usar rutas duraderas locales. |
| **Windows nativo (PowerShell 5.1 / 7)** | `WINDOWS_PARTIAL` | `PATH_CHECKS` / `WINDOWS_CUSTODIA_GIT_AUTORIZADA` | `teseo.py`, `discover.py`, `environment_probe.py` (UTF-8), `teseo_state.py` (con `--refs-file` PowerShell-safe), `process_trace.py --state-dir`, `git_guard.py windows-custody`, `branch_lifecycle.py` (`check-ports` + `OpenProcess` Windows), `impact_graph`, `correlation_graph`, `test_map`, `contract_*`, `workflow_check`, `state_snapshot`, `saga_runner`, `migration_audit`, `security_slo_audit`, `sdlc_audit`. | `teseo_runner.py` y `git_guard.py inspect` responden `BLOCKED` honestamente (sin degradar en silencio). Usar **vía particionada WSL2 + Windows** para confinamiento completo, o `CUSTODIA_GIT_AUTORIZADA` (techo `PARTIAL`). Nunca usar `%TEMP%` para `stateDir`. |

## Estructura

```text
SKILL.md
MANIFEST.sha256
VERSION.json                # versión única de distribución + protocolo + catálogo
CAPABILITIES.json           # capacidades declaradas y respaldos
references/                 # 77 criterios, fundamentos, gobernanza y v2.5
  cataloga-problemas.json   # catálogo de tipos de incidente, sembrado con incidentes reales
  cataloga-problemas.md     # DMAIC, 5S y Kaizen sobre el proceso de refactor
  claves-obligatorias.md    # 10 claves obligatorias de cumplimiento (DISPOSE, BIG_O, ACOTAMIENTO, SAGA, estado, sinergia)
  contrato-semantico.md     # vocabulario canonico, exit codes 0/1/2, ejes technicalParity/custodyLevel y SCHEMA_REGISTRY
scripts/
  teseo.py                  # CLI unificado de entrada (perfiles lightweight/standard/strict, doctor 2-ejes, schemas y despacho)
  teseo_vocab.py            # fuente unica de vocabulario semantico, exit codes, custodia y SCHEMA_REGISTRY
  path_policy.py            # rutas seguras / matcher sin sobrealcance
  discover.py               # candidatos del código; nunca pruebas concluyentes
  environment_probe.py      # inventario PASIVO del entorno
  git_guard.py              # identidad Git; no sandbox
  teseo_runner.py           # primitivas de edición y recuperación acotadas
  verify_invariants.py      # comparadores de invariantes observados
  contract_check.py         # contratos productor-consumidor (API, endpoint, controlador, HTML y BD)
  contract_extract.py       # extractor estático de rutas/formularios desde código y reconciliador con contratos
  workflow_check.py         # registro multi-flujo de negocio, servicios int/ext, browser-use consola y compuerta de recursos
  test_map.py               # grafo de correlación de pruebas por dominio/servicio/componente para ejecución acotada
  correlation_graph.py      # correlación de campos y grafos O(V+E+F), aciclicidad, impacto dirigido y puente impact_graph+test_map
  browser_capture.py        # captura opt-in con driver real de navegador (Playwright/browser-use) y firma SHA-256
  worktree_guard.py         # detección de colisiones vivas entre worktrees y reclamos cooperativos con flock
  branch_lifecycle.py       # ciclo de vida de N ramas/worktrees, promoción a main con ID/linaje, saneamiento y siguiente ciclo
  sandbox_check.py          # verificador de envoltorios de sandbox OS (docker/podman/bwrap/firejail/unshare)
  state_snapshot.py         # snapshot/diff/restore atómico de SQLite local con SHA-256 (rechaza BDs remotas)
  saga_runner.py            # orquestador SAGA con transacciones compensatorias, idempotencia y anti-retry-storm
  migration_audit.py        # auditor pasivo de migraciones de BD (expand-contract, DDL destructivo, downgrade)
  security_slo_audit.py     # escaneo pasivo de secretos, lockfiles/SBOM, CI/CD, feature flags y presupuestos SLO/SLI
  sdlc_audit.py             # auditor automatizado Fases 0A-5 y matriz operativa ISO/IEC 25010
  evidence_graph.py         # esquema / relaciones de evidencia
  version_audit.py          # contrato de versión/propósito de la skill
  process_trace.py          # valida la traza del proceso y el inventario de piezas (solo lectura)
  teseo_state.py            # CLI validado para escribir traza, inventario, RUN-STATE, contrato y espejo
  gate_runner.py            # compuerta ejecutable bajo contrato (argv del coordinador)
  telemetry.py              # importa spans OTel: aristas de runtime, flujos por cambio
  runtime_probe.py          # alias heredado; pasivo salvo --node / --sqlite-db
  integration_order.py      # orden y lotes de integración para ramas en paralelo
  impact_graph.py           # kernel del repo derivado de sus imports; span y trazas de un cambio
  adapters/                 # ejemplos tecnológicos opcionales
tests/                      # pruebas sintéticas y adversariales
crear_skill_refactor_v2.5.py # empaquetador reproducible
crear_skill_refactor_v2.4.py # generador original, conservado por historia
```

## Instalación

```bash
# Candidato 2.5.1-rc.1 (esta rama):
git clone --branch feat/teseo-v2.5.1 https://github.com/devcicm/teseo-refactor-codebase.git
# Versión estable 2.5.0: la misma clonación con --branch feat/teseo-v2.5
cd teseo-refactor-codebase
python crear_skill_refactor_v2.5.py        # genera dist/refactor-codebase/
mkdir -p ~/.claude/skills
cp -a dist/refactor-codebase ~/.claude/skills/refactor-codebase
```

En Windows la ruta es `%USERPROFILE%\.claude\skills\`. Copiar el paquete y no el clon completo: el clon arrastraría `.git/` dentro de la skill.

La versión empaquetada contiene `SKILL.md`, `VERSION.json`, `CAPABILITIES.json`, `references/`, `scripts/`, `tests/` y `MANIFEST.sha256`. También puede instalarse en `.claude/skills/refactor-codebase/` de un proyecto.

## Verificación y empaquetado

```bash
python -m unittest discover -s tests -v
python scripts/version_audit.py --self-check
python crear_skill_refactor_v2.5.py --check
python crear_skill_refactor_v2.5.py
(cd dist/refactor-codebase && sha256sum -c MANIFEST.sha256)
```

`MANIFEST.sha256` se calcula sobre los bytes del árbol de trabajo; `.gitattributes` fuerza LF en todas las plataformas para que un clon no introduzca deriva. El ZIP es determinista para una misma versión de Python/zlib, no entre plataformas.

Para un cambio autorizado de fuentes, primero ejecutar tests y luego `python crear_skill_refactor_v2.5.py --sync-manifest`; CI **no edita** el árbol del repositorio ni hace push automático.

## Frontera de confianza / limitaciones

Una skill Markdown no impone permisos OS, y ejecutar el guard voluntariamente no impide escrituras directas. El runner sólo es un mecanismo de control cuando el **contrato, directorio de control y permisos pertenecen a un coordinador que el agente no puede modificar**. El contrato autoriza un alcance y una caducidad; para exigir la aprobación del contenido de cada paso, `"stepApproval": "coordinator"`. La herramienta no aísla servicios o datos externos ni demuestra equivalencia total con pruebas parciales. `RECOVER` restaura before-images (bytes, modo y dueño, no xattrs/ACL), también de un archivo borrado si el respaldo es válido; no revierte transacciones externas. El guard no inspecciona submódulos y rechaza objetivos dentro de ellos. Con varios worktrees en paralelo, el runner no detecta que dos de ellos cambian el mismo archivo: eso aparece al integrar. `integration_order.py` propone un orden y no lo ejecuta.

Especificación y ejemplo de contrato: [`references/gobernanza-v2.5.md`](references/gobernanza-v2.5.md).

## Licencia

**MIT.** El texto completo está en [`LICENSE`](LICENSE) y se incluye dentro del paquete distribuido.
