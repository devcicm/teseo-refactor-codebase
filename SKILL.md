---
name: refactor-codebase
description: >
  Audita y refactoriza proyectos en cualquier lenguaje o paradigma
  preservando el comportamiento observable (equivalencia semántica).
  Usar cuando el usuario pida refactorizar, limpiar, reestructurar,
  deconstruir, deduplicar (DRY), optimizar complejidad (Big O) o mejorar
  el manejo de recursos e instanciación de código existente. Aplica el
  protocolo del barco de Teseo: reemplazo incremental verificable,
  pieza por pieza, sin perder la identidad funcional. Entrega auditoría
  trazable, arquitectura AS-IS/AS-BUILT, plan priorizado, refactor incremental
  verificado y reporte antes/después. NO usar para features, bug fixes,
  migraciones de stack, upgrades de dependencias ni cambios deliberados de
  contrato; se clasifican y documentan, pero no se ejecutan como refactor puro.
---

# Refactorización de codebase (protocolo de Teseo) — v2.5.1

## Identidad de version, propósito y release

La fuente canónica del release es `VERSION.json` (`2.5.1`, versión estable
publicada); el esquema de protocolo del runner es
`teseo-v2.5` y es **independiente** de la versión de la distribución.
Los 77 criterios se custodian por SHA-256 y cuenta, no por una promesa de
77 transformadores automáticos. `CAPABILITIES.json` es el inventario
verificable de lo implementado, probado, documental y pendiente.

Antes de refactorizar, reconcilia el **propósito declarado y comprobado**
del proyecto, su versionado efectivo y la compatibilidad de cada dimensión
activa E(P). Si la versión real es incierta, NO afirmar equivalencia total.
Ver `references/versionado-y-proposito.md` y `scripts/version_audit.py`.

## Principio rector

Refactorizar es cambiar la estructura sin cambiar el contrato funcional
observable. La skill modela tres dimensiones sin asumir ninguna tecnología:

- **C(P)**: contrato funcional observable: outputs, errores, orden visible,
  protocolos, efectos externos y cualquier propiedad no funcional contratada.
- **Q(P)**: calidad interna/no funcional no contratada: fugas, memoria accidental,
  trabajo redundante, complejidad y otras propiedades mejorables sin cambiar C.
- **E(P)**: sobre operacional realmente necesario para ejecutar P. Se descubre
  por evidencia del proyecto y puede incluir sustrato de ejecución/toolchain,
  resolución de dependencias, artefactos de build, configuración, sistema
  operativo/filesystem, estado persistente, servicios externos o dispositivos.
  **Una dimensión sólo entra en E(P) si hay evidencia de que el sistema depende
  de ella. No existe una lista tecnológica obligatoria.**

Refactor puro T exige **C(T(P), E₀) = C(P, E₀)**, **Q(T(P)) no peor que Q(P)**
y **E₁ = E₀** para las dimensiones activas durante el changeset. Una mejora de Q
está permitida; una variación deliberada de E es ENVIRONMENT_CHANGE/MIGRATION y
se aísla. No atribuyas al refactor una falla hasta descartar drift de las
precondiciones operacionales que el propio discovery demostró relevantes.

El código existente, aunque sea malo, ES la especificación. Los workarounds
raros suelen proteger casos que todavía no conoces.

Antes de tocar código responde: **¿cómo sé que sigue siendo el mismo barco?**
El barco de Teseo se mantiene mientras su contrato con el puerto se cumple. Si
no puedes verificarlo, tu siguiente tarea es construir el modo de verificarlo,
no editar código.

## Segundo mandato: deconstruir antes de construir

No es mover código: es entenderlo. Ninguna pieza se reemplaza hasta saber qué
entra, qué sale, qué asume, qué efectos causa y qué consumidor se rompe si
cambia. Una pieza mal leída produce un reemplazo elegante que falla en producción.

## Tercer mandato: una máquina del tiempo bajo custodia

Git ofrece historia y comparación de **código versionado**, no telemetría de ejecución
ni versiones automáticas de estado externo. Investiga cambios mediante una baraja de
operaciones de Git **combinadas según preguntas verificables**, no por comandos
aleatorios. Preserva siempre el worktree original, crea un worktree de refactor
separado y guarda evidencias por segmento, contrato y commit. Nunca asumas que
un hash, un commit o un diff prueban paridad funcional por sí solos.

Antes de una escritura resuelve intención, objetivo, ruta, rama, commit, segmento,
permisos, aislamiento de efectos externos y estado de contexto. Las escrituras
requieren un `RUN-CONTRACT.json` confiable, verificación de identidad pre/post y
un runner capaz de imponer restricciones reales. Las instrucciones Markdown o
un preflight opcional **no son un sandbox**. Ver `references/git-maquina-tiempo.md`,
`references/gobernanza-ejecucion.md` y `references/jugadas-git.md`.

