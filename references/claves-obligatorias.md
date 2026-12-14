# Teseo — Claves Obligatorias de Enfoque y Cumplimiento (SI O SI)

Alcance: Enfoque rector no negociable para auditoria, refactorizacion y verificacion en proyectos gestionados con el protocolo Teseo (`v2.5`).

Las siguientes 10 claves definen criterios obligatorios que **SI O SI** deben cumplirse y verificarse en cada intervencion. Si alguna clave no se cumple, el paso o lote queda `BLOCKED` o `UNVERIFIED` (nunca `VERIFIED`).

---

## 1. CLAVE: `DISPOSE` (Liberacion determinista de recursos, cierre de BD y cero fugas)
- Todo recurso adquirido (archivos, file descriptors, locks `flock`, conexiones SQLite/BD, sockets HTTP, procesos hijos, navegadores headless, listeners de eventos, timers, directorios temporales y worktrees de prueba) **DEBE** liberarse de forma determinista (`try/finally`, `with`/context manager, `IDisposable`/`using`, `close()`/`shutdown()`).
- **Cierre obligatorio de conexiones a BD:** en Python `sqlite3`, `with sqlite3.connect(...) as conn:` solo hace commit/rollback pero **no cierra la conexion**; siempre cerrar explicitamente con `conn.close()` en `finally` (o `contextlib.closing`).
- Prohibido dejar procesos zombis, puertos ocupados entre worktrees (`scripts/branch_lifecycle.py check-ports`), archivos temporales huerfanos o fallos de limpieza silenciados (nada de `ignore_errors=True` sin comprobar residuos).
- Regla de no-regresion: `Q(T(P))` en memoria, handles y recursos nunca puede ser peor que `Q(P)`.

---

## 2. CLAVE: `BIG_O` (Complejidad algoritmica y control de crecimiento incremental)
- Auditar y evitar crecimiento cuadratico o exponencial accidental al escalar archivos, rutas, ramas, eventos o registros:
  - Prohibido `list.pop(0)` o `list.sort()` dentro de bucles -> usar `collections.deque` o `heapq`.
  - Prohibido cruces anidados `O(N*M)` sobre listas de rutas, formularios o piezas -> pre-indexar con `dict`/`set` para bajar a `O(N + M)`.
  - Prohibido backtracking exponencial en globs/regex -> memoizacion y topes explicitos (`MAX_FILES`, `MAX_FILE_BYTES`, `MAX_TRACES`, `MAX_BODY_BYTES`).
- Toda optimizacion de complejidad debe preservar la semantica observable (orden, errores, limites y concurrencia).

---

## 3. CLAVE: `ACOTAMIENTO` (Alcance estricto, grafo de pruebas, cortes de referencia y memoria modular)
- **Acotamiento de codigo:** modificar exclusivamente las rutas autorizadas en el contrato (`scripts/path_policy.py`) en pasos atomicos y reversibles.
- **Acotamiento de pruebas por grafo (`scripts/test_map.py`, `teseo-test-graph-v1`):**
  - Prohibido construir y ejecutar toda la suite a ciegas en cada iteracion.
  - Cada prueba pertenece a un dominio (`frontend`, `backend`, `service`, `e2e`), componente, `serviceId` y conjunto de archivos cubiertos (`covers[]`).
  - Seleccionar unicamente las pruebas correlacionadas al cambio (`select` por `--domain`, `--component`, `--service` o `--changed-files`). Si un archivo tocado no tiene prueba mapeada, reportar `UNCOVERED_CHANGED_FILES` (nunca verde).
  - La bateria completa corre al cerrar el lote o cuando el titular lo pida.
- **Cortes de referencia y memoria modular por dominio (`scripts/teseo_state.py`):**
  - Rehidratar siempre con `brief --max-bytes` (opcionalmente filtrado por `--domain`).
  - Cuando la cadena de eventos (`TRACE-LEDGER.jsonl`) crece, crear cortes de referencia atomicos (`checkpoint`) que guardan en contexto solo `checkpointId`, `cutIndex`, `cutHash` y `affectedFiles`, dejando la traza completa en disco.
  - Organizar notas y referencias por dominio en `stateDir/memory/<dominio>/NOTES.jsonl` (`memory-add` / `memory-read --max-bytes`) para que cada agente cargue unicamente su dominio sin saturar tokens.

