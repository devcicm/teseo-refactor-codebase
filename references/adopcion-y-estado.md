# Adopción del protocolo y mapa de memoria y estado

Cómo empieza un proyecto con Teseo, qué memoria queda de cada run, y cómo se
rehidrata el trabajo tras perder el contexto. Primero lo que existe, después
el cómo.

## 1. Mapa de memoria y estado

| Artefacto | Qué guarda | Vida | Validación |
|---|---|---|---|
| `RUN-CONTRACT.json` | autorización: alcance, caducidad, identidad anclada, `gate`, `stepApproval` | por run | `load_contract` al cargar |
| `ledger.jsonl` | mutaciones de archivos y compuertas, encadenado por hash | por run | `read_ledger` (detecta reescritura y borrado) |
| `TRACE-LEDGER.jsonl` | proceso: spans de fase/sprint/paso/gate/veredicto, `OPER`, `INCIDENT` | por run | `process_trace.py --trace` |
| `INVENTARIO-PIEZAS.jsonl` | el estante: cada pieza con estado, fase y ubicación | por run | `process_trace.py --inventory` |
| `RUN-STATE.json` | el "¿dónde estoy ahora?": fase, sprint, estado, commits congelados, pendientes | por run | `process_trace.py --run-state` |
| `EVALUACION-FASE.md` | veredicto del evaluador por fase | por run, referenciado en la traza | el evaluador re-deriva |
| `cataloga-problemas.json` | tipos de incidente y su prevención | **entre runs** | `process_trace.py --catalog` |
| `criterios.md` | el método: 77 criterios | entre runs | SHA en `VERSION.json` |

Dos niveles de memoria. La **del run** (contract, ledger, traza, inventario,
snapshot) vive en el directorio de control y se valida al rehidratar. La
**del proyecto** (catálogo, criterios) sobrevive a los runs: un incidente
cerrado en el run 7 previene en el run 23 — ésa es la mejora continua, no una
intención.

## 2. RUN-STATE.json: el snapshot de rehidratación

Lo primero que se lee al volver a un run — tras compactación, reinicio o
cambio de agente. Es la foto pequeña; la verdad completa sigue en la traza,
el ledger y el inventario:

```json
{"version": "teseo-run-state-v1", "runId": "RUN-7", "phase": "4",
 "status": "EXECUTING", "baselineCommit": "<OID>", "lastVerifiedCommit": "<OID>",
 "worktree": "/worktrees/RUN-7", "updatedAt": "2026-11-29T10:00:00+00:00",
 "pending": [{"pieceId": "STEP-9", "why": "espera veredicto del evaluador"}]}
```

`status`: `PLANNING`, `EXECUTING`, `PENDING_VERIFICATION` (con `verdictDueAt`
o aviso), `BLOCKED`, `CLOSED`. `process_trace.py --run-state` valida el
esquema y cruza contra el inventario (toda pieza pendiente existe en el
estante, y ninguna está ya cerrada — una pendiente sobre una pieza `VERIFIED`
es una foto vieja) y contra la traza (mismo `runId`: la foto y la historia
cuentan lo mismo).

### Checklist de rehidratación (línea roja 17, hecha procedimiento)

1. `RUN-STATE.json` — ¿dónde se quedó: fase, sprint, pendientes.
2. `process_trace.py --trace ... --inventory ... --ledger ... --run-state ...`
   — cadenas íntegras, estante consistente, snapshot cuadrado con ambos.
3. `git_guard.py inspect --repo <worktree>` — identidad real: worktree, rama,
   HEAD contra lo anclado en el contrato.
4. Todo cuadra → continuar por `nextAction` del snapshot. No cuadra →
   `BLOCKED` + `INCIDENT` tipo `PROCESO`; nunca reconstruir de memoria
   conversacional.

## 3. Onboarding brownfield: orden gradual, sin big bang

El protocolo completo aplica (fases 0A–5). La adopción se hace por capas, y
cada capa es útil por sí sola:

1. **Primera sustitución acotada**: `RUN-CONTRACT` + runner. Ya hay locks,
   hashes, alcance y recuperación. El day-one mínimo.
2. **Derivar el kernel**: `impact_graph.py` sobre el baseline — sabes qué
   tablones soportan el casco antes de tocar nada.
3. **Estantería**: `TRACE-LEDGER` + `INVENTARIO-PIEZAS` + `process_trace.py`
   en cada cierre. La primera vez que pierdes el contexto y rehidratas en
   minutos, la capa se paga sola.
4. **EVALUADOR por sprint**: veredicto al cierre; la auditoría no frena el
   trabajo (canalización).
5. **Compuerta ejecutable**: `gate_runner` cuando haya build/tests
   declarables por el coordinador.
6. **Telemetría**: cuando el servicio emita spans con `code.*`.
7. **Catálogo + retrospectiva**: desde el primer incidente; la memoria entre
   runs empieza ahí.

## 4. Onboarding greenfield: el modo preventivo

Un proyecto desde cero no tiene P que preservar: el refactor puro no aplica y
la arqueología (0B) no tiene nada que excavar. Pero **la disciplina sí
aplica desde el primer commit**, y su valor es preventivo: el barco se construye
con contratos y evidencia, de modo que la primera refactorización futura no
necesite adivinar tablones.

| Herramienta | En greenfield |
|---|---|
| `RUN-CONTRACT` + runner | sí, desde la primera edición acotada |
| `gate_runner` | **desde el día 1**: la compuerta es CI, no remedio |
| `TRACE-LEDGER` + inventario | el estante crece con el código |
| catálogo + EVALUADOR | desde el primer sprint |
| `impact_graph` | el kernel se deriva desde el día 1 y crece con el código |
| fases 0B (arqueología) | **no aplica**; su equivalente preventivo es documentar C(P) a medida que nace |
| paridad | no hay baseline previo; el golden master nace con el código y se congela por flujo desde el inicio |

Cuándo se vuelve protocolo completo: en la **primera necesidad de refactor**.
La ventaja del modo preventivo es exactamente ésa: C(P) quedó documentado en
el camino, el kernel está derivado, y las fases 0B/0C de un brownfield se
sustituyen por lo que ya estaba escrito.

## 5. ¿Cuándo y cómo? Decisión rápida

| Situación | Modo | Primer paso |
|---|---|---|
| Existe código, hay que refactorizar | brownfield completo | fases 0A–0G con kernel derivado; primera sustitución con contrato |
| Existe código, sólo se va a editar con disciplina | brownfield, capas 1–3 | contrato + runner + estante |
| Proyecto nuevo | greenfield preventivo | `gate` como CI día 1; estante y traza desde el primer commit |
| Proyecto nuevo que anticipa refactors fuertes | greenfield preventivo + kernel | añadir `impact_graph` al pipeline desde el inicio |
| Retomar un run dormido | cualquiera | checklist de rehidratación (§2) |
| Varios agentes | ambos + concurrencia | contrato por worktree; orden con `integration_order` |

## 6. Límites

- `RUN-STATE.json` es una foto escrita por el coordinador, no una verdad
  autoejecutada: sin los cruces de validación es sólo una afirmación.
- El modo preventivo no refactoriza: si el proyecto ya necesita un refactor
  estructural, pasa a brownfield completo — prevenir no es remediar.
- La memoria entre runs depende del catálogo y los criterios versionados en el
  repo: si alguien los edita sin changeset verificado, `version_audit` lo
  marca y el evaluador lo reporta.
- En múltiples máquinas, el directorio de control lo publica el coordinador en
  un lugar común; nada de esto coordina hosts por sí solo.
