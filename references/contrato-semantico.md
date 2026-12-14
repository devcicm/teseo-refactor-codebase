# Contrato Semántico y Registro de Esquemas — Teseo v2.5

Fuente única de verdad en código: `scripts/teseo_vocab.py`.
Este contrato elimina ambigüedades de vocabulario, códigos de salida, ejes de custodia y versiones de esquema entre todos los scripts y agentes del protocolo.

---

## 1. Veredictos vs Acciones y Códigos de Salida
- **Veredictos de evaluación (`VERDICTS`):**
  - `VERIFIED`: verificación exitosa dentro del `scope` declarado (nunca sin `checked > 0` cuando aplica un oráculo de observación).
  - `PARTIAL`: estructura o paridad válida con advertencias no bloqueantes o techo de custodia limitado.
  - `UNVERIFIED`: cero elementos comprobados o evidencia insuficiente para pronunciarse.
  - `BLOCKED`: fallo de contrato, paridad rota, invariante violada, secreto detectado o manipulación.
- **Acciones de estado (`ACTION_OK_STATUSES`):** `INITIALIZED`, `REGISTERED`, `CHECKPOINTED`, `RECORDED`, `SYNCED`, `PROMOTED`, `NEXT_CYCLE_READY`, `DERIVED`, `APPLIED`.
- **Contrato de códigos de salida CLI:**
  - `0` (`EXIT_OK`): `VERIFIED` o acción completada sin bloqueo.
  - `1` (`EXIT_DEGRADED`): `PARTIAL` o `UNVERIFIED` en validadores de compuerta.
  - `2` (`EXIT_BLOCKED`): `BLOCKED`, error de contrato o fallo de entrada/sanidad (incluyendo `teseo_state.py memory-read` ante notas manipuladas).

---

## 2. Dos Ejes Independientes: Paridad Técnica vs Custodia OS
Para evitar fatiga de `PARTIAL` en proyectos legacy o Windows nativo, toda auditoría consolidada (`teseo.py doctor`, `sdlc_audit.py`) separa:
- **`technicalParity`:** `VERIFIED | PARTIAL | BLOCKED` (contratos, tests, ciclos, seguridad, migraciones, SLOs).
- **`custodyLevel`:**
  - `POSIX_FULL`: host POSIX con `/usr/bin/git` confiable (`O_NOFOLLOW`, `dir_fd`, `flock`).
  - `WINDOWS_PARTIAL`: Windows nativo con custodia explícita (`WINDOWS_CUSTODIA_GIT_AUTORIZADA`, sin confinamiento POSIX de escritura).
  - `UNVERIFIED_CUSTODY`: sin binario Git confiable o sin entorno verificable.
- **`confinement` (mecanismo físico real):** `POSIX_LOCK_DIRFD`, `POSIX_DIRFD`, `PATH_CHECKS`, `WINDOWS_CUSTODIA_GIT_AUTORIZADA`.

---

## 3. Calificadores de Alcance (`VERIFICATION_SCOPES`)
Un `VERIFIED` nunca es absoluto; siempre se interpreta bajo su alcance:
- `STRUCTURE_ONLY`: formato, hashes y máquinas de estados válidos (sin probar comportamiento runtime).
- `STATIC_ALIGNMENT`: alineación estática productor ↔ consumidor / código ↔ contrato.
- `OBSERVED_PARITY`: paridad comprobada con observaciones reales (`checked > 0`, HTTP loopback, SQLite o navegador).
- `SOURCE_TO_CONTRACT_RECONCILIATION`: reconciliación entre código fuente extraído y contrato declarado.

---

## 4. Tipos Estrictos y Loopback
- **`JSON_TYPES`:** `string`, `integer`, `number`, `boolean`, `array`, `object`, `null` (siempre estricto: `bool != int`, `float != int`).
- **`CORRELATION_FIELD_TYPES`:** `JSON_TYPES` + `any` (para campos polimórficos en `correlation_graph.py`).
- **`LOOPBACK_HOSTS`:** únicamente `127.0.0.1`, `localhost`, `::1`.

---

## 5. Registro Canónico de Esquemas (`SCHEMA_REGISTRY`)
Todo contrato JSON del ecosistema Teseo declara su `version` canónica:

| Contrato | `version` canónica | Validador principal |
| :--- | :--- | :--- |
| Estado del run | `teseo-run-state-v1` | `process_trace.py`, `teseo_state.py` |
| Punto de corte | `teseo-checkpoint-v1` | `teseo_state.py` |
| Contrato de servicios | `teseo-service-contract-v1` | `contract_check.py`, `contract_extract.py` |
| Registro de flujos | `teseo-workflow-registry-v1` | `workflow_check.py`, `contract_extract.py` |
| Grafo de pruebas | `teseo-test-graph-v1` | `test_map.py` |
| Correlación campos/grafos | `teseo-correlation-graph-v1` | `correlation_graph.py` |
| Ciclo de ramas/worktrees | `teseo-branch-lifecycle-v1` | `branch_lifecycle.py` |
| Reclamos de worktrees | `teseo-worktree-claims-v1` | `worktree_guard.py` |
| Snapshot SQLite | `teseo-sqlite-snapshot-v1` | `state_snapshot.py` |
| Grafo de evidencia | `teseo-evidence-v2.5` | `evidence_graph.py` |
| Invariantes | `teseo-invariants-v2.5` | `verify_invariants.py` |
| Plan SAGA declarativo | `teseo-saga-plan-v1` | `saga_runner.py` |
| Presupuesto SLO/SLI | `teseo-slo-spec-v1` | `security_slo_audit.py` |

## 6. Convención CLI Unificada y Matriz de Sistemas Operativos
- Punto de entrada único: `scripts/teseo.py <comando> [args...]`.
- Flag canónico de repositorio: `--repo` (con alias `--root` / `--project` conservados por compatibilidad en los scripts individuales).
- **Linux / macOS / WSL2 (POSIX):** `custodyLevel = POSIX_FULL`, `confinement = POSIX_LOCK_DIRFD` (`O_NOFOLLOW`, `dir_fd`, `flock`, `/usr/bin/git`).
- **Windows nativo:** `custodyLevel = WINDOWS_PARTIAL`, `confinement = PATH_CHECKS` / `WINDOWS_CUSTODIA_GIT_AUTORIZADA` (`git_guard.py windows-custody`, `--refs-file` para PowerShell 5.1, `branch_lifecycle.py check-ports` con `OpenProcess`). Para confinamiento completo en Windows, operar por vía particionada WSL2 + Windows.
