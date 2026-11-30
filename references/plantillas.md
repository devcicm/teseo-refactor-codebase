# Plantillas de entregables (v2.3)

El idioma sigue al usuario. No omitir secciones aplicables; `NO_APLICA` y
`UNVERIFIED` son estados válidos. Los artefactos de Fase 0 preceden al plan.

---

## ESTADO-INICIAL.md

# Estado inicial — <proyecto>
- Commit/tree: <hash>
- Comando/launcher real: <...>
- Contexto de ejecución relevante: <...>
- Fecha: <...>

| Flujo crítico | Smoke test | Resultado | Salud | Evidencia |
|---|---|---|---|---|
| <flujo> | <pasos> | <observado> | GREEN/YELLOW/RED | <log/test> |

## Fallos preexistentes
<remisión a INCIDENTE-PREEXISTENTE.md si aplica>

---

## ARQUITECTURA-AS-IS.md

# Arquitectura AS-IS — <proyecto>
Incluye sólo los diagramas aplicables de `references/diagramas.md` y tabla E1..En.
Como mínimo: contexto, bootstrap y los pipelines/flows/workflows críticos. Añade
persistencia, integraciones o dispositivos sólo si existen. Marca `[INFERRED]` y
`[? UNVERIFIED]`.

---

## ENTORNO-OPERACIONAL.md

| Dimensión E(P) activa | Por qué aplica | Baseline | Comparador | Probe | Evidencia |
|---|---|---|---|---|---|
| <EXECUTION_SUBSTRATE/...> | <dependencia real> | <valor> | <regla> | <read-only> | <E#> |

### Dimensiones evaluadas pero no activas
| Dimensión | Estado | Evidencia |
|---|---|---|
| <tipo> | NO_APLICA/UNVERIFIED | <...> |

---

## FUENTES-TECNICAS.md

| Componente/identidad | Fuente primaria | Consultada | Hecho verificado | Decisión |
|---|---|---|---|---|
| | | | | |

---

## INCIDENTE-PREEXISTENTE.md

# Incidente — <flujo>
- Síntoma exacto:
- Primera reproducción:
- Salud: RED/YELLOW
- Último estado conocido funcional:
- Último nodo sano / primer nodo fallido:

| Hipótesis | Nodo/capa | Evidencia + | Evidencia - | Prueba | Resultado |
|---|---|---|---|---|---|
| | | | | | |

- Causa: ROOT_CAUSE_CONFIRMED / LIKELY / UNRESOLVED
- Fix separado requerido: sí/no
- Criterio para volver a Fase 1: <smoke test verde>

---

## AUDITORIA.md

# Auditoría de refactor — <proyecto>
- Stack detectado: <...>
- Alcance: <...>
- Git: <limpio/sucio/ausente>
- Salud baseline: <GREEN/YELLOW/RED>
- Golden master: <generado/bloqueado>
- E(P) activo: <hash/resumen>
- AS-IS: <completo/pendiente>

| Dominio | 🔴 | 🟠 | 🟡 | ⚪ | Total |
|---|---|---|---|---|---|
| Núcleo | | | | | |
| DRY | | | | | |
| Frontend | | | | | |
| Backend | | | | | |
| ALG | | | | | |
| RES | | | | | |
| OBJ | | | | | |

### Hallazgos confirmados
| # | Criterio | Ubicación | Evidencia | Estado | Clase | Sev | Riesgo | Diagrama/nodo |
|---|---|---|---|---|---|---|---|---|
| 1 | <ID> | <archivo:línea> | <...> | CONFIRMED | PURE_REFACTOR | | | <E#> |

### Candidatos
| # | Criterio | Ubicación | Duda/evidencia faltante |
|---|---|---|---|

### Zonas limpias
<...>

---

## PLAN-REFACTOR.md

### Precondiciones
- git limpio: <sí/no>
- baseline GREEN para flujos tocados: <sí/no>
- golden master: <sí/no>
- AS-IS + E(P) activo congelados: <sí/no>
- si alguna es no: NO ejecutar ese paso.

| Paso | P | Criterio(s) | Clase | Archivos | Nodo AS-IS | Verificación | E esperado | Rollback |
|---|---|---|---|---|---|---|---|---|
| 1 | P1 | <IDs> | PURE_REFACTOR | | | exact/... | sin drift | <...> |

