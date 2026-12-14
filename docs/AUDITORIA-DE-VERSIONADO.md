# Auditoría de coherencia de versiones y propósito — Teseo 2.5.0-rc.2

**Fecha:** 2026-10-14; actualizada el 2026-12-05 (últimas secciones). **Alcance:** evolución candidata de las ramas `feat/teseo-v2.5` (2.5.0) y `feat/teseo-v2.5.1` (candidato `2.5.1-rc.1`); no altera `main` ni declara una release estable.

## Contradicciones detectadas y corrección

| Superficie | Hallazgo AS-IS | Tratamiento AS-BUILT | Verificación |
|---|---|---|---|
| Identidad de release | Etiqueta `v2.5` sin distinción entre desarrollo y versión final | `VERSION.json` = `2.5.0-rc.1`, canal `release_candidate`; el empaquetador usa el valor, no un nombre hardcoded | `scripts/version_audit.py --self-check` + generador |
| Protocolo de ejecución | `teseo_runner.py` esperaba `teseo-v2.5`, mientras `git_guard.py` aceptaba `teseo-v2.4`; el runner sustituía temporalmente la versión | La compatibilidad del guard se declara y comprueba (`v2.4` y `v2.5`) y el runner ya no reescribe el protocolo | Tests original/runner y contrato de versión |
| Documentación histórica | Referencias v2.2, v2.3 y v2.4 bajo distribución v2.5 parecían contradicciones | Se conservan como procedencia histórica; `references/versionado-y-proposito.md` declara el significado de cada identidad | Revisión de documentos y self-check |
| Catálogo | Se mencionan 78 IDs incluyendo `N-01` retirado, pero hay 77 criterios **activos** | `criteria.count=77`, SHA del archivo; excluir sólo `N-01` en recuento de vigentes | Test explícito de catálogo |
| Capacidades / propósito | La documentación enumera procedimientos que no son ejecuciones automatizadas | `CAPABILITIES.json` distingue `TESTED_SCOPE`, `IMPLEMENTED_LIMITED`, `DOCUMENTED_PROCEDURE`, `NOT_IMPLEMENTED` | Verificación de existencia y estado; fixtures separados |
| Proyecto a refactorizar | Sin gate explícito para comparar propósito anunciado y arquitectura real o versiones activas vs declaradas | Guía agnóstica `VERSION-PURPOSE-AUDIT.md` y `version_audit.py --project` como discovery estático; runtime queda `UNVERIFIED` | Pruebas estáticas y adversariales |

## Fuente de verdad y restricciones

1. `VERSION.json` contiene la versión **de la distribución**, el protocolo runner y fingerprint del catálogo. Cambiar un archivo no constituye por sí solo un release.
2. `CAPABILITIES.json` es una declaración auditable. Sus referencias a scripts no significan cobertura universal de seguridad o integración. Las pruebas indicadas sólo respaldan el alcance descrito.
3. No se renombra históricamente `crear_skill_refactor_v2.4.py`, los anexos antiguos ni `docs/VALIDACION-v2.4.md`: alterar historia para ocultar versiones anteriores sería incorrecto.
4. La rama candidata conserva Git Time Machine y los 77 criterios de Teseo. El versionado de programas ajenos **se descubre por evidencia**, sin imponer SemVer ni Python a todos los proyectos.
5. La nueva compuerta no ejecuta programas del proyecto ni afirma que haya probado compatibilidad operativa. Los estados reportados en `--project` son `DECLARED_CANDIDATE` y `UNVERIFIED`.

## Diferencia entre lo declarado y lo comprobable

```
PROPOSITO DECLARADO (README / SPEC)
                 |
                 v
CAPACIDAD ALEGADA ---[EVIDENCIA]---> IMPLEMENTACION
                 |                         |
                 v                         v
 VERSION PUBLICADA/DECLARADA        CONTRATOS / TESTS
                 \                        /
                  v                      v
               RECONCILIACION
                   |
       +-----------+-----------+
       |           |           |
     VERIFIED    PARTIAL    CONTRADICTED
                   |
            VERSION-PURPOSE GATE
                   |
         REFACTOR / BLOCKED / REPORT
```

La ausencia de evidencia suficiente no autoriza afirmar que una función no existe. Las pruebas no son equivalencia total. El desarrollo de un proyecto puede emplear otro esquema de versionado; su propia política manda.