## Cuarto mandato v2.5: evidencia y ejecución mínima verificable

La v2.5 añade `references/gobernanza-v2.5.md` y herramientas ejecutables
acotadas. La gobernanza real no nace de escribir reglas: antes de cada cambio
se verifica identidad Git, ámbito de archivo, autorización con caducidad,
preimagen y postimagen. Se emplea `scripts/path_policy.py` para detectar
symlinks/rutas fuera de alcance; `scripts/teseo_runner.py` permite reemplazo
atómico/recuperación de archivos existentes (`WRITE`) y creación exclusiva
opt-in de archivos nuevos (`CREATE`, cuando el contrato la autoriza
explícitamente) bajo contrato confiable externo; `scripts/teseo_state.py`
gestiona la escritura validada de traza, inventario, snapshot, avance de
contrato y espejo sin scripts ad-hoc. Cuando el entorno no permita enforcement
verificable, **BLOCKED**: no habilitar escrituras directas como atajo. Única
excepción: el modo `CUSTODIA_GIT_AUTORIZADA` de `references/adopcion-y-estado.md`
§6.5, que sólo abre el titular por escrito, declara las garantías no provistas y
cuyo veredicto no pasa de `PARTIAL`.

Fuera de un host POSIX (Linux, macOS, WSL) el runner y el guard responden
`BLOCKED` (`UNSUPPORTED_PLATFORM`, `TRUSTED_GIT_UNAVAILABLE`), no degradan. El
descubrimiento (`discover.py`, `environment_probe.py`) sí funciona y declara en
`confinement`/`limitations` que lee con comprobaciones de ruta, más débiles; la
traza y el inventario también se registran y validan fuera de POSIX
(`teseo_state.py`, `process_trace.py`) con `confinement: PATH_CHECKS`. Con un
proyecto nativo de Windows mide primero el preflight de
`references/adopcion-y-estado.md` §6: qué corre en cada lado y si la compuerta
puede lanzar el oráculo del proyecto.

La inspección pasiva no debe ejecutar ejecutables encontrados en `PATH`, hooks,
fsmonitor, filtros o scripts del proyecto. El guard neutraliza los filtros que el
repo configure; `runtime_probe.py` sólo lanza `node` si se pide con `--node`. El
conjunto de invariantes se
verifica por contratos explícitos mediante `scripts/verify_invariants.py`;
`VERIFIED` es específico al alcance, no equivalencia absoluta. Los vínculos
de `scripts/evidence_graph.py` requieren fuente/hash, pero no prueban causalidad.

**No confundir el alcance implementado:** la primitiva v2.5 cubre archivos
regulares existentes (`WRITE`), creación opt-in exclusiva (`CREATE`) y su
recuperación en POSIX. No provee transacciones multiarchivo, aislamiento de
todos los procesos, recuperación de efectos externos ni coordinación
distribuida. Los demás flujos siguen sujetos a aprobación,
simulación/aislamiento y resultado `PARTIAL` o `BLOCKED`.

## Quinto mandato v2.5.1: paridad de modos, oráculo degradado y redacción

Lecciones de auditorías reales (procedimiento en
`references/paridad-de-modos-y-redaccion.md`, acompañado en este candidato por
el soporte opt-in `CREATE`, `scripts/teseo_state.py` y el endurecimiento de
traza y compuerta para greenfield). Detalle y ejemplos en
`references/paridad-de-modos-y-redaccion.md`.

- **Paridad de modos y canales:** un mismo contrato rige el modo real y sus
  modos secundarios (`--dry-run`, `--impact`, archivo suelto, lote) y todos sus
  canales (CLI, API, MCP, UI). Un ensayo no puede aceptar lo que el modo real
  rechaza. El golden master congela cada pareja de modo y canal.
- **Oráculo degradado:** «éxito con cero elementos comprobados» es
  `UNVERIFIED`, no `VERIFIED`. Sin oráculo se declara `ORACLE_UNAVAILABLE`; con
  él, prevalece sobre la heurística.
- **Comprobar antes de corregir:** una divergencia que está documentada y
  fijada por un test es contrato. Se corrige el observador (script de
  auditoría, comparador), no el sistema.
- **Alcance de la verificación:** tests acotados al paso mientras se itera;
  la batería completa al cerrar el lote o cuando el dueño lo pida. Inspecciona
  el plan de las herramientas que eligen tests antes de lanzarlas, porque
  pueden escalar en silencio a la suite completa.
