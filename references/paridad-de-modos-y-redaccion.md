# Paridad de modos, oráculo degradado y redacción del reporte (v2.5.1)

Este documento recoge lecciones de una auditoría real de un toolkit con CLI y
servidor MCP. Son **procedimiento documentado** (`DOCUMENTED_PROCEDURE`): no
añaden criterios al catálogo de 77 ni cambian el comportamiento del runner o
del guard. Complementan `paridad.md` (comparadores), `plantillas.md`
(entregables) y `cataloga-problemas.md` (incidentes).

Cada lección dice qué se observó, qué regla sale de ello y en qué fase se aplica.

## 1. Paridad de modos y canales

**Observado:** dos herramientas tenían un modo secundario que no cumplía el
contrato del modo principal.

- La simulación de impacto de un comando de mover respondía `ok` a un
  movimiento que la operación real rechazaba por una regla de nombres.
- El modo de archivo suelto de un validador de diagramas imprimía
  «Validación exitosa: 0 diagramas» y salía con código 0 sobre un archivo roto.

En los dos casos los tests del modo principal pasaban. El defecto estaba en
el modo que nadie había congelado.

**Regla:** un mismo contrato rige todos los modos y canales de una operación.

- Son modos: ensayo (`--dry-run`), impacto (`--impact`), archivo suelto
  (`--path`) frente a todo el árbol, lote frente a unidad, y modo interactivo
  frente a no interactivo.
- Son canales: CLI, API, servidor MCP o RPC, UI, cola de eventos.
- El modo secundario puede hacer menos (no escribir), pero no puede **aceptar
  lo que el modo real rechaza** ni dar éxito sin haber comprobado nada.

**Aplicación:**

- **Fase 1:** el golden master tiene una fila por cada pareja de modo y canal
  que exponga la operación, no solo por el modo principal. Una entrada que el
  modo real rechaza se congela también como caso del ensayo, que debe
  rechazarla con el mismo código de error.
- **Fase 2:** una divergencia entre modos es un hallazgo de contrato (`C(P)`),
  no de estilo. Se clasifica en el catálogo de incidentes como familia de
  paridad de modos.
- **Fase 4:** si el refactor extrae la validación a una función compartida,
  los dos modos deben llamarla; un test por modo lo fija.

## 2. Oráculo degradado

**Observado:** un validador de diagramas dependía de un oráculo externo que
no venía en el paquete distribuido. Sin él caía a una heurística que no
detectaba el error, y respondía `ok: true` con `total_errors: 0` y
`bloques_comprobados: 0`.

**Regla:** «éxito con cero elementos comprobados» no es éxito.

- Si el oráculo falta o no alcanzó ningún elemento, el resultado es
  `UNVERIFIED` o `PARTIAL`, con la causa (`ORACLE_UNAVAILABLE`, recuento
  comprobado frente a recuento encontrado).
- Cuando el oráculo real está presente, prevalece sobre la heurística en los
  casos que cubre. La heurística solo amplía cobertura donde el oráculo no
  llega; nunca lo contradice.
- Una heurística nueva se prueba contra un corpus de entradas válidas reales
  para medir falsos positivos antes de darla por buena. Cada forma válida que
  aparezca rechazada se añade al test de no-falsos-positivos.

**Aplicación:**

- **Fase 0D:** la presencia del oráculo es una dimensión de `E(P)`. Si el
  entorno de distribución no lo trae, se anota.
- **Fase 1:** el golden master registra cuántos elementos comprobó cada
  ejecución, no solo el veredicto. Un baseline con «0 comprobados» no sirve
  para congelar `C(P)`.
- **Fase 5:** la cobertura `VERIFIED` declara qué oráculo la sostuvo.

## 3. Comprobar antes de «corregir» una divergencia

**Observado:** dos divergencias entre CLI y MCP parecían defectos y no lo eran.

- Una búsqueda sin índice fallaba por CLI y respondía por MCP. El servidor
  fijaba a propósito una variable de búsqueda en vivo, documentada y cubierta
  por un test.
- Dos comandos de diagnóstico no daban JSON por stdout. El contrato manda el
  error por stderr, también documentado y cubierto por un test. El fallo
  estaba en el script de auditoría, que solo leía stdout.