## Proceso de promoción

`2.5.0-rc.1` → auditoría adversaria en PR → `2.5.0-rc.2` (defectos corregidos; el artefacto anterior no se sobrescribe) → aceptación explícita → `2.5.0` en cambio posterior con revalidación → tag inmutable y release firmado cuando se decida publicarlo. **Promoción ejecutada el 2026-11-29:** tras la ronda adversarial de enjambre (65 hallazgos documentados, 46 corregidos con sus tests) y la revalidación en tres entornos (Windows nativo, contenedor POSIX con git 2.47, WSL) más CI real, `VERSION.json` pasa a `2.5.0` / `release` / `RELEASED`. Nunca etiquetar el commit candidato como release final sin cambios de metadatos y nueva validación.

## Límites

El guard no intercepta otras escrituras, el runner no impone sandbox OS, `version_audit.py` no verifica versiones reales de procesos, y la comparación de propósitos necesita evidencia manual/dinámica. Todas estas limitaciones se conservan expresamente para evitar promesas engañosas.

## Auditoría adversaria de la candidata (2026-11-28)

La compuerta de esta auditoría se aplicó a la propia skill: cada declaración se
contrastó con una sonda ejecutable sobre fixtures desechables. Lo que sigue
está reproducido, no inferido por lectura.

| Declaración AS-IS | Realidad comprobada | Tratamiento AS-BUILT | Verificación |
|---|---|---|---|
| "Nunca degradar las garantías silenciosamente" | En Windows `discover.py` devolvía 0 candidatos y `environment_probe.py` 0 artefactos sin avisar; su `--self-test` fallaba; el runner moría con `ModuleNotFoundError: fcntl` | Discovery multiplataforma que declara `confinement`; runner responde `BLOCKED: UNSUPPORTED_PLATFORM`; tests POSIX se omiten con motivo | Suite en Windows: 16 errores → 0 |
| "La inspección pasiva no debe ejecutar … filtros" | El `git status` del guard ejecutaba filtros `clean` y `process` del repo (mecanismo de git-lfs), también dentro de submódulos | Filtros neutralizados por configuración; `--ignore-submodules=all`; objetivo en submódulo rechazado | Espía no ejecutado; `test_git_guard.py` |
| Prueba obligatoria "contrato malformado → BLOCKED" | Tipos malformados daban traceback; `"approved": "false"` autorizaba; `authorizedOperations: "…RECOVER"` autorizaba por subcadena | Validación estricta de formas; `approved` sólo `true` booleano; operaciones como lista | `test_malformed_inputs_exit_as_blocked_json` |
| Runner: "recuperación del before-image" | WRITE dejaba `0755 → 0600` y RECOVER no devolvía el modo; tras RECOVER un WRITE repetido respondía `ALREADY_APPLIED` | Modo y dueño conservados; paso recuperado queda cerrado | `test_write_keeps_file_mode_and_recover_restores_it` |
| "external_commands_executed: 0" | `runtime_probe.py` lanzaba `node` del PATH en cada invocación | Pasivo por defecto; `--node` explícito | `test_runtime_probe_is_passive_unless_node_is_requested` |
| `paridad.md`: 7 comparadores | 5 implementados; `normalized` y `schema` no existían y no se decía | Declarado en `verify_invariants.py`, `paridad.md` y `CAPABILITIES.json` | `test_unknown_comparator_not_green` |
| `exact`: "bytes/texto/valor idéntico" | `1`, `1.0` y `true` comparaban igual | Estricto por tipo; JSON sin `NaN` ni claves duplicadas | `test_exact_comparator_distinguishes_json_types` |
| Evidence Graph "valida procedencia" | Un nodo sin ninguna arista daba `VERIFIED` | Nodo aislado → `PARTIAL` | `test_isolated_evidence_is_only_partial` |
| `CAPABILITIES.json`: inventario verificable | Omitía `evidence_graph.py`, `path_policy.py` y `runtime_probe.py` | Entradas añadidas; también lo NO implementado (host no POSIX, objetivo borrado, aprobación por intención) | `--self-check` |
| `VALIDACION-v2.5.md`: "29/29", CI remoto por verificar | 36 tests; CI del PR en verde | Informe actualizado a 61 | Este documento |
| Ledger de `plantillas.md` (segmento, identidad pre/post) frente a `ledger.jsonl` | El runner no registraba segmento ni modo | Filas con `segment` y `mode`; reglas de cierre documentadas | `gobernanza-v2.5.md` §2 |
| SHA del generador v2.4 registrado en `VALIDACION-v2.4.md` | En `main` el archivo (`4206badc…`) **no** coincide con su registro (`f2faf71a…`); la rama lo repara con un salto de línea, sin documentarlo | Documentado aquí | Comparación de blobs `main` vs rama |
| "ZIP determinista" | Reproducible entre Linux py3.10 y py3.12; distinto en Windows | Limitación declarada | `README.md` |