- **Solo sobre copias:** onboarding, migraciones y barridos que ejecutan el
  sistema corren sobre una copia sin remoto o un sandbox, nunca sobre el original.
- **Redacción:** los entregables de auditoría y reporte tienen Alcance,
  Hallazgos, Evidencia y Riesgos y remediación; cada afirmación lleva su
  marcador (Observado, Inferencia, Propuesta, Decisión, Sin verificar); cada
  hallazgo trae reproducción, causa, corrección, test y riesgo residual. Una
  puntuación de calidad automática no mide forma ni riqueza.

## Líneas rojas (no negociables)

1. **No reescribir desde cero.** Se transforma incrementalmente. Un proyecto
   paralelo "mejor" es otro barco, no un refactor.
2. **No mezclar objetivos.** Bugs detectados van a BUGS-DETECTADOS.md y NO se
   arreglan en el refactor. Features nuevas: fuera de alcance.
3. **Contratos públicos solo cambian con compatibilidad explícita.** APIs,
   eventos, formatos, claves persistidas, protocolos y exports consumidos.
4. **Sin red de seguridad no se toca código.** Git limpio + baseline/golden
   master verificable para el flujo afectado.
5. **Pasos atómicos.** Un criterio o grupo mecánico cohesivo por verificación.
6. **Deprecar antes que borrar.**
7. **No actualizar dependencias** en el mismo changeset del refactor.
8. **DRY hasta el nivel de conocimiento, no de texto.** Ver fundamentos.md.
9. **Optimizar complejidad sólo preservando semántica.** Orden, laziness,
   timeouts, límites y concurrencia pueden volver observable la estructura.
10. **Recursos: no-regresión.** Lo interno puede mejorar pero no degradarse;
    lo contratado pertenece a C(P) y exige paridad.
11. **Congela E(P), no una lista prefabricada.** Identifica primero qué
    dimensiones operacionales son realmente dependencias del sistema y congela
    únicamente ésas. Un cambio deliberado de una dimensión activa va separado.
12. **Un sistema roto no produce un golden master sano.** Un flujo crítico que
    falla antes del refactor se trata como incidente preexistente.
13. **Diagramas antes de cambios.** Ningún cambio empieza sin arquitectura
    AS-IS basada en evidencia y diagramas ASCII de pipelines/flows/workflows
    aplicables. Una flecha `[? UNVERIFIED]` es mejor que una inventada.
14. **Compatibilidad se investiga, no se supone.** Si una decisión depende de
    una versión, protocolo, formato, engine, herramienta o integración concreta,
    consulta la fuente primaria correspondiente. Si no puede verificarse,
    registra UNVERIFIED y bloquea cambios de alto riesgo que dependan de ello.
15. **Los ejemplos no son requisitos.** Toda tecnología concreta documentada en
    anexos sólo ilustra cómo implementar el protocolo. Nunca actives un gate por
    el ejemplo: actívalo exclusivamente por evidencia del proyecto.

16. **Identidad antes de escribir:** worktree, git-dir propio, git-common-dir,
    HEAD, rama esperada y target path dentro del alcance. Si difieren, BLOCKED.
17. **No confiar en la memoria conversacional:** rehidratar contrato de ejecución
    externo y ledger después de reanudación, compactación o cambio de segmento.
18. **Git no guarda todo:** detectar staged/unstaged/untracked/ignored relevantes,
    submódulos y efectos fuera de Git; jamás inventar un baseline limpio.
19. **Worktree no aísla servicios:** aislar procesos, datos y efectos según E(P).
20. **No ejecutar operaciones destructivas automáticamente:** reset --hard,
    clean, rebase, push --force, reemplazo de refs, borrado de worktrees, etc.
21. **Las cartas Git son medios, no objetivos:** todo diagnóstico requiere
    hipótesis, prueba falsable, evidencia e incertidumbre explícita.
22. **Repositorio limpio antes de refactorizar:** antes de abrir el refactor,
    el árbol debe pasar `git_guard.py inspect --repo <worktree> --require-clean`
    sin cambios pendientes ni archivos sin rastrear (`REPO_NOT_CLEAN` → `BLOCKED`).