**Regla:** antes de cambiar código por una divergencia, busca si es un
contrato documentado y fijado por un test.

1. Busca la variable, flag o canal en la documentación del entorno y en los
   tests.
2. Si existe y un test la fija, el defecto está en el observador (el script
   de auditoría, el comparador, el arnés), no en el sistema. Se corrige el
   observador y se registra el descarte con su evidencia.
3. Si no existe, es un hallazgo `CANDIDATE` hasta reproducirlo.

Cambiar el sistema para que coincida con un observador equivocado es romper
`C(P)`: viola la Línea roja de no actualizar el golden master para hacer
verde el cambio, vista desde el otro lado.

## 4. Alcance de la verificación

**Observado:** una herramienta que elige los tests por el diff escaló en
silencio a la suite completa porque el cambio tocaba el núcleo. La ejecución
consumió el tiempo que el dueño del proyecto había pedido no gastar.

**Regla:** la verificación se dimensiona al paso.

- Mientras se itera: los tests del módulo tocado, el test nuevo de regresión
  y las compuertas rápidas.
- La batería completa se corre al cerrar el lote o cuando el dueño lo pide,
  y se declara en el plan como compuerta de integración.
- Antes de lanzar una herramienta que selecciona el alcance, inspecciona su
  plan sin ejecutarlo. Si escala a la suite completa, no la lances por defecto:
  elige los tests acotados y deja la suite como compuerta pendiente.
- El reporte dice qué se verificó con alcance acotado y qué queda para la
  compuerta de integración. `VERIFIED` siempre lleva su alcance.

## 5. Ejecución solo sobre copias

**Regla:** las pruebas que ejecutan el sistema sobre datos reales (onboarding,
migraciones, barridos de auditoría) corren sobre una **copia** o un sandbox,
nunca sobre el original.

- Copia sin remoto, para que ningún push accidental alcance el original.
- Se anota la ruta de la copia y su origen en el reporte.
- Las correcciones van al código fuente del sistema bajo refactor, con su
  test, no a la copia.

## 6. Redacción del reporte y de las notas

**Observado:** las notas de auditoría que pasaban la puntuación de calidad
(1.0) seguían siendo cortas y ambiguas: frases sin sujeto, «se corrigió» sin
decir qué, hallazgos sin reproducción. La puntuación medía campos presentes,
no forma ni riqueza.

**Regla:** todo entregable de auditoría o reporte (`AUDITORIA.md`,
`REPORTE-REFACTOR.md`, `BUGS-DETECTADOS.md`, `INCIDENTE-PREEXISTENTE.md`)
cumple esta forma.

**Secciones:**

1. **Alcance:** qué artefacto (versión, commit, build), qué canales y modos,
   qué universo de datos, qué quedó fuera y por qué, y el criterio de éxito.
2. **Hallazgos:** una tabla con identificador, descripción breve, familia y
   estado, y debajo el detalle de cada uno.
3. **Evidencia:** rutas, tests, comandos y cifras que cualquiera puede
   re-derivar.
4. **Riesgos y remediación:** lo que queda abierto, lo no verificado y la
   propuesta para cada cosa.

**Marcadores epistémicos.** Cada afirmación lleva el suyo:

- **Observado:** lo que se vio ejecutando o leyendo, con su fuente.
- **Inferencia:** lo que se deduce de lo observado, con el razonamiento.
- **Propuesta:** lo que se recomienda hacer.
- **Decisión:** lo que se decidió y quién lo decidió.
- **Sin verificar / Desconocido:** lo que no se comprobó. Se dice, no se omite.

**Contenido de cada hallazgo:**

- reproducción mínima (entrada, comando, salida observada frente a esperada);
- causa raíz, con archivo y función;
- corrección aplicada, o motivo del descarte;
- test de regresión que lo fija;
- riesgo residual.

**Estilo:**

- Frases completas con sujeto y verbo. Nada de notas telegráficas.
- Cifras concretas en lugar de «varios» o «muchos».
- Un término por concepto en todo el documento.
- Listas cuando hay tres o más elementos paralelos; tablas cuando se comparan
  atributos.
- Una puntuación de calidad automática no sustituye la revisión de forma: se
  lee el documento antes de darlo por cerrado.