Decidido por el titular el 2026-11-28: licencia **MIT** (`LICENSE`, incluida en
el paquete distribuido) y candidato `2.5.0-rc.2`, que sustituye a `rc.1`.

## Pendientes atendidos después de la auditoría

A petición del titular, cada punto abierto se atiende en su propio commit con
test de regresión:

| Pendiente | Tratamiento | Verificación |
|---|---|---|
| `--project` sólo miraba la raíz del repo | Recorrido acotado de workspaces anidados (hasta 4 niveles), sin bajar en dependencias ni carpetas de build; tope de 500 entradas declarado en `truncated` | `test_inventory_reports_nested_workspace_manifests` |
| macOS declarado como host soportado sin haberse ejecutado | Job de CI en matriz `ubuntu-latest` + `macos-latest` | CI real: 61/61 en `macos-26-arm64` |
| `RECOVER` no recreaba un objetivo borrado pese a haber respaldo válido | Lo recrea sólo con respaldo válido y modo registrado en el ledger; nunca se adivinan metadatos y un `WRITE` sigue sin crear archivos | `test_recover_recreates_a_deleted_target`, `test_recover_of_deleted_target_never_guesses_metadata` |
| Límite de 2 MB por archivo, fijo y sin declarar | Campo de contrato opcional `maxContentBytes`, con techo de 64 MiB para que un contrato malformado no produzca lecturas sin límite | `test_content_limit_comes_from_the_contract`, `test_content_limit_is_bounded` |
| Ledger JSONL sin autenticar: una fila editada no dejaba rastro | Cada fila encadena el SHA-256 de la anterior; reescritura o borrado interno es `BLOCKED`. Un truncamiento final requiere fijar `ledgerHead` fuera | `test_ledger_rows_are_chained`, `test_rewritten_ledger_row_is_blocked`, `test_removed_ledger_row_is_blocked` |
| La autorización cubría alcance y caducidad, no el contenido de cada paso | Campo de contrato opcional `stepApproval: "coordinator"`: cada `WRITE` exige una fila del coordinador con paso, ruta y hash exactos. Opt-in: los contratos sin el campo no cambian | `test_step_approval_binds_path_and_content`, `test_step_approval_expiry_and_untrusted_file`, `test_step_approval_is_opt_in_and_validated` |

Con esto ninguno de los puntos abiertos por la auditoría queda sin atender.

## Concurrencia entre agentes y aserciones (2026-11-29)

El titular preguntó qué hace la skill cuando varios agentes refactorizan en
paralelo y cómo trata las aserciones del código. Se respondió ejecutando el
runner publicado (`4530418`) sobre repositorios desechables, no por lectura:

| Escenario | Resultado | Lectura |
|---|---|---|
| Un worktree, 8 agentes a la vez, un contrato y un ledger | 8 `APPLIED`, ledger íntegro y encadenado | el lock del ledger serializa bien |
| Dos agentes, el mismo archivo, el mismo ledger | uno `APPLIED`, el otro `SOURCE_CONTENT_DRIFT` | sin pérdida |
| Diez worktrees cambiando el mismo archivo | 10 `APPLIED`; el conflicto aparece al integrar el segundo; ocho quedan sobre el baseline viejo | no hay detección de solape ni orden de integración |
| Un agente confirma en su worktree | su siguiente paso da `HEAD_DRIFT` | el anclaje obliga al coordinador a reanclar |
| Dos coordinadores (dos ledgers) sobre un worktree, escalonados | ambos `APPLIED` y `COMMITTED`; el cambio de uno se pierde | el lock estaba atado al ledger y no al worktree |
| «aserción» en todo el repo | cero apariciones | no tratadas en absoluto |
| `git diff A B` sobre un repo con driver `textconv` por atributos | el programa del repo se ejecuta | las jugadas «READ» de la skill no eran pasivas |
| `diff.external=false` / `GIT_EXTERNAL_DIFF=0` (blindaje del guard) | `cannot run 0`, `external diff died` | no desactivaban el diff: lo rompían |