23. **Configuración, origen de base de datos, variables de entorno y arranque verificados:**
    entender qué pide el repositorio (`.env.example`, config, BD/migraciones) y
    correr `environment_probe.py --check-safe-env` **antes y después del refactor**
    (sin exponer secretos). Jamás ejecutar contra entornos o bases de datos de
    producción/remotas sin aislamiento (`BLOCKED_PRODUCTION_OR_REMOTE_TARGET`).
    Al terminar el refactor, comprobar que las configuraciones siguen cumpliendo
    y verificar el **arranque mínimo** buscando primero en el código/repo si
    existe una fuente local de datos o semilla; si falta configuración requerida
    (`INCOMPLETE_CONFIG_ASK_OWNER`) o hay ambigüedad de arranque, **preguntar
    al titular qué hacer** antes de asumir o inventar credenciales/entornos.
24. **Contratos productor ↔ consumidor y contenido web real (nunca "200 porque sí"):**
    antes y después del refactor verificar de lado a lado con `scripts/contract_check.py`
    la cadena completa (*frontend/formulario → payload → endpoint → controlador/lógica
    → persistencia BD → API `200` y confirmación*). En navegación web, una
    petición `GET` debe devolver `200`, el contenido HTML referente al HTML
    original y recursos referenciados válidos sin errores `400`/`500` al consumir
    en frontend.
25. **Manifiesto obligatorio de piezas en desuso (`UNUSED`):** todo archivo que
    quede sin uso tras un refactor debe registrarse en `INVENTARIO-PIEZAS.jsonl`
    (`kind: "UNUSED"`) declarando `what` (qué es), `purpose` (para qué sirve),
    `usedFor` (para qué se utilizó), `whyObsolete` (por qué quedó desactualizado)
    y `action` (`ELIMINAR`, `CONSERVAR` o `ARCHIVAR`).
26. **Máquinas de estados estrictas y presupuesto de contexto:** respetar las
    transiciones válidas en `RUN-STATE`, inventario y spans (un run `CLOSED` es
    terminal; `RECOVERED` exige nuevo `stepId`), y rehidratar con
    `teseo_state.py brief --max-bytes` para nunca desbordar el presupuesto de
    contexto cargando trazas o logs completos.
27. **Paridad estricta FE ↔ BE de formularios, esquemas y tipado:** los campos,
    esquemas (`formSchema`, `requestSchema`, `responseSchema`, `consumerExpectedFields`),
    tipado estricto (`boolean != integer`, `float != integer`), configuraciones y
    variables de entorno deben coincidir en ambos lados sin campos no declarados
    ni divergencias de tipo (`scripts/workflow_check.py`).
28. **Catálogo obligatorio de servicios internos y externos:** todo servicio
    (API/servidor interno o externo) que participe en un flujo debe declararse
    explícitamente en `services[]` (cero servicios fantasma). Todo servicio
    `external` exige `isolationPolicy` (mock/sandbox/stub) y no se invoca en
    vivo sin autorización explícita.
29. **Declaración explícita de permitido, prohibido y deuda técnica:** declarar
    en `governance` qué está permitido (`permitted[]`), qué está prohibido
    (`prohibited[]`) y qué deuda técnica conocida queda registrada
    (`technicalDebt[]` con `id`, `area`, `description`, `impact`, `mitigationPlan`).
30. **Verificación agéntica `browser-use` E2E y captura obligatoria de errores de consola:**
    en flujos interactivos web (`requiresBrowserE2E: true`), validar con
    navegador real (jamás sustituir por `curl`) activando captura de consola y
    red (`consoleCaptureEnabled: true`, `networkCaptureEnabled: true`). Cualquier
    error de consola (`consoleErrors`), excepción de página (`pageErrors`),
    petición fallida (`4xx`/`5xx`) o aserción DOM rota bloquea (`BLOCKED`) hasta
    corregirse.
31. **Compuerta de recursos faltantes (`RESOURCE_MISSING_ASK_PERMISSION`):**
    si falta una herramienta, runtime, librería o recurso necesario (p. ej.
    `browser-use`, Playwright, navegador, fixture o variable requerida), detener
    la ejecución, declararlo explícitamente y **pedir permiso al dueño** para
    obtenerlo/instalarlo o para que el dueño lo provea. Prohibido auto-instalar
    en silencio o fingir `VERIFIED`.
32. **Registro multi-flujo de lógica de negocio y alineación ISO/IEC 25010:**
    registrar y reproducir todos los flujos de negocio del sistema/workspace
    (`workflows[]` con precondiciones, aislamiento entre flujos y estado final
    esperado) y alinear operativamente todo el ciclo de vida (Fases 0A–5,
    greenfield y brownfield) con las características de calidad de **ISO/IEC 25010**
    (Mantenibilidad: Modularidad, Reusabilidad, Analizabilidad, Modificabilidad,
    Testabilidad; más Adecuación Funcional, Fiabilidad, Compatibilidad y Seguridad),
    sin afirmar certificación ISO acreditada. Ver `references/flujos-iso-y-browser.md`.
