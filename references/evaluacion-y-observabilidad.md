# Evaluación externa, traza del proceso e inventario (v2.5)

Corrobora lo que la gobernanza ya exigía: "un test o evidence graph generado
por el mismo ejecutor no certifica por sí mismo su integridad; un verificador
independiente debe validar las capturas" (`gobernanza-v2.5.md` §4.5). Este
anexo define ese verificador, el registro del proceso y el inventario de
piezas. `scripts/process_trace.py` valida los dos últimos; el primero es un
papel, no un ejecutor.

## 1. Tres papeles, tres directorios

| Papel | Qué hace | Escribe en |
|---|---|---|
| **Coordinador** | Emite `RUN-CONTRACT.json`, reancla el commit verificado, avanza fases | su propio `stateDir` |
| **Ejecutores** (agentes) | Refactorizan en worktrees autorizados, escriben vía runner, registran spans | el worktree y el ledger de mutaciones |
| **EVALUADOR** | Corrobora cada fase y sprint contra la evidencia; emite veredicto | **su propio** directorio de control |

Separación de deberes: quien ejecuta no certifica; quien autoriza no valida;
quien valida no escribe en el worktree ni en el ledger de los ejecutores. El
EVALUADOR es **sólo lectura** sobre el refactor: puede correr en paralelo sin
tocar ningún lock de la ruta de escritura. Si puede escribir en el `stateDir`
de los ejecutores, la separación es ficticia — la misma frontera del runner
(principales OS distintos) aplica aquí.

## 2. Cómo no ser cuello de botella

El evaluador no aprueba pasos. La seguridad por paso ya la imponen los
contratos (locks del ledger y del worktree, hashes previos/posteriores,
alcance, caducidad): un paso mal hecho queda `BLOCKED` sin que nadie lo mire.
Lo que se gatea es la **transición de fase** y la **integración al baseline
verificado**. De ahí salen cinco mecánicas:

1. **Compuertas en fronteras de fase y sprint**, nunca por paso ni por cambio.
2. **Canalización:** mientras el evaluador audita el sprint N, los ejecutores
   trabajan el sprint N+1 en sus worktrees. Lo único que espera el veredicto es
   la integración al baseline — que ya era una compuerta. El peor caso de un
   veredicto rojo tardío es rehacer un lote, no quedarse ocioso.
3. **Consumo por eventos, no por llamadas:** el evaluador lee la traza y los
   ledgers anexados; ningún ejecutor bloquea en una respuesta.
4. **Veredicto con plazo y estado explícito:** el contrato fija
   `verdictDueAt`. Vencido sin veredicto, la fase queda
   `PENDING_VERIFICATION`: el baseline verificado no avanza y el trabajo nuevo
   puede continuar. Nunca se avanza sin veredicto (no degradar en silencio) y
   nunca se congela todo el run.
5. **Profundidad por riesgo:** re-derivación completa para cambios `KERNEL`,
   `BREAKS_IMPORT` y lotes rojos; muestreo para `LOCAL`/`ISOLATED`. La
   superficie del sprint decide cuánto tarda la auditoría.

## 3. Qué corrobora (re-derivación, no confianza)

**Por paso:** la cadena del ledger está íntegra (`process_trace.py --ledger`,
`LEDGER_TAMPERED`/`CHAIN_BROKEN`), los hashes prev/post coinciden, el objetivo
estuvo dentro del alcance, el respaldo existe y su SHA-256 es el
`expectedBefore`, no hubo edición del golden master.

**Por sprint y fase:** las compuertas corrieron y con qué resultado, los
hallazgos `CONFIRMED` tienen evidencia re-derivable, el plan sólo contiene
`CONFIRMED ∧ PURE_REFACTOR`, la atribución del lote rojo, el delta honesto del
AS-BUILT, y que el inventario y la traza cuentan la misma historia que el
ledger (nada aplicado fuera del registro).

El veredicto se emite contra **evidencia re-derivada**: el evaluador recomputa
cadenas y hashes, corre los validadores de sólo lectura (`process_trace.py`,
`evidence_graph.py`, `verify_invariants.py`, `git_guard.py inspect`,
`version_audit.py`) y contrasta el inventory con el ledger. No vuelve a
ejecutar la compuerta ni el proyecto: eso es de la compuerta, no de la
auditoría.

## 4. El veredicto

`EVALUACION-FASE.md` (plantilla en `plantillas.md`): fase, veredicto
`VERIFIED` / `PARTIAL` / `BLOCKED`, verificaciones re-derivadas con su
resultado, brechas y referencias (ledger, traza, commits). Vive en el
directorio del evaluador; el coordinador lo incorpora **por referencia**, sin
fusionarlo.