Tratamiento, un commit por punto:

| Hallazgo | Tratamiento | Verificación |
|---|---|---|
| Lock atado al ledger | Segundo lock sobre el directorio git del worktree | `test_two_coordinators_cannot_lose_a_write`, `test_critical_section_is_bound_to_the_worktree` |
| Sin orden entre agentes que comparten ledger | Campo de intent opcional `dependsOn` (`runId/stepId`): el `WRITE` no procede hasta que esos pasos consten como `COMMITTED` | `test_step_waits_for_declared_predecessors`, `test_step_dependencies_are_validated_and_never_hold_back_recovery` |
| Sin orden de integración entre worktrees ni idea de «núcleo» | `integration_order.py`: orden, lotes sólo para ramas independientes y simulación de conflictos con `merge-tree` sin tocar el repo. La compuerta compilar → aserciones → reanclar queda en `concurrencia-y-orden.md` | `test_core_goes_first_and_independent_branches_share_a_batch`, `test_simulation_names_the_conflicting_branch_and_writes_nothing` |
| El núcleo había que declararlo como carpetas (`--core-paths`), y no había traza ni span de un cambio | Corregido a petición del titular: el kernel se deriva de los imports del baseline (`impact_graph.py`: módulos a los que llega todo punto de entrada). Por rama: criticidad, span, trazas e imports que dejaron de resolver; `unusable` cuando el cambio deja sin cargar a todos los puntos de entrada. `--core-paths` queda como complemento y `--graph` admite un analizador externo | `test_kernel_is_derived_and_a_kernel_change_goes_first`, `test_a_branch_that_breaks_a_kernel_import_leaves_the_program_unusable`, `test_impact_gives_span_and_trace` |
| El punto ciego del escaneo se ocultaba: un alias (`@/x`) no contaba y un `importlib.import_module()` ni aparecía; en un repo C# el kernel salía `UNVERIFIED` y 14 de los repos del titular son C# | Medido, no ocultado: `resolution` por categoría y `blind_spots` con archivo y línea; Python por `ast` (imports dinámicos literales se resuelven, `try/except ImportError` se marca opcional); alias de `tsconfig.json`; puente con `devcicm/code-graph` (`--code-graph` importa su graph.json de cualquier lenguaje, `--run-code-graph` lo ejecuta de forma opt-in sobre baseline y puntas) | `test_the_blind_spot_is_measured_not_hidden`, `test_typescript_path_aliases_resolve`, `test_code_graph_graph_is_imported_in_any_language`, `test_a_code_graph_json_derives_the_kernel_for_any_language` |
| Sin verificador independiente ni registro del proceso: gobernanza §4.5 exigía un verificador que no existía como papel; «traza» sólo significaba cadena de imports; pedido del titular (2026-11-29): evaluador externo sin cuello de botella, traza del runtime del agente y «cada pieza como inventario en un estante trazable» | Rol **EVALUADOR** (sólo lectura, veredicto por fase y sprint, gates en fronteras — nunca por paso; canalización de sprints, `PENDING_VERIFICATION` con plazo, profundidad por riesgo). `TRACE-LEDGER.jsonl` encadenada por hash (spans del proceso con métricas objetivas) e `INVENTARIO-PIEZAS.jsonl` (toda pieza existente con estante y ubicación, cruzada contra ledger y checkout); `scripts/process_trace.py` valida ambos | `test_a_well_formed_run_is_verified`, `test_tampering_and_removal_are_blocked`, `test_structure_errors`, `test_ledger_mismatches_are_named`, `test_the_shelf_rules_are_enforced` |
| Sin referencia y ubicación declaradas en cada operación, ni registro de problemas con su solución, ni catálogo de tipos para patrones; pedido del titular (2026-11-29): «anotar los errores, problemas que salgan y qué solución se les aplicó», clasificados para mejora continua (DMAIC, 5S, Kaizen) | Eventos `OPER` (pieza, ruta y ubicación en el momento de la operación; sin ellos `BLOCKED`) e `INCIDENT` (tipo del catálogo, problema, causa raíz y solución; cerrar sin causa es `BLOCKED`) en la traza; `--catalog` valida los tipos; el resumen cuenta por tipo y marca recurrentes. Catálogo sembrado con los incidentes reales de esta auditoría (12 tipos, cada uno con prevención vigente y ejemplo verificable) | `test_operations_declare_reference_and_location`, `test_incidents_are_annotated_classified_and_closed_with_cause`, `test_patterns_surface_in_the_summary`, `test_the_catalog_itself_is_validated`, `test_cli_checks_incident_types_against_the_catalog` |
| Autorizadas por el titular las etapas 3–5 de la estrategia contra los límites (2026-11-29), cada una con promoción gradual | **3** `BREAKS_REFERENCE`: símbolos que una rama deja de exportar mientras otro módulo los importa por nombre (candidato; el compilador confirma). **4** `gate_runner.py`: compuerta ejecutable bajo contrato (argv literal del coordinador, timeout obligatorio, locks tomados, evidencia en el ledger; nunca avanza el baseline; **no es sandbox OS**). **5** `telemetry.py`: importa spans OTel (lista blanca de atributos), aristas runtime vs estáticas y flujos dorados exactos por lote; muestreo: ausencia de span no es ausencia de dependencia | `test_a_renamed_symbol_is_a_reference_break`, `test_pass_records_a_chained_row_and_keeps_the_outputs`, `test_the_gate_is_exclusive_with_writers`, `test_cli_reports_edges_and_flows` |
| Pedido del titular (2026-11-29): onboarding en greenfield y brownfield, y memoria/estado — «creo que tenemos parcialmente esto y ver qué tenemos». Auditoría: el estado por run estaba completo y validado (contract, ledger, traza, inventario, catálogo); `RUN-STATE.json` se mencionaba en tres documentos sin esquema ni validador; greenfield estaba excluido sin modo preventivo; sin ruta de adopción | `RUN-STATE.json` definido (`teseo-run-state-v1`) y validado con cruces contra inventario (pendientes existen y no cerrados) y traza (mismo runId); checklist de rehidratación como procedimiento (§2); `references/adopcion-y-estado.md`: mapa de memoria, onboarding brownfield por capas y greenfield preventivo, tabla de decisión. SKILL.md «Cuándo NO usar» matizado: la disciplina preventiva sí aplica desde cero; el refactor puro no | `test_a_well_formed_snapshot_is_verified`, `test_pending_pieces_must_be_on_the_shelf_and_open`, `test_the_snapshot_and_the_trace_must_tell_one_tale`, `test_cli_validates_the_snapshot_with_the_inventory` |
| Jugadas «READ» que pintan parches ejecutaban drivers del repo; el blindaje del guard rompía el diff | Se retiran `diff.external=false` y `GIT_EXTERNAL_DIFF=0`; `PATCH_SAFETY` (`--no-ext-diff --no-textconv`) en todo comando que pinte parches | `test_patch_rendering_never_runs_a_repo_diff_driver` |
| Las aserciones del código no se trataban | `references/aserciones.md`: tres clases (contrato, invariante, test) y qué se puede tocar en un refactor puro; `ASSERTION_LIVENESS` como dimensión de E(P); inventario por lenguaje en `discover.py` con el flag que puede apagarlas | `test_discovery_counts_assertions_and_says_what_can_switch_them_off` |

