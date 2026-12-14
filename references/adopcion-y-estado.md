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

### Checklist de rehidratación y control de presupuesto de contexto (línea roja 17)

**Regla de context budget:** nunca cargues `TRACE-LEDGER.jsonl`,
`INVENTARIO-PIEZAS.jsonl`, `ledger.jsonl` ni `gate-*.log` completos al contexto
del agente. Los registros completos, respaldos y logs (acotados en disco por
`MAX_LOG = 1 MB` en `gate_runner.py`) viven en disco **por referencia** (SHA-256
y número de línea).

1. `python scripts/teseo_state.py brief --state-dir <control> --max-bytes 8192`
   — devuelve un resumen estrictamente acotado en bytes (`used_bytes ≤ max_bytes`,
   `truncated` y conteos omitidos explícitos) con `RUN-STATE`, cabezas de cadena,
   piezas abiertas (nunca las ya cerradas), incidentes abiertos y últimos eventos.
2. `process_trace.py --trace ... --inventory ... --ledger ... --run-state ... --evaluator-dir ...`
   — cadenas íntegras, estante consistente, snapshot cuadrado y veredictos
   externos corroborados.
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
| `RUN-CONTRACT` + runner (`CREATE` + `WRITE`) | sí, desde el primer archivo nuevo: incluir `"CREATE"` en `authorizedOperations` para que la creación pase por el runner con locks, hash y `RECOVER` (sin debilitar `WRITE`) |
| `teseo_state.py` | **obligatorio en lugar de scripts ad-hoc**: `init-run --mode greenfield`, `event`, `upsert-piece`, `record-verdict`, `update-state`, `advance-contract` y `sync-mirror` |
| `gate_runner` | **desde el día 1**: la compuerta es CI, no remedio |
| `TRACE-LEDGER` + inventario | el estante crece con el código; cada fase en el inventario y en `RUN-STATE` debe corresponder a un span `PHASE` real en la traza |
| catálogo + EVALUADOR | desde el primer sprint; el veredicto vive en un directorio separado del `stateDir` y se corrobora con `process_trace.py --evaluator-dir` |
| `impact_graph` | el kernel se deriva desde el día 1 y crece con el código |
| fases 0B (arqueología) | **no aplica**; su equivalente preventivo es documentar C(P) a medida que nace |
| paridad | no hay baseline previo; el golden master nace con el código y se congela por flujo desde el inicio |

### Bootstrap obligatorio de un proyecto greenfield

Antes de emitir `RUN-CONTRACT.json` o ejecutar `teseo_state.py init-run`:

1. **Commit raíz de identidad:** `git init` deja `HEAD` nonato (`UNBORN_HEAD` en `git_guard.py`). Crea un commit raíz con `.gitignore` (excluyendo `__pycache__/`, `.pytest_cache/`, artefactos de build) o `git commit --allow-empty -m "chore: baseline de identidad"`.
2. **Higiene de la compuerta:** en Python, declara `PYTHONDONTWRITEBYTECODE=1` o ignora `__pycache__/` en `.gitignore` para que el `postflight` de `gate_runner.py` no detecte `.pyc` fuera de alcance.

Cuándo se vuelve protocolo completo: en la **primera necesidad de refactor**.
La ventaja del modo preventivo es exactamente ésa: C(P) quedó documentado en
el camino, el kernel está derivado, y las fases 0B/0C de un brownfield se
sustituyen por lo que ya estaba escrito.

## 5. Verificación end-to-end (de lado a lado), contratos productor-consumidor y repo limpio

**Precondición antes de refactorizar:** el repositorio **debe estar completamente
limpio** antes de abrir el refactor (`python3 scripts/git_guard.py inspect --repo <worktree> --require-clean`
→ `clean: true`; si hay cambios sin committear o archivos sin rastrear, responde
`BLOCKED: REPO_NOT_CLEAN`). Además, la relación **productor ↔ consumidor** (p. ej.
*botón/formulario en frontend → payload POST → endpoint → controlador/lógica →
inserción en BD → respuesta API `200` + lectura de confirmación*) debe quedar
contratada y verificada **antes y después** del refactor con `scripts/contract_check.py`.