- `VERIFIED` → la fase avanza; el commit verificado se reancla.
- `PARTIAL` → avanza sólo con las brechas registradas como piezas pendientes en
  el inventario (con estante cuando existan).
- `BLOCKED` → la fase se congela hasta resolver; el baseline no se mueve.

## 5. Traza y span del proceso

**Traza:** el registro del proceso — todo lo que hizo cada agente durante el
runtime de la tarea, desde que empezó a trabajar hasta el veredicto final.
**Span:** un segmento acotado de esa traza, con sus métricas. Una tarea = una
traza; su `traceId` es el `runId` del contrato. `TRACE-LEDGER.jsonl` vive junto
al ledger de mutaciones, en el directorio de control, y se encadena por hash
con el mismo formato (`row_digest` compartido): una línea reescrita o quitada
se detecta igual que en el ledger.

```json
{"ts": "...", "traceId": "RUN-7", "spanId": "RUN-7", "event": "RUN_START", "span": "RUN", "role": "coordinator", "hash": "..."}
{"ts": "...", "traceId": "RUN-7", "spanId": "SPRINT-2", "parent": "FASE-4", "event": "SPAN_START", "span": "SPRINT", "role": "coordinator", "prev": "...", "hash": "..."}
{"ts": "...", "traceId": "RUN-7", "spanId": "STEP-7", "parent": "SPRINT-2", "event": "SPAN_END", "role": "executor", "metrics": {"files": 1, "parity": 1}, "prev": "...", "hash": "..."}
{"ts": "...", "traceId": "RUN-7", "spanId": "EVAL-FASE-4", "event": "EVAL_VERDICT", "role": "evaluator", "refs": {"verdict": "VERIFIED", "phase": "4"}, "prev": "...", "hash": "..."}
```

- Eventos: `RUN_START`, `SPAN_START`, `SPAN_END`, `GATE_RESULT`,
  `EVAL_VERDICT`, `REHYDRATE`, `INCIDENT`, `OPER`. Tipos de span: `RUN`,
  `PHASE`, `SPRINT`, `STEP`, `GATE`, `EVAL`.
- Roles: `executor`, `coordinator`, `evaluator`. Un veredicto firmado por un
  `executor` es `VERDICT_NOT_INDEPENDENT`: ése es justamente el hallazgo que
  el papel existe para evitar. Para impedir auto-certificaciones desde un mismo
  script, `teseo_state.py event` rechaza `EVAL_VERDICT` y `role=evaluator`; los
  veredictos se registran vía `teseo_state.py record-verdict` enlazando
  `verdictFile` y `verdictSha256` a un archivo externo en el directorio del
  evaluador. Al validar con `process_trace.py --evaluator-dir <dir>`, se
  verifica separación de directorios, permisos y SHA-256 (`evaluator_provenance`:
  `CORROBORATED_EXTERNAL` frente a `SELF_DECLARED_IN_TRACE`).
- **Toda operación sobre archivos — creación, edición, modificación — se
  declara como `OPER` en el momento de hacerse**, con la pieza a la que
  sirve, la ruta y la ubicación bien formada. Sin pieza o sin estante es
  `BLOCKED`: ninguna operación sin referencia. Las mutaciones de código
  además quedan en el ledger; la traza las enlaza por línea, no las duplica.
- **Los problemas se anotan como `INCIDENT`**: tipo del catálogo, problema,
  causa raíz y solución aplicada, con estado (`OPEN`, `MITIGATED`, `CLOSED`,
  `PREVENTED`). Cerrar sin causa o mitigar sin solución es `BLOCKED`. El
  resumen cuenta por tipo y marca los tipos recurrentes — la materia prima de
  la mejora continua (DMAIC, 5S, Kaizen):
  `references/cataloga-problemas.md`.
- Dos registros, una verdad: `ledger.jsonl` es la fuente de verdad de las
  **mutaciones de archivos**; la traza registra el **proceso** y referencia el
  ledger por número de línea (ubicable). Nunca duplicar la mutación en la
  traza: enlazarla.
- Métricas de span: sólo objetivas y respaldadas — duraciones, resultados de
  paridad y compuertas, archivos tocados, deriva detectada. El costo del agente
  (tokens) lo ve el harness, no Teseo; registrar lo que no se midió sería
  fingir evidencia.

## 6. SDLC: orden, control y colocación

Las fases de la skill ya son el ciclo de vida; el sprint es el lote de la Fase
4. "Definición de hecho" por fase: entregable + veredicto del evaluador.