## Candidato 2.5.1-rc.1 (2026-11-30)

- **Cambio:** añade el quinto mandato a `SKILL.md` y la referencia `references/paridad-de-modos-y-redaccion.md`, con la capacidad `MODE_PARITY_AND_REPORT_FORM` (`DOCUMENTED_PROCEDURE`).
- **Sin cambio:** protocolo `teseo-v2.5`, runner, guard y catálogo de 77 criterios (mismo SHA-256).
- **Por qué es parche:** solo añade procedimiento documentado; no altera el comportamiento de ningún script.
- **Promoción:** `2.5.1-rc.1` → revisión → aceptación explícita → `2.5.1` en un cambio posterior con revalidación. Hasta entonces la versión estable es `2.5.0`.
- **Corrección de empaquetado:** el paquete `2.5.0` no incluía `references/cataloga-problemas.json`, aunque `SKILL.md`, `plantillas.md` y `process_trace.py --catalog` lo usan. El empaquetador incluye ahora `references/*.json`, y `test_package_ships_every_reference_file` comprueba que todo archivo de `references/` viaja en el paquete.

## Hallazgos del piloto greenfield y endurecimiento (2026-12-04)

Al auditar un piloto real en modo greenfield preventivo (`RUN-MVP-001` sobre
`vaultmini`), aparecieron cinco fricciones y huecos que el validador previo
devolvía como `VERIFIED`:

