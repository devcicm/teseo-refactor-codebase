# Teseo — Claves Obligatorias de Enfoque y Cumplimiento (SI O SI)

Alcance: Enfoque rector no negociable para auditoria, refactorizacion y verificacion en proyectos gestionados con el protocolo Teseo (`v2.5`).

Las siguientes 8 claves definen criterios obligatorios que **SI O SI** deben cumplirse y verificarse en cada intervencion. Si alguna clave no se cumple, el paso o lote queda `BLOCKED` o `UNVERIFIED` (nunca `VERIFIED`).

---

## 1. CLAVE: `DISPOSE` (Liberacion determinista de recursos y cero fugas)
- Todo recurso adquirido (archivos, file descriptors, locks `flock`, conexiones SQLite/BD, sockets HTTP, procesos hijos, navegadores headless, listeners de eventos, timers, directorios temporales y worktrees de prueba) **DEBE** liberarse de forma determinista (`try/finally`, `with`/context manager, `IDisposable`/`using`, `close()`/`shutdown()`).
- Prohibido dejar procesos zombis, archivos temporales huerfanos o fallos de limpieza silenciados (nada de `ignore_errors=True` sin comprobar residuos).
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
- **Patron SAGA con ciclo de validacion e iteracion (`scripts/saga_runner.py`):**
  - Toda secuencia multipaso declara accion y compensacion por paso (`SagaStep`, `make_sqlite_snapshot_step`).
  - En `run_validated_saga`, tras ejecutar los pasos se comprueba el resultado con un `validator` determinista. Si falla cualquier paso o la validacion no aprueba (`BLOCKED`/`FAIL`/`PARTIAL`/`UNVERIFIED`), se compensan en orden inverso (`k-1 -> ... -> 1`) todos los pasos previos para restaurar el estado anterior antes de iterar (`on_retry`). Si falla una compensacion -> `BLOCKED` (`COMPENSATION_FAILED`).
- **Filtro de sanidad entrada -> proceso -> salida:** validar tipos estrictos antes de operar (cero `TypeError` por `dict`/`list` en sets, cero BD de 0 bytes, cero archivos binarios/corruptos reportados como `VERIFIED`) y verificar el encoding UTF del SO (`scripts/environment_probe.py` -> `encoding_and_os`).