| Fase Teseo | Etapa SDLC | Entregable (hecho = esto + veredicto) |
|---|---|---|
| 0A–0E | Descubrimiento y diseño | ESTADO-INICIAL, ARQUITECTURA-AS-IS, ENTORNO-OPERACIONAL, segmentación |
| 0F–0G | Preparación y control | RUN-CONTRACT, worktrees, plan de jugadas |
| 1–2 | Análisis | golden master, hallazgos clasificados |
| 3 | Planificación | plan (sólo `CONFIRMED ∧ PURE_REFACTOR`) |
| 4 (sprints) | Implementación y verificación | lotes aplicados con compuerta y veredicto por sprint |
| 5 | Cierre | AS-BUILT, reporte, inventario final; sin veredicto `VERIFIED` de la última fase no hay candidato de release |

Orden y control: ninguna pieza entra a un estado posterior sin la evidencia del
anterior (aplicado exige `PREPARED`+`COMMITTED`; verificado exige veredicto;
retirado exige referencia a su sucesor — deprecar antes que borrar).

## 7. El estante: inventario de piezas

`INVENTARIO-PIEZAS.jsonl`: cada pieza del refactor con su estado y su
**ubicación** — el estante trazable y ubicable. Reglas:

- Toda pieza puede planificarse sin estante; **toda pieza que existe debe estar
  en uno** (`APPLIED`, `VERIFIED`, `RECOVERED`, `INTEGRATED`, `RED`,
  `CONSUMED`, `MERGED`, `RETIRED`, `FINAL`, `HELD`, `ACTIVE`, `CONFIRMED` exigen
  `location`).
- Toda pieza en estante es ubicable: `pieceId` → commit, línea del ledger,
  nombre del respaldo, ruta o ancla de documento. La ubicación mal formada es
  `BLOCKED`, no una advertencia.
- Todo estado que afirma que algo pasó exige `evidence` (`CONFIRMED`,
  `APPLIED`, `VERIFIED`, …).

Tipos: `FINDING`, `SEGMENT`, `STEP`, `BATCH`, `BACKUP`, `WORKTREE`, `ARTIFACT`,
`DOC`. Estados por tipo en `process_trace.py` (`STATES`). Ubicaciones:
`commit` (OID), `ledger` (línea, cruzada contra `ledger.jsonl`: la línea debe
existir, su `op` debe corresponder al estado y su `stepId` a la pieza),
`backup` (`before-<hex32>`), `path` (ruta relativa del checkout), `worktree`,
`doc` (ancla).

```bash
python scripts/process_trace.py --trace TRACE-LEDGER.jsonl \
  --inventory INVENTARIO-PIEZAS.jsonl \
  --ledger /control/ledger.jsonl --root <worktree> \
  --run-state RUN-STATE.json \
  --evaluator-dir /control-evaluador \
  --catalog references/cataloga-problemas.json
```

Además de la cadena y el estante, el validador cruza `RUN-STATE.json`,
`INVENTARIO-PIEZAS.jsonl` y `TRACE-LEDGER.jsonl`: un cierre (`CLOSED`) con
pendientes (`CLOSED_WITH_PENDING`), spans abiertos (`CLOSED_WITH_OPEN_SPANS`) o
sin `EVAL_VERDICT` (`CLOSED_WITHOUT_EVAL_VERDICT`) es `BLOCKED`; fases
declaradas en el snapshot o inventario que nunca abrieron span `PHASE` en la
traza (`PHASE_NOT_IN_TRACE`, `INVENTORY_PHASE_NOT_IN_TRACE`), piezas abiertas al
cerrar (`CLOSED_WITH_OPEN_PIECES`) o piezas `STEP` sin ledger ni eventos `OPER`
(`UNTRACED_CODE_MUTATIONS`) degradan el resultado a `PARTIAL`.

Salida: `VERIFIED` / `PARTIAL` / `BLOCKED` por parte, con problemas
`<línea>:<motivo>`. El evaluador lo corre al cierre de cada sprint; el
coordinador, antes de reanclar.

## 8. Límites

- El evaluador corrobora lo **registrado**: lo que nadie anotó no puede
  verificarlo; una traza con huecos sale `PARTIAL`, no `VERIFIED`.
- La traza del proceso no es telemetría del programa bajo refactor: si un
  cambio rompe un flujo que ninguna compuerta ejercita, ni el evaluador ni la
  traza lo ven. Eso es de la compuerta y de la paridad.
- Sin re-derivación no hay veredicto: confiar en el resumen del ejecutor es el
  defecto exacto que este papel existe para evitar.
- Los locks siguen siendo locales: evaluador y ejecutores en máquinas distintas
  necesitan que el coordinador publique los artefactos (ledger, traza,
  veredictos) en un lugar común que él administra.
- La cadena de la traza detecta reescritura y borrado internos; un truncamiento
  por el final se avisa (`TORN_TAIL_IGNORED`) y se excluye. Fijar el
  `ledgerHead` de la traza fuera de ella, igual que en el ledger de mutaciones.