| Hallazgo observado en piloto real | Tratamiento implementado | Verificación |
|---|---|---|
| `teseo_runner.py` prohibía crear archivos nuevos: 0 `WRITE` en el ledger, todo el código cayó fuera del runner | Operación opt-in `CREATE` en `teseo_runner.py` (requiere `"CREATE"` en `authorizedOperations`), directorios padres confinados (`open_or_create_parent_confined`), escritura exclusiva sin sobrescribir y `RECOVER` que elimina solo si el SHA-256 coincide; `WRITE` sigue prohibiendo archivos nuevos | `test_v25_runner.py` (tests `CREATE`, `RECOVER`, `stepApproval`, `dependsOn`, colisión y symlinks) |
| Sin CLI para escribir traza, inventario, snapshot ni espejo: el agente improvisó 4 scripts (`make_state.py`, `close_state.py`, `advance_contract.py`, `verify_mirror.py`) | Nuevo CLI oficial `scripts/teseo_state.py` (`init-run`, `event`, `record-verdict`, `upsert-piece`, `update-state`, `advance-contract`, `sync-mirror`); `process_trace.py` permanece estrictamente sólo lectura | `tests/test_v25_state.py` |
| Auto-certificación del `evaluator` en el mismo script de cierre sin detección | `teseo_state.py event` rechaza `EVAL_VERDICT` y `role=evaluator`; `record-verdict` exige archivo externo fuera de `stateDir`/worktree y fija `verdictSha256`; `process_trace.py --evaluator-dir` corrobora separación y hash (`evaluator_provenance`: `CORROBORATED_EXTERNAL` vs `SELF_DECLARED_IN_TRACE`) | `tests/test_v25_trace.py`, `tests/test_v25_state.py` |
| Fases 2–5 en inventario/`RUN-STATE` sin spans `PHASE` en la traza y piezas `STEP` sin ledger ni `OPER` devolvían `VERIFIED` | `process_trace.py` cruza fases y mutaciones (`PHASE_NOT_IN_TRACE`, `INVENTORY_PHASE_NOT_IN_TRACE`, `UNTRACED_CODE_MUTATIONS`, `CLOSED_WITH_PENDING`, `CLOSED_WITH_OPEN_SPANS`, `CLOSED_WITHOUT_EVAL_VERDICT`, `CLOSED_WITH_OPEN_PIECES`) | `tests/test_v25_trace.py` + sonda sobre `RUN-MVP-001` (`VERIFIED` → `PARTIAL`) |
| Partición Windows/WSL con espejo manual sin contrato | `teseo_state.py sync-mirror` con verificación SHA-256 y marca `authoritative: false`; flujo documentado en `references/adopcion-y-estado.md` | `tests/test_v25_state.py` |

## Candidato 2.5.1-rc.1: flujos, auditoría del SDLC y auditoría profunda (2026-12-04/05)

Cinco commits entraron sin apunte en este documento. Sus asuntos no traen
cuerpo, así que cada fila se reconstruyó del diff y de los tests de regresión,
no del mensaje de commit.

