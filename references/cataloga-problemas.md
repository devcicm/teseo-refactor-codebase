# Catálogo de problemas y mejora continua (DMAIC, 5S, Kaizen)

Cada incidente del refactor se anota en la traza como `INCIDENT`, clasificado
por un tipo de este catálogo (`references/cataloga-problemas.json`). El
propósito es el que pide la disciplina: encontrar patrones comunes, aplicar la
solución una vez y **no repetir el error** — convirtiendo cada fallo en una
regla que el siguiente run no puede saltarse.

## 1. El ciclo de un incidente

```
  problema -----[INCIDENT en la traza]----->  tipo del catalogo
     |                                          |
  causa raiz (5 porques)                 Medir: conteo por tipo
     |                                          |
  solucion aplicada                Analizar: recurrencia?
     |                                    /        \
  prevencion escrita                  no          si
     |                                 |            |
  status: CLOSED            Control: evaluador   Mejorar: prevencion
  (evidencia en la traza)   vigila recurrencia   nueva -> criterio/gate/compuerta
                                                 en su propio changeset
```

Estados en la traza: `OPEN` (sólo problema), `MITIGATED` (solución aplicada),
`CLOSED` (solución + causa raíz), `PREVENTED` (causa + solución + prevención
escrita como regla). El validador lo obliga: cerrar sin causa o mitigar sin
solución es `BLOCKED`, no una buena intención.

## 2. DMAIC aplicado al proceso de refactor

Un incidente es un **defecto del proceso**, no del programa (los defectos del
programa van a `BUGS-DETECTADOS.md`). Por tipo de defecto:

| Fase | Qué hace quién |
|---|---|
| **Definir** | Ejecutor: `INCIDENT` en la traza con tipo, problema y pieza afectada |
| **Medir** | `process_trace.py --catalog ...`: incidentes por tipo, tipos recurrentes, abiertos |
| **Analizar** | Retrospectiva del sprint (evaluador + ejecutores): causa raíz con 5 porqués; separar síntoma de causa |
| **Mejorar** | La prevención entra como regla — criterio nuevo o guarda, campo de contrato, chequeo del evaluador — en su propio changeset verificado |
| **Controlar** | El evaluador contrasta recurrencia en el siguiente sprint; `recurring_types` del resumen es la lista vigilada |

No se calcula sigma formal: el run no tiene el volumen para eso y fingirlo
sería falsa precisión. Lo que se adopta es la disciplina — medir, causa raíz,
prevenir, controlar — y la regla de oro: **una mejora sin verificación es otra
opinión**.

## 3. Las 5S en este protocolo

| S | En Teseo | Dónde ya vive |
|---|---|---|
| 1 Clasificar | Deprecar antes que borrar; pieza `RETIRED` con referencia a su sucesor | Línea roja 6, inventario |
| 2 Ordenar | El estante: toda pieza existente con ubicación ubicable por su ID | `INVENTARIO-PIEZAS.jsonl` |
| 3 Limpiar | Sin residuos: respaldos consumidos, worktrees retirados, sin archivos sueltos fuera del inventario | Fase 4, postflight |
| 4 Estandarizar | Este catálogo, las plantillas, los comparadores y las fases | `criterios.md`, `plantillas.md` |
| 5 Disciplina | El evaluador audita cada sprint; `process_trace.py` valida en cada cierre | `EVALUACION-FASE.md` |

## 4. Kaizen: la mejora pequeña y verificada

Al cierre de cada sprint, la retrospectiva revisa `incidents.by_type` y
`recurring_types`:

1. Un tipo recurrente es una señal: su prevención actual no basta.
2. La mejora se propone **pequeña** (un chequeo, un campo, una guarda) y entra
   por la puerta del catálogo de criterios: las 5 preguntas (ID, detección,
   refactor, severidad, riesgo, excepciones) y la prueba de admisión — si dos
   revisores aplicándola llegan a resultados distintos, todavía es opinión.
3. La mejora viaja en su propio changeset verificado: es un eslabón más de la
   cadena P₀ → P₁ → …; el run que la produce no se autoaprueba.
4. El tipo se actualiza en `cataloga-problemas.json` (prevención más fuerte, o
   nuevo tipo si ninguno encaja). Añadir un tipo exige: señales típicas
   objetivas y una prevención que se pueda comprobar.

## 5. Referencia y ubicación en cada operación

Toda operación sobre archivos — creación, edición, modificación — se anota en
la traza como `OPER` **en el momento de hacerse**, con la pieza a la que
sirve y dónde vive el archivo:

```json
{"ts":"...", "traceId":"RUN-7", "spanId":"STEP-7", "event":"OPER", "role":"executor",
 "refs":{"op":"edited", "pieceId":"STEP-7", "path":"docs/ARQUITECTURA-AS-BUILT.md",
         "location":{"kind":"path","ref":"docs/ARQUITECTURA-AS-BUILT.md"}}}
```

El validador lo obliga: `OPER` sin pieza, sin ruta o con ubicación mal formada
es `BLOCKED`. Las mutaciones de código además quedan en el ledger de
mutaciones (`PREPARED`/`COMMITTED`); la traza las enlaza, no las duplica.

## 6. Límites

- El catálogo clasifica defectos del **proceso**; los del **programa** son bugs
  con su propio registro.
- Los conteos salen de lo registrado: un incidente no anotado no existe para
  el ciclo — por eso `OPER` e `INCIDENT` son obligatorios y validados.
- Añadir tipos sin la prueba de admisión convierte el catálogo en una lista de
  opiniones; el evaluador debe rechazar tipos que no la cumplan.
- La recurrencia cero no demuestra calidad: puede faltar registro, no problemas.
