# Validación técnica — Teseo 2.5.1-rc.1

**Fecha:** 2026-12-05. **Base:** rama `feat/teseo-v2.5.1` en `d3376ee`
(candidato `2.5.1-rc.1`, `CANDIDATE_NOT_RELEASED`; la versión estable sigue
siendo `2.5.0`). **Registro anterior:** `VALIDACION-v2.5.md` (2.5.0, 172 tests).

Este registro cubre por primera vez el candidato completo: el quinto mandato
(`e7e9bb7`), el endurecimiento greenfield/brownfield (`81b1ed5`), los cinco
commits del 2026-12-04/05 que no tenían apunte de auditoría y el contexto de
campo de la partición Windows/WSL (`d3376ee`). Las cifras se midieron en esta
validación; ninguna se copió de un documento anterior.

## Qué añade el candidato frente a 2.5.0

- Quinto mandato: paridad de modos y canales, oráculo degradado, comprobar antes
  de corregir, alcance de la verificación, ejecución sólo sobre copias y forma
  del reporte (`references/paridad-de-modos-y-redaccion.md`).
- `CREATE` opt-in en el runner, CLI oficial `teseo_state.py`, corroboración
  externa del evaluador, `RUN-STATE.json` validado y onboarding greenfield y
  brownfield (`references/adopcion-y-estado.md`).
- `workflow_check.py`, `sdlc_audit.py`, `contract_extract.py`,
  `state_snapshot.py`, `worktree_guard.py`, `sandbox_check.py` y
  `browser_capture.py`.
- Partición Windows/WSL y modo `CUSTODIA_GIT_AUTORIZADA`
  (`references/adopcion-y-estado.md` §6).

## Pruebas ejecutadas

| Entorno | Python | git | Resultado |
|---|---|---|---|
| Windows nativo | 3.14.3 | sin `/usr/bin/git` | 250: 150 PASS + 100 omitidos con motivo |
| WSL Ubuntu 22.04 (POSIX) | 3.10.12 | 2.34.1 | 250: 249 PASS + 1 omitido con motivo |
| Contenedor `python:3.12-slim` | — | — | no ejecutado en esta validación |

En Windows nativo el cargador omite 95 tests y la ejecución añade 5 omitidos
más. Motivos declarados por el cargador, contados con `__unittest_skip_why__`:

| Motivo | Tests |
|---|---|
| `teseo_runner needs POSIX and /usr/bin/git` | 39 |
| `the guard needs /usr/bin/git` | 18 |
| `needs /usr/bin/git` (planificador de integración) | 14 |
| `POSIX greenfield runner/guard/gate tests need POSIX and /usr/bin/git` | 11 |
| `the gate needs POSIX and /usr/bin/git` | 8 |
| `POSIX brownfield E2E tests need POSIX and /usr/bin/git` | 3 |
| `worktree_guard POSIX tests need POSIX and /usr/bin/git` | 1 |
| `the planner needs /usr/bin/git` (Etapa 3 contra la propia skill) | 1 |

Los 5 omitidos en ejecución corresponden a capacidades que el host no ofrece
(por ejemplo, «symlinks unavailable on this host»). El único omitido de WSL es
la simulación de conflictos, que exige git ≥ 2.40 (`merge-tree --write-tree
--merge-base`).

| Módulo | Tests | Alcance |
|---|---|---|
| `test_v25_runner` | 39 | escritura atómica y `CREATE`, recuperación, idempotencia, contratos malformados, ledger encadenado, locks, `dependsOn`, aprobación por paso |
| `test_v25_trace` | 25 | cadena de la traza, spans, veredicto sólo del evaluador, `OPER`, `INCIDENT`, catálogo, cruces con ledger y checkout, snapshot `RUN-STATE` |
| `test_v25_swarm` | 23 | arreglos de la ronda adversarial de enjambre del 2026-11-29 |
| `test_v25_greenfield` | 19 | modo preventivo de punta a punta y casos de incumplimiento |
| `test_git_guard` | 18 | preflight, ramas, HEAD, symlink, alcance, protocolos; los filtros del repo nunca se ejecutan |
| `test_v25_impact` | 17 | kernel derivado de los imports, span y trazas, `BREAKS_REFERENCE`, puntos ciegos |
| `test_v25_adversarial` | 15 | transversal: PATH falso, probe pasivo, fsmonitor, comparadores estrictos, JSON no estándar |
| `test_v25_integration` | 14 | orden y lotes de integración, simulación de conflictos sin escribir en el repo |
| `test_version_audit` | 11 | versión, catálogo, protocolos del guard, workspaces anidados, paquete completo |
| `test_v25_workflows` | 11 | registro multi-flujo, servicios con aislamiento, paridad FE/BE, consola E2E, permiso de recursos |
| `test_v25_telemetry` | 10 | aristas runtime, cobertura de flujos, pin de build, lista blanca de atributos |
| `test_v25_state` | 8 | ciclo de vida con `teseo_state.py`, auto-certificación bloqueada, veredicto externo, presupuesto de contexto, espejo |
| `test_v25_gate` | 8 | compuerta bajo contrato: PASS, FAIL y BLOCKED, logs con hash, modo plan, timeout, exclusión con escritores |
| `test_v25_brownfield` | 7 | E2E brownfield: telemetría, falso 200, `BREAKS_REFERENCE`, manifiesto `UNUSED`, repo limpio |
| `test_v25_contracts` | 6 | contrato productor-consumidor estático y sobre respuestas capturadas o loopback |
| `test_v25_evidence` | 6 | estructura y enlaces del Evidence Graph; un nodo aislado es `PARTIAL` |
| `test_v25_phase_a` | 6 | `contract_extract`, `state_snapshot`, comparadores `normalized` y `schema`, `sdlc_audit` |
| `test_v25_native_state` | 3 | traza registrada y validada sin runner en cualquier host; catálogo de la partición; regla y excepción juntas |
| `test_v25_phase_b` | 3 | envoltorios de sandbox, compuerta `requireSandbox`, captura de navegador firmada, colisiones de worktree |
| `test_v25_skill_self` | 1 | Etapa 3 del plan contra la propia skill: `row_digest` renombrado |
| **Total** | **250** | 20 módulos |