| Commit | Cambio | Verificación |
|---|---|---|
| `6368882` | `scripts/workflow_check.py`: registro multi-flujo de lógica de negocio con servicios internos y externos (`isolationPolicy` obligatoria para los externos), paridad estricta FE/BE de formularios, esquemas y tipado, compuerta de consola y red para E2E de navegador y `--check-resources` (`RESOURCE_MISSING_ASK_PERMISSION`). La alineación ISO/IEC 25010 entra como procedimiento (`references/flujos-iso-y-browser.md` y líneas rojas 27–32 de `SKILL.md`). Catálogo: tipos `FLUJO_Y_CONSOLA` y `RECURSO` | `tests/test_v25_workflows.py` (11 tests) |
| `7fadcd3` | `verify_invariants.py`: `--strict-critical` bloquea invariantes críticos `UNVERIFIED` y la comparación ordenada sólo aplica a arrays. `workflow_check.py`: la deuda técnica crítica bloquea y la evidencia de navegador se liga por SHA-256 | `tests/test_v25_adversarial.py`; `test_critical_technical_debt_blocked_and_browser_evidence_sha256_enforced` |
| `077189a` | Fase A: `contract_extract.py` (rutas, controladores y formularios leídos del código y reconciliados con el contrato), `state_snapshot.py` (snapshot, diff y restore verificados de SQLite local), `sdlc_audit.py` (artefactos de las fases 0A–5 y matriz ISO/IEC 25010), comparadores `normalized` y `schema` | `tests/test_v25_phase_a.py` (6 tests) |
| `9240362` | Fase B: `worktree_guard.py` (colisiones vivas entre worktrees y reclamos con `flock` fuera del worktree), `sandbox_check.py` y `requireSandbox` opt-in en `gate_runner.py`, `browser_capture.py` (captura con driver real y firma SHA-256) | `tests/test_v25_phase_b.py` (3 tests) |
| `f69a5e7` | Siete defectos de una auditoría profunda, uno por área; detalle en la tabla siguiente | un test de regresión por defecto |

Los siete defectos de `f69a5e7`, tal como los fijan sus tests:

| Área | Defecto | Corrección | Test |
|---|---|---|---|
| `contract_extract` | no componía el prefijo de `APIRouter` ni extraía un `fetch` con template literal | ruta `/api/v1/users` y método `DELETE` extraídos | `test_extracts_router_prefix_and_js_template_literal_fetch` |
| `state_snapshot` | vistas e índices quedaban fuera del diff de esquema | al borrar una vista responde `OBJECT_DROPPED:view:v_kv` | `test_sqlite_without_rowid_and_index_view_drift_detected` |
| `verify_invariants` (`schema`) | una colección del mismo esquema fallaba por su longitud | la longitud no importa; el tipo de cada elemento sí | `test_normalized_and_schema_comparators` |
| `sdlc_audit` | un `RUN-CONTRACT.json` inválido pasaba por mera existencia | `INVALID_RUN_CONTRACT_JSON` y `RUN_CONTRACT_NOT_OBJECT` bloquean la fase 0E–0G; un inventario o un snapshot bloqueados bloquean la fase 4 | `test_sdlc_audit_verified_and_blocked_on_missing_or_prod_env` |
| `sandbox_check` | siete variantes inseguras pasaban como sandbox | `--cap-add`, `seccomp=unconfined`, `--mount` o `-v` desde `/`, `bwrap --bind / /`, `firejail` sin `--net=none` y `unshare` sin `-n` responden `BLOCKED` | `test_valid_and_unsafe_sandbox_wrappers_and_gate_opt_in` |
| `worktree_guard` | un `--baseline` inexistente tragaba el error | `INVALID_BASELINE_REF:<ref>` | `test_live_collision_detection_and_flock_claims_outside_worktree` |
| `workflow_check` | un paso de API sin método o ruta pasaba, y también un `allowedConsolePatterns` demasiado ancho | `API_STEP_MISSING_METHOD_OR_PATH` y `OVERBROAD_ALLOWED_CONSOLE_PATTERN` | `test_api_step_requires_method_path_and_blocks_overbroad_console_pattern` |

## Verificación de completitud de la fuente y contexto de campo (2026-12-05)

El titular pidió revisar la fuente, actualizarla y comprobar que no faltara
contexto. El informe sigue la forma de `references/paridad-de-modos-y-redaccion.md` §6.

**Alcance:** rama `feat/teseo-v2.5.1` en `f69a5e7` antes del cambio y en el
commit que cierra este informe después; el paquete `dist/`, la skill instalada
en `~/.claude/skills/refactor-codebase` y el plan
`VISION-TESEO-Y-PLAN-ETAPAS-3-5.md`. Quedaron fuera `main` y la release `2.5.0`.

**Hallazgos:**