---

## CHANGELOG-REFACTOR.md

| Paso | Criterio | Cambio | Antes→Después | C(P) | Q(P) | E(P) | Custodia |
|---|---|---|---|---|---|---|---|
| 1 | <ID> | | | ✅ | ✅ | ✅ sin drift | <commit/tree hash> |

---

## BUGS-DETECTADOS.md

| # | Ubicación | Descripción | Urgencia | Evidencia | Por qué no se arregló aquí |
|---|---|---|---|---|---|

---

## ARQUITECTURA-AS-BUILT.md

Repetir diagramas AS-IS aplicables con misma nomenclatura y agregar:

| Nodo/arista | AS-IS | AS-BUILT | Motivo | Contrato externo cambió |
|---|---|---|---|---|
| | | | | NO para PURE_REFACTOR |

---

## REPORTE-REFACTOR.md

# Reporte — <proyecto>

### Ocurrencias
| Criterio | Antes | Después |
|---|---|---|

### Paridad
| Contrato | Comparador | Baseline | Actual | Resultado |
|---|---|---|---|---|

### Sobre operacional
| Dimensión E(P) activa | Baseline | Final | Drift | Resultado |
|---|---|---|---|---|

### Recursos
| Recurso | Regla | Baseline | Final | Resultado |
|---|---|---|---|---|

### Arquitectura
- AS-IS: <archivo>
- AS-BUILT: <archivo>
- Delta: <resumen>

### Incidentes/bugs/deprecaciones/fuera de alcance
<...>

---

## Extensión v2.4 — Git Power / Custodia (sin eliminar plantillas anteriores)

### GIT-CUSTODIA.md

| Paso | Jugada Git | Pregunta | baseline OID | pre OID | post OID | worktree | rama | segmento | evidencia | verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| | A/B/C/D/E/F/G | | | | | | | | | VERIFIED/PARTIAL/BLOCKED |

- Identidad de root/gitDir/gitCommonDir validada:
- Estado staged/unstaged/untracked/ignored relevante:
- Drift E(P) detectado o descartado:
- Recursos externos aislados o limitaciones:
- Última operación aceptada por el coordinador:
- Siguiente operación autorizada (si existe):

### MATRIZ-SEGMENTOS.md

| Segmento | Capacidad | Workflow | Contrato | Módulos/archivos | Relaciones | Evidencia top-down | Evidencia bottom-up | Incertidumbre |
|---|---|---|---|---|---|---|---|---|

### PLAN DE JUGADAS

| Hipótesis | Jugada | Comandos READ | Operaciones mutantes | Aislamiento | Prueba falsable | Permiso | Salida |
|---|---|---|---|---|---|---|---|

### RUN-CONTRACT.json / RUN-STATE.json / TRACE-LEDGER.jsonl

El contrato persistido y su ledger están **fuera del worktree editable** y
bajo administración del ejecutor confiable. Rehidratar y verificar Git tras
resumen de contexto, cambio de segmento, reinicio o anomalía.

Campos obligatorios del ledger: runId, segmento, objetivo, operación,
identidad pre/post, rutas cambiadas, evidencia, prueba, autorización y
resultado; nunca guardar secretos ni diffs íntegros indiscriminadamente.

---

## Extensión v2.5 — Evaluación externa, traza del proceso e inventario

Esquema, estados y reglas en `references/evaluacion-y-observabilidad.md`;
validación con `scripts/process_trace.py`.

### TRACE-LEDGER.jsonl (una línea por evento, encadenada por hash)