---

## 4. CLAVE: `PARIDAD_DE_CONTRATOS` (Sigue siendo el mismo barco de Teseo)
- Los contratos de servicio (API, logica de negocio, facturacion, auth, cloud, almacenamiento, mensajeria) son el oraculo de punto a punto al compilar y arrancar tras el refactor: demuestran que el comportamiento se conserva.
- Paridad estricta FE <-> BE en formularios, `requestSchema`, `responseSchema` y tipado JSON (`boolean != integer`, `float != integer`), reconciliada contra el codigo fuente real (`scripts/contract_extract.py`, `scripts/contract_check.py`, `scripts/workflow_check.py`).
- Nunca aceptar HTTP 200 sin contenido real ("200 porque si") ni equivalencia sobre diff vacio. Usar `scripts/verify_invariants.py --strict-critical`.
- Respetar contratos implicitos en tests (`!important`, `className` exacto) y no tratar sustituciones de tokens CSS redefinidos por temas como refactor puro.

---

## 5. CLAVE: `AISLAMIENTO` (Entorno seguro, custodia y estado duradero)
- Repositorio limpio antes de iniciar (`scripts/git_guard.py --require-clean`).
- Auditoria pasiva de entorno y BD (`scripts/environment_probe.py --check-safe-env`): jamas operar contra produccion ni filtrar secretos/credenciales.
- Todo servicio `external` o `category="cloud"` exige `isolationPolicy` obligatoria (`mock`/`sandbox`/`stub`/`local-emulator`) y bloquea llamadas vivas sin permiso.
- Estado del run (traza, inventario, `RUN-STATE`) en ruta duradera (nunca `%TEMP%` ni `/mnt/c` en WSL); snapshot/diff/restore de SQLite local en modo solo lectura (`scripts/state_snapshot.py`).
- **Ciclo de vida, promocion y saneamiento de ramas/worktrees (`scripts/branch_lifecycle.py`):** toda ola de N ramas/worktrees (`branch-1..N`) pertenece a un `cycleId` y `promotionId` numerado. Al promover la rama ganadora verificada a `main`, se conserva el linaje completo (SHAs + resumen de todas las N ramas) en el commit `--no-ff`, tag anotado y manifiesto de promocion, se eliminan las ramas/worktrees temporales del ciclo cerrado y se abre el siguiente ciclo (`next-cycle`) en un worktree aislado limpio desde `main`.

---

## 6. CLAVE: `EVIDENCIA_Y_PERMISO` (Trazabilidad verificable y cero suposiciones)
- Navegacion agentica real (`browser-use` / Playwright) con captura obligatoria de errores de consola, `pageerror` y red `>= 400`, huellas de referencia separadas de las observadas y firma SHA-256 (`scripts/browser_capture.py`).
- Compuerta `RESOURCE_MISSING_ASK_PERMISSION`: si falta cualquier herramienta, driver o configuracion, detener y pedir autorizacion explicita al dueno; prohibido auto-instalar en silencio o fingir `VERIFIED`.
- Manifiesto obligatorio de archivos obsoletos (`UNUSED`) con los 5 campos y veredicto de evaluador externo corroborado por SHA-256 (`--evaluator-dir`).
- Alineacion operativa del ciclo de vida (Fases 0A-5) con ISO/IEC 25010 (`scripts/sdlc_audit.py`, sin afirmar certificacion ISO acreditada).

---

## 7. CLAVE: `MODELO_MATEMATICO_DE_CONJUNTOS_GRAFOS_Y_REFERENCIAS`
El sistema completo se modela como conjuntos jerarquicos (Venn) + un grafo dirigido `G = (V, E)` para que la IA y el equipo sepan siempre donde esta cada pieza, a quien le pertenece, donde se puede consultar/modificar (CRUD) y que referencias/imports se ven afectados:

- **A) Identificadores unicos y hash corto:** cada nodo `v in V` lleva ID jerarquico `<tipo>:<dominio>:<nombre>` y hash/referencia corta (`sha256[:8]` o `ref#01..ref#05`) que apunta a `archivo:linea`. La IA trabaja por referencia sin cargar archivos completos en contexto.
- **B) Pertenencia de conjuntos (`A -> B -> C`):** `ep:billing:post-charges in svc:billing subset dom:backend`.
- **C) Cinco aristas tipadas (`u --r--> v`):**
  1. `OWNS`: jerarquia de conjuntos (arbol aciclico; cada nodo tiene exactamente un dueno, cero huerfanos).
  2. `IMPORTS`: dependencias de codigo y referencias entre modulos (`scripts/impact_graph.py`).
  3. `CONSUMES`: relacion productor <-> consumidor (FE/cliente -> endpoint).
  4. `EXECUTES`: cadena de ejecucion y persistencia (endpoint -> controlador -> servicio/BD).
  5. `TESTS`: correlacion exacta de pruebas (`scripts/test_map.py`).
- **D) Cuatro invariantes matematicas y aciclicidad estricta (si falla una -> `BLOCKED`):**
  1. Dueno unico (salvo dominio raiz, exactamente 1 `OWNS`).
  2. Cero aristas colgantes (`u in V` y `v in V`).
  3. **Cero dependencias circulares (aciclicidad estricta durante todo refactor):** `OWNS`, `IMPORTS`, `CONSUMES`, `EXECUTES` y `fieldMappings` deben formar DAGs sin ciclos ni auto-bucles. Antes y despues de refactorizar, verificar siempre `scripts/impact_graph.py` (campo `cycles`, SCC Tarjan) y `scripts/correlation_graph.py`.
  4. Acotamiento exacto: al tocar un nodo `x`, el impacto dirigido y las pruebas se derivan recorriendo exclusivamente las relaciones alcanzables desde `x`.
- **E) Correlacion de campos y grafos (`scripts/correlation_graph.py`, `teseo-correlation-graph-v1`):**
  - Valida en `O(V + E + F)` las 4 invariantes del grafo junto con los mapeos de campos `fieldMappings[]` entre capas (FE -> API -> Modelo -> BD): existencia de nodos y campos, paridad estricta de tipos (salvo `transform` explicito), cobertura de `requiredFields[]` y conectividad dirigida en el grafo (`CONSUMES`/`EXECUTES`/`IMPORTS`).
  - Permite consultar impacto acotado (`impact --node`) y linaje de campo upstream/downstream (`trace-field --node --field`).

---

## 8. CLAVE: `ACID_SAGA_Y_SANIDAD` (Atomicidad, compensacion, validacion iterativa y filtro de datos)
- **ACID y escrituras atomicas:** toda persistencia de artefactos, snapshots o evidencia se escribe a archivo temporal (`.tmp`) + `fsync` + `os.replace()`, con limpieza en fallo para impedir archivos truncados o estados a medias.
- **Patron SAGA con rollback automatico ante fallo parcial (`scripts/saga_runner.py`):**
  - Toda secuencia multipaso declara accion y compensacion por paso (`SagaStep`, `make_sqlite_snapshot_step`).
  - **Rollback automatico obligatorio ante fallo parcial:** si un paso muta estado (p. ej. SQLite) y falla antes de concluir, debe restaurar inmediatamente el snapshot previo antes de propagar el error; en `run_validated_saga`, cualquier fallo de paso o rechazo del `validator` compensa en orden inverso (`k-1 -> ... -> 1`) antes de iterar (`on_retry`). Si falla una compensacion -> `BLOCKED` (`COMPENSATION_FAILED`).