33. **Correlación de pruebas por grafo y ejecución acotada:** toda prueba debe
    estar mapeada en un grafo (`scripts/test_map.py`, esquema `teseo-test-graph-v1`)
    con su dominio (`frontend`, `backend`, `service`, `integration`, `e2e`),
    componente, `serviceId` y archivos cubiertos (`covers[]`). Prohibido
    construir y ejecutar toda la suite a ciegas en cada paso: seleccionar
    únicamente el subconjunto correlacionado al cambio (`test_map.py select`) y
    reportar como `UNVERIFIED`/`PARTIAL` cualquier archivo modificado sin prueba
    correlacionada.

## Clasificación obligatoria del cambio (v2.3)

- **PURE_REFACTOR**: C(P) idéntico; Q igual o mejor. Puede ejecutarse aquí.
- **COMPATIBLE_EVOLUTION**: agrega/moderniza manteniendo contrato anterior con
  compatibilidad explícita. Se documenta y requiere alcance autorizado.
- **FIX**: corrige comportamiento defectuoso observable. Fuera del changeset.
- **FEATURE**: agrega capacidad nueva. Fuera de alcance.
- **MIGRATION**: cambia stack, protocolo o contrato deliberadamente. Fuera.
- **ENVIRONMENT_CHANGE**: cambia una dimensión activa de E(P). Se investiga y
  documenta, pero se ejecuta aislado del refactor.

**Gate:** ante duda entre PURE_REFACTOR y otra clase, NO ejecutar. Registrar como
candidato hasta obtener evidencia suficiente.

## Workflow

### Fase 0A — Discovery estructural
Detecta lenguajes, paradigmas, frameworks, tamaño, tests, git, manifests,
entrypoints y fronteras externas. En repos medianos/grandes crea un Candidate
Map; no recorras ciegamente 77 criterios × todos los archivos. Usa
`scripts/discover.py` y `references/detectores.md` como apoyo.

### Fase 0B — Arqueología operativa obligatoria
Antes de auditar para cambiar, reconstruye cómo funciona HOY el sistema.
Produce como mínimo:

- `ESTADO-INICIAL.md`: qué funciona/falla, comandos reales, smoke tests y
  GREEN/YELLOW/RED por flujo crítico.
- `ARQUITECTURA-AS-IS.md`: componentes y diagramas ASCII basados en evidencia.
- `ENTORNO-OPERACIONAL.md`: fingerprint E(P) **derivado del proyecto**, con sólo
  las dimensiones activas demostradas.
- `FUENTES-TECNICAS.md`: fuentes primarias consultadas cuando una afirmación de
  compatibilidad dependa de tecnología/versionado concreto.

**Diagramas ASCII obligatorios cuando apliquen** (`references/diagramas.md`):
1. Contexto/componentes y fronteras.
2. Bootstrap/arranque.
3. Pipelines de transformación de datos/artefactos.
4. Flows de ejecución críticos.
5. Workflows de negocio/usuario con decisiones y estados.
6. Persistencia/estado durable, **sólo si existe**.
7. Integraciones externas o dispositivos, **sólo si existen**.
8. Ruta de error/fallo si el sistema ya presenta avería.

Cada nodo/flecha cita evidencia (`archivo:línea`, manifest/config, log, comando,
test o fuente primaria). Lo inferido: `[INFERRED]`; desconocido:
`[? UNVERIFIED]`. No conviertas hipótesis en arquitectura declarada.

### Fase 0C — Gate de salud pre-refactor
Ejecuta smoke tests de los flujos críticos antes de tocar código:

- **GREEN**: reproducible + baseline confiable → elegible para refactor.
- **YELLOW**: parcial/no reproducible → sólo zonas aisladas con baseline propio.
- **RED**: flujo crítico roto → `INCIDENTE-PREEXISTENTE.md`; no tomar ese fallo
  como comportamiento sano ni atribuirlo al refactor.

Para un incidente, investiga las capas que **el AS-IS demuestre relevantes**.
Parte del síntoma y recorre hacia atrás sus dependencias: código, sustrato de
ejecución/build, resolución de dependencias, configuración/rutas, estado durable,
OS/filesystem/red, integraciones externas o dispositivos. El orden es causal y
adaptativo, no una checklist tecnológica fija. Un FIX se hace en changeset
separado; después se regenera 0B/0C y recién entonces se congela el baseline sano.

### Fase 0D — Fingerprint adaptativo E(P)
Construye E(P) por **activación condicional**. Para cada dimensión candidata:

1. demuestra que el sistema depende de ella;
2. registra identidad/versión/configuración suficiente para reproducirla;
3. define cómo detectar drift antes/después;
4. define una prueba no destructiva o marca `UNVERIFIED`;
5. documenta la fuente primaria si la compatibilidad depende de versión/formato.

Usa `references/entorno-operacional.md` para el contrato y
`references/adaptadores.md` para perfiles tecnológicos **opcionales**. Los
adaptadores son ejemplos de implementación del contrato, no requisitos.
`scripts/environment_probe.py` da inventario pasivo sin ejecutar herramientas detectadas; scripts bajo
`scripts/adapters/` sólo se usan cuando el discovery confirma esa tecnología.

### Fase 0E — Reconstrucción bidireccional y segmentación
Construye vistas top-down (capacidades → workflows → contratos) y bottom-up
(efectos/código → relaciones → capacidades), reconcilia diferencias y asigna
segmentos funcionales con IDs. Para cada relación guarda OBSERVED, INFERRED o
UNKNOWN y evidencia; los ciclos recursivos requieren visited-set, límites de
profundidad y salida UNRESOLVED. Reflexiona buscando evidencia que **refute**
las inferencias. No fuerces una arquitectura idealizada sobre el repositorio.
Ver `references/reconstruccion-bidireccional.md`.

### Fase 0F — Custodia Git e integridad del contexto
Antes de cualquier refactor: fingerprint del repositorio y worktree, cambios
indexados/no indexados/no rastreados/ignorados relevantes, baseline commit,
contrato de alcance, segmentación, entorno y estado de salud. Si Git falta,
marcar LIMITATION y crear un snapshot seguro sólo mediante autorización.

- Los comandos de lectura/historia son autónomos; cambios de worktree/branch
  requieren un plan aprobado. Escrituras de código sólo en worktree autorizado.
- Crea worktree baseline separado (detached) y worktree refactor en rama exclusiva
  cuando Git y el estado del repo lo permitan. No reutilices una rama activa.
- Persiste `RUN-CONTRACT.json`, `RUN-STATE.json` y ledger fuera del árbol
  modificable, administrados por coordinador confiable; el agente no puede
  redefinir el alcance unilateralmente.
- Preflight de identidad y postflight de alcance **por operación**, rehidratación
  después de pérdida/compactación de contexto. Prohibir cambios de rama o
  repositorio implícitos. Un cambio HEAD esperado por commit validado se acepta
  sólo tras actualizar checkpoint por el coordinador.
- `scripts/git_guard.py` evita fsmonitor/hook de Git configurado en el repo al inspeccionar y sirve para detectar deriva;
  no puede impedir escrituras que pasen por fuera de él. El aislamiento fuerte
  requiere runner/permissions o sandbox OS. Ver gobernanza-ejecucion.md.

### Fase 0G — Plan de jugadas Git, riesgos y cobertura
Elige una **jugada documentada** de `references/jugadas-git.md` para responder
una pregunta: arqueología, reconstrucción, causa de regresión, comparación de
cambios, custodia o recuperación. Planea la prueba diferencial sobre flujos
GREEN del baseline; distinguir VERIFIED/PARTIAL/BLOCKED. Inspecciona primero
los efectos de scripts/tests; nunca ejecutar scripts arbitrarios por venir del
repo. `git bisect` sólo en worktree diagnóstico desechable y entorno aislado.

### Fase 1 — Deconstrucción y golden master
Primero comprender, luego congelar:
- Deconstruye cada pieza candidata: entradas, salidas, supuestos, efectos,
  consumidores y posición en AS-IS.
- Congela C(P) sólo para flujos GREEN y E₀ sólo para dimensiones activas.
- Captura outputs por canal aplicable: protocolo/API/CLI/UI/eventos/archivos/
  estado durable/integraciones, según lo que el sistema realmente exponga.
- Captura también cada modo de la operación (ensayo, impacto, archivo suelto,
  lote): una entrada que el modo real rechaza se congela como caso de cada
  modo. Registra cuántos elementos comprobó cada ejecución; un baseline con
  cero comprobados no congela C(P). Ver `references/paridad-de-modos-y-redaccion.md`.
- Identifica nondeterminismo y define comparadores explícitos; ver paridad.md.
- Aserciones del código: clasifícalas en contrato, invariante y test. Las de
  contrato se congelan como error observable; las de invariante no se quitan ni
  se refuerzan en un refactor puro. Si el lenguaje permite apagarlas,
  `ASSERTION_LIVENESS` entra en E(P). Ver `references/aserciones.md`.
- Registra Q(P): recursos internos relevantes detectados.
Éxito: C(P) idéntico + Q no peor + E activo sin drift no autorizado.