En proyectos con múltiples capas, servicios de consumo o navegación web, la
verificación **nunca** se queda en compilar o comprobar un código HTTP aislado.
Teseo exige comprobar la interacción **de lado a lado** combinando seis niveles
de evidencia en ambos modos:

| Nivel | Qué verifica de lado a lado | Herramienta |
|---|---|---|
| 0. Contrato productor-consumidor | Alineación estática servidor ↔ cliente (`requestSchema`/`sentFields`, `responseSchema` estricto por tipo, `controller`, `htmlMarkers`, `referencedAssets`, `persistence`) + verificación sobre respuestas capturadas (`--observations`) o HTTP loopback opt-in (`--base-url`) | `contract_check.py` |
| 1. Estructura y símbolos | Cadena entrada → controlador → servicio → datos; símbolos exportados frente a consumidores (`BREAKS_REFERENCE`) y kernel afectado | `impact_graph.py` (+ `code-graph` para otros lenguajes) |
| 2. Servicios de consumo y navegación web | Peticiones reales **GET** (`curl` o cliente HTTP en la compuerta) comprobando: (a) estado HTTP `200` (y sin `400`/`500` ni errores al consumir en frontend), (b) `Content-Type` y cabeceras contratadas, (c) **contenido HTML referente al archivo HTML original** (título, estructura, datos renderizados; jamás aceptar "200 porque sí"), (d) **referencia válida a recursos** (`<script>`, `<link>`, assets resolviendo `200` sin `404`), y (e) **controladores/endpoints** entregando datos conformes al contrato | `gate_runner.py` + pruebas E2E/smoke en contrato |
| 3. Paridad observable e integridad de pruebas | Comparación estricta por tipo JSON (`1 ≠ 1.0 ≠ true`) de respuestas, HTML, errores y efectos antes vs después (`C(T(P)) = C(P)`), enlazada en cadena de procedencia sin nodos aislados | `verify_invariants.py` + `evidence_graph.py` |
| 4. Runtime oculto | Aristas reales que el grafo estático no ve (DI, `importlib`, webhooks, HTTP entre servicios) y selección exacta de flujos dorados que cruzan cada archivo cambiado | `telemetry.py` |
| 5. Manifiesto de piezas en desuso (`UNUSED`) | Todo archivo o pieza que deje de utilizarse tras un refactor se declara en `INVENTARIO-PIEZAS.jsonl` con `kind: "UNUSED"` y `disposition` obligatoria: **`what`** (qué es), **`purpose`** (para qué sirve), **`usedFor`** (para qué se utilizó), **`whyObsolete`** (por qué quedó desactualizado) y **`action`** (`ELIMINAR`, `CONSERVAR` o `ARCHIVAR`). Sin los 5 campos es `BLOCKED` | `teseo_state.py upsert-piece --disposition-json` + `process_trace.py` |
| 6. Máquinas de estados estrictas | `teseo_state.py` y `process_trace.py` imponen transiciones válidas: `RUN-STATE` (`PLANNING → EXECUTING → PENDING_VERIFICATION → CLOSED`; `CLOSED` es terminal y no se reabre; `PLANNING`/`BLOCKED` nunca saltan directo a `CLOSED`), piezas por tipo (`STEP: RECOVERED` es terminal; `BATCH: RED` nunca salta a `VERIFIED`; `DOC: FINAL` no vuelve a `DRAFT`), spans (`PARENT_ALREADY_CLOSED`), y ledger (`STEP_LEDGER_STATE_CORRUPT`) | `process_trace.py` + `teseo_state.py` + `teseo_runner.py` |

## 6. Partición Windows/WSL: preflight, oráculo al otro lado y modo autorizado

El proyecto vive en Windows y la ejecución gobernada sólo puede correr en POSIX:
ahí `git_guard.py`, `teseo_runner.py`, `gate_runner.py` e `integration_order.py`
responden `BLOCKED` (`TRUSTED_GIT_UNAVAILABLE`, `UNSUPPORTED_PLATFORM`). Esta
sección dice qué medir antes de escribir, qué corre en cada lado y qué hacer
cuando el oráculo del proyecto no puede lanzarse desde el lado POSIX.