- **Idempotencia y control de reintentos (antipatron Retry Storm):**
  - Toda operacion reintentable y toda compensacion SAGA debe ser **idempotente** (`idempotency_key` + `idempotency_store`): repetir una solicitud ya completada devuelve `idempotentReplay: true` sin duplicar efectos secundarios ni cobros/escrituras.
  - **Antipatron prohibido (reintento infinito / ciego / tormenta de reintentos):** prohibido reintentar sin limite estricto (`MAX_ALLOWED_RETRIES = 10` -> `RETRY_STORM_LIMIT_EXCEEDED`), sin rollback previo limpio, sobre errores deterministas de contrato (`INVALID_VALIDATOR_OUTPUT`, errores `4xx`) o sin backoff/circuit-breaker en I/O.
- **Filtro de sanidad entrada -> proceso -> salida:** validar tipos estrictos antes de operar (cero `TypeError` por `dict`/`list` en sets, cero BD de 0 bytes en `capture` y `diff`, cero archivos binarios/corruptos reportados como `VERIFIED`) y verificar el encoding UTF del SO (`scripts/environment_probe.py` -> `encoding_and_os`).

---

## 9. CLAVE: `MAQUINA_DE_ESTADOS_Y_CERO_DATA_OSCURA` (Transiciones deterministas y trazabilidad total)
- **Maquina de estados explicita y verificable:**
  - Tanto el ciclo del run (`RUN_STATE_TRANSITIONS`: `PLANNING -> EXECUTING -> PENDING_VERIFICATION -> CLOSED | BLOCKED`) como cada pieza del inventario (`PIECE_TRANSITIONS` por tipo `FINDING`, `SEGMENT`, `STEP`, `BATCH`, `BACKUP`, `WORKTREE`, `ARTIFACT`, `DOC`, `UNUSED`) y los flujos de negocio del proyecto bajo refactor DEBEN tener estados validos, transiciones permitidas y estados terminales/de recuperacion declarados y validados antes de persistir (`scripts/process_trace.py`, `scripts/teseo_state.py`).
  - Prohibido saltar estados, reciclar un `stepId` en estado `RECOVERED` o promover un `BATCH` en estado `RED` directamente a `VERIFIED`.
- **Cero data oscura (`ZERO_DARK_DATA`):**
  - Ningun error, excepcion, fallo de prueba, alerta de consola/red, dato rechazado o archivo obsoleto puede quedar sin clasificar ni perderse en silencio.
  - Todo fallo se persiste en `TRACE-LEDGER.jsonl` como `INCIDENT` tipificado contra `references/cataloga-problemas.json` (con tipo, severidad, causa raiz, mitigacion/solucion y estado `OPEN`/`MITIGATED`/`CLOSED`), y toda pieza obsoleta queda clasificada en el manifiesto `UNUSED` con sus 5 campos obligatorios (`what`, `purpose`, `usedFor`, `whyObsolete`, `action`).

---

## 10. CLAVE: `REFUTACION_ADVERSARIA_SINERGIA_Y_TRASPASO` (Coherencia global y transicion entre proyectos)
- **Auditoria obligatoria de refutacion y sinergia post-refactor:**
  - Al cerrar un bloque o cambio arquitectonico, lanzar al menos un agente independiente en **modo solo lectura** cuya mision explicita es **refutar** lo implementado y detectar **fricciones o falta de sinergia** entre modulos, contratos, documentacion y arquitectura global ("la idea en esta parte contradice o no encaja con esta otra").
  - Los hallazgos reproducibles se registran como `INCIDENT`/`FINDING` y deben resolverse o documentarse como limitacion explicita antes de cerrar el lote.
- **Protocolo de traspaso entre proyectos (buenas practicas de equipo):**
  - **Aislamiento de entorno y lockfiles:** cada proyecto declara runtime, lockfile/versiones fijas y entorno aislado (sin rutas absolutas hardcodeadas a un escritorio o shim global de otra maquina).
  - **Registro de decisiones (ADR / bitacora) y cero desfase doc <-> codigo:** toda decision arquitectonica y cambio de contrato/CLI/API actualiza la documentacion canonica en el mismo lote.
  - **Onboarding reproducible:** comandos de arranque, pruebas acotadas y verificacion de salud (`doctor`/smoke test) verificados desde un checkout limpio.