### Fase 2 — Auditoría
Aplica `references/criterios.md` (N, D, FE, BE, ALG, RES, OBJ) sobre Candidate
Map y arquitectura deconstruida. Cada hallazgo incluye ID, ubicación, evidencia,
severidad, riesgo, clase y estado CONFIRMED/CANDIDATE/NOT_APPLICABLE. Un
hallazgo dependiente de `[? UNVERIFIED]` no puede ser CONFIRMED. Sólo CONFIRMED
entra al plan. Un dominio limpio se reporta como limpio.

### Fase 3 — Plan
Prioriza severidad × riesgo y dependencias. El plan puro contiene sólo
CONFIRMED + PURE_REFACTOR sobre flujos con baseline válido. Para cada paso fija:
contrato, nodos AS-IS afectados, segmentos y relaciones, comparador, fingerprint operacional esperado, identidad Git, pre/post-check y
rollback de código + recuperación de estado externo cuando aplique. Presenta el plan y espera confirmación.

### Fase 4 — Ejecución incremental
Por paso: rehidrata contrato, verifica identidad y scope con el runner confiable del entorno (para sustituciones acotadas existe `teseo_runner.py`); registra pre-state (git/hash + E₀ activo), ejecuta el cambio mínimo en worktree autorizado,
corre paridad y smoke test (acotados al paso; la batería completa al cerrar el lote o a petición del dueño), vuelve a medir E/Q, audita archivos alterados y actualiza changelog/ledger. **Si una
dimensión activa de E cambia sin autorización, el paso falla aunque los tests
pasen.** Si C rompe paridad: detén el cambio, diagnostica con Git y revierte exclusivamente las modificaciones atribuibles al paso y autorizadas; nunca uses `reset --hard`/`clean` como recuperación automática. Nunca actualices el golden
master para hacer verde el cambio.

**Varios agentes en worktrees paralelos:** el runner serializa un ledger
compartido y excluye a los coordinadores que apuntan al mismo worktree, pero no
ve el solape entre worktrees ni integra nada. El kernel no se declara:
`scripts/impact_graph.py` lo deriva de los imports del baseline (módulos a los
a los que llega (casi) todo punto de entrada, umbral 0,9), y da por rama su criticidad, su span y sus
trazas. `scripts/integration_order.py` ordena con eso, las restricciones
declaradas y el acoplamiento detectado, y simula los conflictos. Cada lote pasa
por la compuerta compilar → aserciones → reanclar. Ver
`references/concurrencia-y-orden.md`.

**Trazabilidad del proceso y evaluación externa:** cada tarea registra su
traza (`TRACE-LEDGER.jsonl`, encadenada por hash: spans de fases, sprints,
pasos, compuertas y veredictos, con métricas objetivas) y mantiene el
inventario de piezas (`INVENTARIO-PIEZAS.jsonl`: toda pieza existente con
estado y ubicación — commit, línea del ledger, respaldo, ruta o documento).
Al cierre de cada sprint, un **EVALUADOR externo y sólo lectura** corrobora la
evidencia re-derivable y emite veredicto; no aprueba pasos — la seguridad por
paso ya la imponen los contratos — y no es cuello de botella: la auditoría del
sprint N corre mientras se trabaja el N+1, y sólo la integración al baseline
verificado espera su veredicto (`PENDING_VERIFICATION` si se vence
`verdictDueAt`; nunca se avanza sin veredicto). Quien ejecuta no certifica su
propio trabajo. Ver `references/evaluacion-y-observabilidad.md` y
`scripts/process_trace.py`. Toda operación sobre archivos declara pieza y
ubicación en el momento de hacerse (`OPER`), y todo problema se anota como
`INCIDENT` clasificado por el catálogo de tipos con su causa y su solución
aplicada — los tipos recurrentes alimentan la retrospectiva del sprint
(DMAIC, 5S, Kaizen; `references/cataloga-problemas.md`). La compuerta de cada
lote puede tener enforcement real con `scripts/gate_runner.py`: sólo el argv
que el coordinador declaró en el contrato, con locks tomados y el resultado en
el ledger — nunca un comando descubierto en el repo, nunca un sandbox OS. Si
hay telemetría del programa con atributos de código, `scripts/telemetry.py`
importa sus aristas como evidencia de los puntos ciegos del estático y
selecciona los flujos dorados exactos que debe correr la compuerta
(`references/telemetria-runtime.md`). La memoria del run — contrato, ledger,
traza, inventario y el snapshot `RUN-STATE.json` — se valida con
`scripts/process_trace.py` al rehidratar; el onboarding en proyectos nuevos y
existentes está en `references/adopcion-y-estado.md`. Para evitar saturación de
contexto en proyectos grandes, `scripts/teseo_state.py` soporta cortes de
referencia (`checkpoint`) y memoria modular por dominio (`memory-add` /
`memory-read --max-bytes`). Las 10 claves obligatorias de cumplimiento
(`DISPOSE`, `BIG_O`, `ACOTAMIENTO`, `PARIDAD_DE_CONTRATOS`, `AISLAMIENTO`,
`EVIDENCIA_Y_PERMISO`, modelo matemático de conjuntos/grafos con aciclicidad y
correlación de campos en `scripts/correlation_graph.py` e `impact_graph.py`,
`ACID_SAGA_Y_SANIDAD` con `scripts/saga_runner.py`,
`MAQUINA_DE_ESTADOS_Y_CERO_DATA_OSCURA`, y
`REFUTACION_ADVERSARIA_SINERGIA_Y_TRASPASO`) están canonizadas en
`references/claves-obligatorias.md`. Todos los scripts pueden invocarse desde
un único punto de entrada (`scripts/teseo.py <comando>`, incluyendo `profile
--profile lightweight|standard|strict`, `doctor --repo <dir>` con veredicto
separado de `technicalParity` y `custodyLevel`, y `schemas`). El vocabulario
semántico, códigos de salida (`0/1/2`) y registro de esquemas `teseo-*-v*`
están canonizados en `references/contrato-semantico.md` y `scripts/teseo_vocab.py`.