| # | Hallazgo | Familia | Estado | Tratamiento |
|---|---|---|---|---|
| H1 | El plan de etapas 3–5 seguía diciendo «ejecución pendiente» aunque `22739dc` lo implementó, y su aceptación no tenía evidencia registrada | DOCUMENTACION | cerrado | estado por etapa en el plan; la aceptación de la Etapa 3 es ahora `tests/test_v25_skill_self.py` |
| H2 | Cinco commits del 2026-12-04/05 no tenían apunte en este documento | DOCUMENTACION | cerrado | sección anterior |
| H3 | No existía registro de validación del candidato; el último era de 2.5.0 con 172 tests | REGISTRO | cerrado | `docs/VALIDACION-v2.5.1.md`, con cifras medidas |
| H4 | El README instalaba desde `feat/teseo-v2.5` (la estable) estando en la rama del candidato | DOCUMENTACION | cerrado | clonación por rama: candidato y estable |
| H5 | Dos secciones «6» en `adopcion-y-estado.md` | DOCUMENTACION | cerrado | numeración 1–9 |
| H6 | La partición Windows/WSL no documentaba el preflight medido, qué corre en cada lado ni el riesgo de construir comandos entre shells | ENTORNO | cerrado | `adopcion-y-estado.md` §6.1–6.3; catálogo: tipo `COMANDO` y ejemplos en `ENTORNO` |
| H7 | Un proyecto nativo de Windows cuyo oráculo sólo corre en Windows quedaba en `BLOCKED` sin salida definida | PROCESO | cerrado como procedimiento | `adopcion-y-estado.md` §6.4–6.5: vía particionada y modo `CUSTODIA_GIT_AUTORIZADA` (`DOCUMENTED_PROCEDURE`) |
| H8 | El «Flujo Windows + WSL» estaba intercalado en el párrafo de cierre del onboarding greenfield | DOCUMENTACION | cerrado | movido al §6 con su texto intacto |
| H9 | Fuera del clon, el paquete instalado no pasa su propia verificación: `version_audit.py --self-check` responde `METADATA_UNREADABLE:FileNotFoundError` y fallan cuatro tests de `test_version_audit`, porque el paquete no incluye `README.md` ni el empaquetador | HERRAMIENTA | **abierto** (preexistente) | registrado aquí y en `docs/VALIDACION-v2.5.1.md`; remediación propuesta abajo, sin corregir en estos cambios |

**Evidencia:**

- Integridad antes del cambio: `MANIFEST.sha256` con 74 entradas y 0
  discrepancias contra `dist/` y contra la fuente; `version_audit.py
  --self-check` respondió `PASS`; fuente, `dist/` y skill instalada resultaron
  idénticas en los 75 ficheros del paquete.
- Suite: 250 tests; Windows nativo 150 PASS y 100 omitidos con motivo; WSL 249
  PASS y 1 omitido con motivo (`docs/VALIDACION-v2.5.1.md`).
- Referencias: 72 rutas citadas y 0 rotas.
- Sondas de la partición: tabla en `docs/VALIDACION-v2.5.1.md`.
- Incidente real de esta sesión: una sonda lanzada con interpolación creó tres
  ficheros vacíos en la raíz del repositorio que se estaba auditando. Se
  identificaron por hora de creación y contenido, se eliminaron y el árbol
  volvió a estar limpio. Es el ejemplo del tipo `COMANDO` del catálogo.

**Riesgos y remediación:**

- Abierto (H9, preexistente): en `~/.claude/skills/refactor-codebase`,
  `version_audit.py --self-check` responde `FAIL` y fallan
  `test_self_consistency`, `test_detects_changed_declared_version`,
  `test_package_ships_every_reference_file` y
  `test_self_check_verifies_guard_protocols_by_behaviour`. Los cuatro necesitan
  `README.md` o `crear_skill_refactor_v2.5.py`, que no viajan en el paquete; la
  skill instalada antes de estos cambios fallaba en los mismos cuatro.
  Remediación propuesta, en un changeset aparte: omitir esos cuatro tests con
  motivo cuando falta el repositorio y hacer que `--self-check` declare su
  alcance fuera del clon en lugar de fallar.
- Abierto: escalones (b) y (c) de la vía particionada y del modo autorizado.
  Remediación: primer uso real en un worktree desechable con el titular.
- Abierto: del plan de etapas 3–5 no consta evidencia documentada de los tres
  escalones de despliegue de la Etapa 4 ni del volcado real de spans de la
  Etapa 5. Remediación: ejecutarlos y registrarlos, o darlos por no cumplidos.
- Sin verificar: `gate_runner.py` con un argv de Windows bajo interop
  registrado; reanclaje del contrato sin interop; `CREATE` sobre `/mnt/c` en
  este host.
- Abierto: no se ejecutaron contenedor, macOS ni CI. Remediación: al publicar
  la rama.