**Observado (2026-12-05, host del titular: Windows con WSL2 Ubuntu 22.04,
Python 3.10.12 y git 2.34.1):** lo que lleva fecha se midió con sondas
desechables sobre repositorios de prueba; lo que no se midió lleva su marca.
Son hechos de un host, no propiedades de WSL: repite el preflight en cada máquina.

### Flujo Windows + WSL (estado autoritativo vs espejo)

Cuando el proyecto vive en Windows pero la ejecución gobernada corre en WSL 2
(porque `git_guard.py`, `teseo_runner.py` y `gate_runner.py` exigen POSIX y permisos `0700/0600`):

1. Mantén el `stateDir` autoritativo y, si usas `CREATE`, el worktree en el sistema de archivos POSIX (ext4 en WSL) — o habilita `options = "metadata"` en `/etc/wsl.conf` para `/mnt/c`: sin soporte real de `chmod`, `CREATE` falla limpiamente con `FS_MODE_UNSUPPORTED` antes de escribir `PREPARED`. Mantén el directorio del evaluador en otra ruta separada `0700`.
2. Ejecuta `teseo_runner.py`, `gate_runner.py` y `teseo_state.py` desde el mismo entorno POSIX para no partir discovery y ejecución entre dos sistemas de rutas.
3. Si necesitas inspeccionar la evidencia desde Windows, publícala con `python3 scripts/teseo_state.py sync-mirror --state-dir <ext4> --mirror-dir <windows-dir>`: verifica SHA-256 byte a byte, poda archivos obsoletos y declara explícitamente `authoritative: false`. Nunca edites ni tomes el espejo como fuente de verdad.

### 6.1 Preflight de la partición

Ninguna medida vale sin confirmar en qué directorio se tomó. **Observado:** una
sonda lanzada como `wsl -- bash -lc '<cadena con cd>'` imprimió con `pwd` el
repositorio heredado en vez del destino. **Inferencia:** `wsl --` entrega la
línea al shell por defecto de la distro, que la vuelve a partir, de modo que la
cadena anidada no se ejecuta como se escribió. Usa
`wsl --cd <directorio> -- <argv literal>` y comprueba la identidad antes de
cualquier otra cosa.

| Comprobación | Cómo | Observado en el host del titular | Consecuencia |
|---|---|---|---|
| Identidad del directorio | `wsl --cd <dir> -- pwd` y listar un fichero conocido | `pwd` devolvió el repositorio heredado, no el destino | sin `pwd` confirmado la medición no cuenta |
| Usuario | `whoami` | `root` | la frontera «el agente no puede escribir en `stateDir`» es nominal: decláralo y prefiere un usuario sin privilegios para el coordinador |
| Montaje de `C:` | `mount` y buscar `/mnt/c` | tipo `9p`, `uid=0;gid=0`, sin `metadata` | el `stateDir` en `/mnt/c` responde `BLOCKED: STATE_DIR_UNSAFE_PERMISSIONS`; el estado va en ext4 |
| Git del PATH | `command -v git` y `git --version` | `/usr/local/bin/git` es un enlace a `git.exe` y da `Exec format error`; `/usr/bin/git` 2.34.1 funciona | el guard y el runner usan `/usr/bin/git` fijo; un argv de compuerta nombra `/usr/bin/git`, nunca `git` |
| Interop | `ls /proc/sys/fs/binfmt_misc` y lanzar `cmd.exe` desde WSL | sin `WSLInterop` registrado: `Exec format error`, exit 126 | `gate_runner.py` no puede lanzar ejecutables de Windows (§6.4) |
| `python3` en Windows | `python --version` | `python3` es el alias de Microsoft Store: imprime un mensaje localizado y sale distinto de cero | usa `python`; `environment_probe.py` lo marca `UNVERIFIED_PATH` |

### 6.2 Qué corre en cada lado