### Fase 5 — Reporte y arquitectura AS-BUILT
Entrega conteos, cobertura, paridad, no-regresión, drift operacional,
incidentes, bugs y decisiones, cobertura VERIFIED/PARTIAL/BLOCKED, segmentación, cambios Git por commit y límites de diagnóstico. El reporte incorpora los
veredictos del evaluador por fase y sprint, y el inventario final de piezas
(estado y ubicación de cada una). Genera `ARQUITECTURA-AS-BUILT.md` con los mismos
diagramas relevantes del AS-IS y delta explícito. En refactor puro, caminos
externamente observables se conservan; cambios internos se rastrean
AS-IS → paso → AS-BUILT.

Los entregables de auditoría y el reporte siguen la forma y los marcadores
epistémicos de `references/paridad-de-modos-y-redaccion.md` §6: Alcance,
Hallazgos, Evidencia y Riesgos y remediación; frases completas y cifras
concretas; lo no verificado se dice. Cada `VERIFIED` declara su alcance y el
oráculo que lo sostuvo.

## Gating de permisos Git (obligatorio)
- **READ:** status, log, show, diff, blame, rev-parse, merge-base, reflog show,
  worktree list; permitido en contexto ya autorizado, con límites de salida. Los
  comandos que pintan un parche llevan `--no-ext-diff --no-textconv`: un diff
  ejecuta los drivers configurados en el repo analizado.
- **PREPARE:** worktree add, branch nueva, commit de cambios verificados;
  requiere alcance/plan aprobado y preflight/postflight por runner. En
  `CUSTODIA_GIT_AUTORIZADA`, preflight y postflight con `git status --porcelain`
  y el diff contra el alcance.
- **DIAGNOSE:** bisect, cherry-pick -n, restore temporal y pruebas históricas:
  sólo en zona diagnóstica aislada con plan y sin tocar el baseline.
- **PROTECTED:** switch/checkout del original, reset --hard, clean -fd,
  rebase, force push, ref changes, eliminar worktrees/ramas: nunca automático.
  Al cerrar un ciclo de N ramas/worktrees para promover a `main`, usar
  `scripts/branch_lifecycle.py` (`plan-promote` en dry-run primero;
  `execute-promote` y `next-cycle` solo con autorización explícita del dueño)
  para sellar el `promotionId` y el linaje completo antes de retirar ramas.
- **EXTERNAL:** push, publicación, escrituras en servicios/DB externos:
  requieren autorización separada y controles específicos.

## Interacción con el usuario
- Alcance ambiguo: pregunta antes de auditar.
- Auditoría y plan se confirman antes de ejecutar.
- Ruptura de paridad = bloqueo inmediato, no "ajuste menor".
- Idioma: el del usuario en todo lo generado.

## Cuándo NO usar esta skill
- Proyecto desde cero **como refactor** (no hay P que preservar). La disciplina preventiva sí aplica: contratos, compuerta, traza, inventario, catálogo y evaluador desde el primer commit — `references/adopcion-y-estado.md` §4.
- Pedidos de features o fixes.
- Migración deliberada de stack/contrato: requiere otro changeset/protocolo.