## Sondas de la partición Windows/WSL (2026-12-05)

Todas corrieron sobre repositorios desechables y se limpiaron al terminar. El
entorno era el host del titular: Windows con WSL2 Ubuntu 22.04, Python 3.10.12
y git 2.34.1 dentro de WSL, sesión de WSL como `root`.

| Sonda | Qué se probó | Resultado observado |
|---|---|---|
| 3A | Etapa 3 del plan contra la propia skill: renombrar `row_digest` en una copia | `BREAKS_REFERENCE`; consumidores `scripts/process_trace.py` y `scripts/teseo_state.py` |
| S1 | `init-run` con estado y worktree en ext4 | `INITIALIZED`, `POSIX_LOCK_DIRFD`, permisos `0700`/`0600` |
| S2 | `init-run` con el estado en `/mnt/c` | `BLOCKED: STATE_DIR_UNSAFE_PERMISSIONS` |
| S3 | `init-run` con el worktree en `/mnt/c` y el estado en ext4 | `INITIALIZED` |
| S4 | `WRITE` del runner sobre un worktree en `/mnt/c` | `APPLIED` |
| S5 | control de S4 con el worktree en ext4 | `APPLIED` |
| P1a | `init-run` nativo en Windows | `INITIALIZED`, `confinement: PATH_CHECKS` |
| P1b | `git_guard.py inspect` nativo en Windows | `BLOCKED: TRUSTED_GIT_UNAVAILABLE` |
| Interop | lanzar `cmd.exe` desde WSL | `Exec format error`, exit 126; sin `WSLInterop` en `binfmt_misc` |

La sonda 3A es ahora `tests/test_v25_skill_self.py` y la mitad nativa de P1a
es `tests/test_v25_native_state.py`.

## Hipótesis que la evidencia refutó

Se midieron y **no** se confirmaron; no se modificó nada por su causa.

- «`dist/` no coincide con la fuente»: el primer comparador devolvió cero
  ficheros porque su filtro excluía también el directorio medido. Medido bien:
  75 de 75 ficheros con el mismo SHA-256.
- «Hay siete referencias rotas»: las siete rutas son ejemplos dentro de fixtures
  y de documentación, no enlaces a ficheros de la skill.
- «El runner no puede escribir en un worktree del lado Windows»: refutado por
  S4.
- «`init-run` rechaza un worktree en `/mnt/c`»: refutado por S3.
- «El runner rechaza la escritura en `/mnt/c` por el sistema de ficheros»: el
  `SOURCE_CONTENT_DRIFT` de las dos primeras sondas venía de un hash calculado
  sin el salto de línea final del fichero real; era un defecto del observador.

## Límites / NO VERIFICADO

- El paquete instalado no pasa su propia verificación. En
  `~/.claude/skills/refactor-codebase`, `version_audit.py --self-check`
  responde `METADATA_UNREADABLE:FileNotFoundError` y fallan cuatro tests de
  `test_version_audit` (`test_self_consistency`,
  `test_detects_changed_declared_version`, `test_package_ships_every_reference_file`
  y `test_self_check_verifies_guard_protocols_by_behaviour`): necesitan
  `README.md` y el empaquetador, que no viajan en el paquete. Es preexistente;
  la skill instalada antes de este cambio fallaba en los mismos cuatro. Los
  tres tests de `test_v25_native_state` pasan también desde la ubicación
  instalada. Hallazgo H9 de `AUDITORIA-DE-VERSIONADO.md`.
- No se ejecutó la suite en contenedor ni en macOS, y no se ejecutó el CI: los
  commits de esta validación no se han publicado.
- No se volvió a medir `CREATE` sobre `/mnt/c` sin `metadata`
  (`FS_MODE_UNSUPPORTED` lo cubre un test de la suite, no una sonda de hoy).
- No se probó `gate_runner.py` con un argv de Windows cuando el interop está
  registrado, ni el reanclaje del contrato cuando no lo está.
- La vía particionada y el modo `CUSTODIA_GIT_AUTORIZADA` están en el escalón
  (a): falta su primer uso real en un worktree desechable con el titular.
- Del plan de etapas 3–5 no consta evidencia documentada de los tres escalones
  de despliegue de la Etapa 4 ni del volcado real de spans de la Etapa 5.
- Los controladores reales de navegador y de contenedor no se ejecutaron en
  esta validación: sus tests usan fixtures.

## Comandos reproducibles

```bash
python -m unittest discover -s tests -v
python scripts/version_audit.py --self-check
python crear_skill_refactor_v2.5.py --check
python crear_skill_refactor_v2.5.py
(cd dist/refactor-codebase && sha256sum -c MANIFEST.sha256)
```

En Windows, la misma suite desde la raíz de la skill con `python -m unittest
discover -s tests`. En WSL, confirmar primero la identidad del directorio:

```bash
wsl --cd "<ruta-wsl-de-la-skill>" -- pwd
wsl --cd "<ruta-wsl-de-la-skill>" -- python3 -m unittest discover -s tests
```