| Herramienta | Windows nativo | WSL |
|---|---|---|
| `discover.py`, `environment_probe.py`, `version_audit.py`, `verify_invariants.py`, `evidence_graph.py` | sí, con `CONFINEMENT=PATH_CHECKS` | sí |
| `process_trace.py` (traza, inventario y snapshot) | sí | sí |
| `teseo_state.py` (`init-run`, `event`, `upsert-piece`, `update-state`) | sí, con `confinement: PATH_CHECKS` | sí, con `POSIX_LOCK_DIRFD` |
| `git_guard.py`, `teseo_runner.py`, `gate_runner.py`, `worktree_guard.py`, `integration_order.py` | `BLOCKED` | sí |

**Observado con el worktree en `/mnt/c` y el `stateDir`, el contrato y la carga
útil en ext4:** `init-run` responde `INITIALIZED` y un `WRITE` del runner
responde `APPLIED`, igual que el control sobre ext4. En `/mnt/c` los modos de
fichero son nominales (`0777` sin `metadata`): «conserva modo y dueño» no
afirma nada ahí, y `CREATE` falla con `FS_MODE_UNSUPPORTED` como dice el flujo
de arriba ([? Sin verificar en esta medición: sólo se probó `WRITE`]).
`tests/test_v25_native_state.py` fija la mitad nativa en cualquier host.

### 6.3 Comandos entre shells: el texto que cruza es dato, nunca código

Una cadena de shell construida por interpolación se evalúa dos veces: una en
el shell que la arma y otra en el que la recibe. **Incidente real
(2026-12-05):** `$(python3 --version 2>&1)` interpolado sin comillas dentro de
`bash -lc "…"` insertó un mensaje de error localizado de Windows (inferido por
los nombres que creó: «Configuración», «Aplicaciones», «Alias de ejecución de
aplicaciones»); `bash` tomó sus `>` como redirecciones y creó tres ficheros
vacíos en la raíz del repositorio destino, que dejó de estar limpio
(`REPO_NOT_CLEAN`).

1. Pasa el comando como argv literal (`wsl --cd <dir> -- <argv>`) o por un
   fichero de script con finales LF. Nunca interpoles `$(…)`, la salida de otro
   comando ni un mensaje dentro de una cadena de shell.
2. Después de cada llamada entre shells repite el postflight: identidad del
   directorio y `git status --porcelain` vacío salvo lo trazado.
3. Un fichero creado fuera del runner se anota como `INCIDENT` tipo `COMANDO` y
   sólo se elimina tras comprobar que es un residuo propio (vacío, con la hora
   de la llamada y sin rastrear).

### 6.4 Vía particionada: gobernanza en WSL, oráculo en Windows

Es la vía de garantías completas. El worktree de refactor vive en el lado
Windows (`/mnt/c/…` visto desde WSL) en una rama exclusiva y todo lo que gobierna
vive en ext4:

1. Preflight (§6.1) y `environment_probe.py --check-safe-env` en los dos lados.
   E(P) tiene ahora dos mitades —las herramientas del producto en Windows y el
   Python y el git de WSL— y cada una lleva su comparador de deriva.
2. `stateDir`, `RUN-CONTRACT.json` y el directorio del evaluador en ext4 con
   `0700`.
3. Las escrituras pasan por `teseo_runner.py` desde WSL; nada se edita a mano.
4. El oráculo del proyecto corre en Windows, donde corre el producto, sobre el
   mismo worktree. Con interop registrado puede declararlo en `gate` como argv
   literal. Sin interop lo lanza el coordinador desde Windows y registra cada
   resultado con `teseo_state.py event --event GATE_RESULT`, citando la ruta y
   el SHA-256 del log.

**La vía exige interop para ser completa.** `advance-contract` sólo reancla el
contrato tras una fila `GATE` del ledger, y esa fila sólo la escribe
`gate_runner.py` (`teseo_state.py`, `advance_contract`: `GATE_PASS_REQUIRED`);
sin interop la compuerta no puede lanzar el oráculo de Windows. [? Sin
verificar] ninguno de sus dos extremos: que `gate_runner.py` ejecute un argv de
Windows cuando el interop está registrado, y cómo se reancla un contrato cuando
no lo está (`update-state --last-verified` acepta el nuevo OID, pero no
sustituye al contrato). Su primer uso real es el escalón (b) de §6.5 y lo que no
esté medido se declara `PARTIAL`. Mientras tanto, el titular elige entre
restaurar el interop o abrir el modo de §6.5.