```json
{"ts":"2026-11-29T10:00:00+00:00","traceId":"RUN-7","spanId":"RUN-7","event":"RUN_START","span":"RUN","role":"coordinator","hash":"..."}
{"ts":"2026-11-29T10:00:05+00:00","traceId":"RUN-7","spanId":"FASE-4","parent":"RUN-7","event":"SPAN_START","span":"PHASE","role":"coordinator","prev":"...","hash":"..."}
{"ts":"2026-11-29T10:12:00+00:00","traceId":"RUN-7","spanId":"GATE-L2","parent":"SPRINT-2","event":"GATE_RESULT","role":"coordinator","refs":{"gate":"compile","result":"PASS"},"prev":"...","hash":"..."}
{"ts":"2026-11-29T10:20:00+00:00","traceId":"RUN-7","spanId":"EVAL-FASE-4","event":"EVAL_VERDICT","role":"evaluator","refs":{"verdict":"VERIFIED","phase":"4","informe":"EVALUACION-FASE-4.md"},"prev":"...","hash":"..."}
{"ts":"2026-11-29T10:14:00+00:00","traceId":"RUN-7","spanId":"STEP-7","event":"OPER","role":"executor","refs":{"op":"edited","pieceId":"STEP-7","path":"docs/ARQUITECTURA-AS-BUILT.md","location":{"kind":"path","ref":"docs/ARQUITECTURA-AS-BUILT.md"}},"prev":"...","hash":"..."}
{"ts":"2026-11-29T10:16:00+00:00","traceId":"RUN-7","spanId":"STEP-7","event":"INCIDENT","role":"executor","refs":{"type":"PARIDAD","problem":"run.sh acabó en 0600","cause":"el temporal no heredaba el modo","solution":"fchmod al modo del reemplazado","status":"CLOSED","pieceId":"STEP-7"},"prev":"...","hash":"..."}

### INCIDENTARIOS (catálogo: references/cataloga-problemas.json)

| Tipo | Incidentes | Recurrente | Prevención vigente | Mejora propuesta |
|---|---|---|---|---|
| PARIDAD | 2 | sí | modo/dueño conservados; exact estricto | \<changeset verificado\> |
| ENTORNO | 1 | no | encoding explícito; .gitattributes LF | — |

Retrospectiva del sprint: revisar `incidents.by_type` y `recurring_types` del
resumen; cada mejora entra pequeña y verificada (Kaizen), y un tipo cerrado sin
causa raíz no cuenta como cerrado (DMAIC).

### RUN-STATE.json (snapshot de rehidratación — esquema en adopcion-y-estado.md §2)

```json
{"version": "teseo-run-state-v1", "runId": "RUN-7", "phase": "4", "status": "EXECUTING",
 "baselineCommit": "<OID>", "lastVerifiedCommit": "<OID>", "worktree": "/worktrees/RUN-7",
 "updatedAt": "2026-11-29T10:00:00+00:00",
 "pending": [{"pieceId": "STEP-9", "why": "espera veredicto del evaluador"}],
 "verdictDueAt": "2026-12-01T00:00:00+00:00"}
```

Validación y cruces: `process_trace.py --run-state ... --inventory ... --trace ...`.
Rehidratar: snapshot → validación → `git_guard inspect` → continuar o `BLOCKED`
+ `INCIDENT` tipo `PROCESO`.
```

### INVENTARIO-PIEZAS.jsonl

| pieceId | kind | state | phase | location | evidence |
|---|---|---|---|---|---|
| FE-15#1 | FINDING | CONFIRMED | 2 | doc: HALLAZGOS.md#fe15 | src/app.js:42 |
| STEP-7 | STEP | APPLIED | 4 | ledger: 2 | ledger:2, parity PASS |
| B-2 | BATCH | INTEGRATED | 4 | commit: \<OID\> | gate PASS, veredicto VERIFIED |
| before-\<hex32\> | BACKUP | CONSUMED | 4 | backup: before-\<hex32\> | RECOVER en ledger:9 |

Regla del estante: planificar sin estante vale; existir sin estante, no.

### EVALUACION-FASE.md (veredicto del evaluador, en SU directorio)

| Verificación re-derivada | Resultado | Referencia |
|---|---|---|
| Cadena del ledger y de la traza | OK / \<motivo\> | process_trace --ledger |
| Respaldo vs expectedBefore (SHA-256) | OK / \<motivo\> | ledger:N |
| Paridad del lote re-derivable | OK / \<motivo\> | evidence: \<id\> |
| Inventario consistente con el ledger | OK / \<motivo\> | INVENTARIO-PIEZAS |

**Veredicto:** VERIFIED / PARTIAL (brechas → piezas pendientes en el
inventario) / BLOCKED (la fase se congela). `verdictDueAt` vencido sin
veredicto → la fase queda `PENDING_VERIFICATION`: el baseline no avanza, el
trabajo nuevo puede continuar.