### 6.5 Modo `CUSTODIA_GIT_AUTORIZADA`: escribir sin runner sólo por decisión del titular

Cuando la vía particionada no está disponible (sin WSL, sin interop, o el titular
decide no usarla), escribir sin runner **deja de ser un atajo sólo si** lo abre
el titular por escrito y el run acepta lo que pierde. Sin esa autorización la
regla no cambia: `BLOCKED` y no se escribe.

Condiciones obligatorias; con una menos, es escritura directa:

1. **Autorización del titular**, por escrito y fuera del worktree:
   `AUTORIZACION-CUSTODIA.md` en `stateDir` con `runId`, alcance
   (`allowedPaths`), caducidad y quién autoriza. Regístrala como pieza
   (`upsert-piece --kind DOC`) y cítala por SHA-256 en un `INCIDENT` tipo
   `RECURSO` que deja constancia de por qué el runner no está disponible.
2. **Garantías no provistas, declaradas** en ese fichero: escritura atómica con
   before-image y `RECOVER`, verificación `expectedBefore`/`expectedAfter`,
   confinamiento `dir_fd`, locks de ledger y worktree, `dependsOn`, preflight y
   postflight del guard, y compuerta con timeout y salida hasheada. El
   confinamiento real es `PATH_CHECKS`.
3. **Controles compensatorios en cada paso:** árbol limpio antes
   (`git status --porcelain` vacío) y sólo rutas autorizadas después (revisar el
   diff contra `allowedPaths` antes de cada commit); un criterio por paso y un
   commit por paso, donde el SHA es la custodia y `git revert` es el `RECOVER`;
   golden master y suite del proyecto antes y después; `OPER` con pieza y
   ubicación, y `GATE_RESULT` con ruta y SHA-256 del log de cada oráculo.
4. **Techo de veredicto: `PARTIAL`.** El evaluador no puede re-derivar lo que el
   runner habría atestiguado. **Observado:** una edición hecha fuera de todo
   runner, con su `OPER` y un `GATE_RESULT` declarativo, sale `VERIFIED` de
   `process_trace.py` sin veredicto del evaluador; ese `VERIFIED` dice que la
   traza es consistente, no que hay paridad. El run no se promueve y la manera
   de levantar el techo es repetirlo bajo la vía particionada
   (`tests/test_v25_native_state.py` lo fija).
5. **Lo que no cambia:** `reset --hard`, `clean`, `rebase`, `push` y el borrado
   de worktrees siguen prohibidos; los bugs van a `BUGS-DETECTADOS.md` y las
   features quedan fuera; sin árbol limpio no se escribe.

Promoción en escalones, como toda capacidad nueva: (a) este documento; (b) el
primer uso real, en un worktree desechable y con el titular; (c) tras un run
completo, revisar la prevención del catálogo. Al 2026-12-05 sólo (a) está
cumplido: `CAPABILITIES.json` lo declara `DOCUMENTED_PROCEDURE`.

## 7. Cuando NO se cumplen los criterios: qué hacer (greenfield y brownfield)

Cuando un paso, servicio, compuerta o veredicto incumple los criterios, Teseo
**prohíbe avanzar el baseline o cerrar en `VERIFIED`**. Acción obligatoria por
estado:

| Resultado / Fallo | Qué bloquea | Qué hacer paso a paso |
|---|---|---|
| `FAIL` en compuerta (`gate_runner.py`: test rojo, servicio `5xx`, o **falso 200** con HTML alterado) | `advance-contract` responde `GATE_PASS_REQUIRED`; el baseline **no se mueve** | 1. Ejecutar `teseo_runner.py recover` sobre el paso fallido (restaura before-image en `WRITE` o elimina archivo creado en `CREATE`). 2. Anotar `INCIDENT` vía `teseo_state.py event` (`PARIDAD`, `DEPENDENCIA`, etc.) con problema, causa raíz y solución. 3. Abrir un **`stepId` nuevo** (el recuperado queda cerrado: `STEP_ALREADY_RECOVERED_NEW_STEP_REQUIRED`). 4. Corregir y volver a correr la compuerta hasta `PASS`. |
| `BLOCKED` en runner, guard, invariante crítico o `postflight` (deriva fuera de alcance, `UNBORN_HEAD`, `FS_MODE_UNSUPPORTED`, `MUTATIONS_AFTER_GATE`, `CLOSED_WITH_BLOCKED_VERDICT`) | Detiene la operación sin mutar ni cerrar el run | Resolver la causa raíz estructural (p. ej. crear commit raíz, limpiar archivos fuera de alcance, re-correr compuerta tras mutaciones, o solicitar nuevo veredicto externo), registrar `INCIDENT` y re-validar antes de reintentar. Nunca desactivar el guard ni escribir directo como atajo. La única excepción escrita es el modo `CUSTODIA_GIT_AUTORIZADA` (§6.5): la abre el titular y su veredicto no pasa de `PARTIAL`. |
| `PARTIAL` (nodos aislados en `evidence_graph`, `PHASE_NOT_IN_TRACE`, `UNTRACED_CODE_MUTATIONS`, spans huérfanos en telemetría o veredicto `PARTIAL`) | Impide declarar `VERIFIED` pleno | Registrar explícitamente cada brecha como pieza pendiente en el inventario (`upsert-piece` + `pending` en `RUN-STATE.json`) y saldarla antes del cierre final; si el coordinador acepta avanzar de fase con `PARTIAL`, la brecha queda trazada y visible. |
| `UNVERIFIED` (oráculo degradado: `0` archivos analizados, `0` spans o `build.id` mezclado en telemetría, comparador no implementado) | No equivale a verde; no autoriza afirmar paridad | Construir o restaurar el oráculo real (golden flow, spans del mismo build o prueba E2E de contenido HTML/JSON) antes de emitir veredicto `VERIFIED`. |

## 8. ¿Cuándo y cómo? Decisión rápida

| Situación | Modo | Primer paso |
|---|---|---|
| Existe código, hay que refactorizar | brownfield completo | fases 0A–0G con kernel derivado; primera sustitución con contrato |
| Existe código, sólo se va a editar con disciplina | brownfield, capas 1–3 | contrato + runner + estante |
| Proyecto nuevo | greenfield preventivo | `gate` como CI día 1; estante y traza desde el primer commit |
| Proyecto nuevo que anticipa refactors fuertes | greenfield preventivo + kernel | añadir `impact_graph` al pipeline desde el inicio |
| Retomar un run dormido | cualquiera | checklist de rehidratación (§2) |
| Varios agentes | ambos + concurrencia | contrato por worktree; orden con `integration_order` |
| Proyecto nativo de Windows (su oráculo sólo corre en Windows) | partición (§6) | preflight (§6.1); con interop, vía particionada (§6.4); sin ella, decisión del titular (§6.5) |

## 9. Límites

- En la partición Windows/WSL el confinamiento real depende del lado:
  `POSIX_LOCK_DIRFD` en ext4, `PATH_CHECKS` en Windows nativo y modos nominales
  en `/mnt/c`. Un `VERIFIED` de `process_trace.py` atestigua que la traza es
  consistente, no paridad; sin runner, el techo del run es `PARTIAL` (§6.5).
- `RUN-STATE.json` es una foto escrita por el coordinador, no una verdad
  autoejecutada: sin los cruces de validación es sólo una afirmación.
- El modo preventivo no refactoriza: si el proyecto ya necesita un refactor
  estructural, pasa a brownfield completo — prevenir no es remediar.
- La memoria entre runs depende del catálogo y los criterios versionados en el
  repo: si alguien los edita sin changeset verificado, `version_audit` lo
  marca y el evaluador lo reporta.
- En múltiples máquinas, el directorio de control lo publica el coordinador en
  un lugar común; nada de esto coordina hosts por sí solo.
