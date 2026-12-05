# Gobernanza operativa v2.5 — diseño, implementación y límites

## 1. Cambio de modelo

El contrato `RUN-CONTRACT.json` NO nace del agente que solicita escribir. Un
coordinador con permisos distintos o una supervisión externa autoriza cada
alcance y su caducidad. El agente recibe únicamente capacidades necesarias.
Tres papeles, separación de deberes (`references/evaluacion-y-observabilidad.md`):
el **coordinador** autoriza y reancla, los **ejecutores** refactorizan bajo
contrato, y el **EVALUADOR** — un verificador externo sólo lectura — corrobora
cada fase y sprint contra la evidencia re-derivada y emite el veredicto que
permite avanzar. Quien ejecuta no certifica su propio trabajo.

- `scripts/git_guard.py`: pre/postflight observable y no mutante **de intención**.
  No ejecuta fsmonitor, hooks ni filtros (`clean`/`smudge`/`process`) configurados
  en el repositorio: `git status` pasa los archivos sucios por su filtro `clean`,
  así que el guard vacía por configuración cada filtro declarado y no recurre en
  submódulos (cuya configuración vive fuera de este repo). Un objetivo dentro de
  un submódulo se rechaza con `SUBMODULE_PATH_UNSUPPORTED`. Timeouts y fallos de
  git terminan en `BLOCKED`, no en traceback. No promete sandbox ni impide el
  acceso directo a Git o al sistema de archivos.
  El guard no pinta parches. Cualquier comando que sí lo haga (`diff`, `show`,
  `log -p`) debe llevar `--no-ext-diff --no-textconv`: el repo puede configurar
  un driver que se ejecuta al generar el parche. `diff.external=false` y
  `GIT_EXTERNAL_DIFF=0` no lo evitan, hacen fallar al diff.
- `scripts/teseo_runner.py`: primitiva acotada de sustitución atómica de **un
  archivo regular ya existente** (`WRITE`), creación opt-in exclusiva de un
  archivo nuevo cuando el contrato autoriza explícitamente `CREATE`, y
  recuperación del before-image (`RECOVER`: restaura bytes/modo/dueño o elimina
  un archivo creado sólo si el SHA-256 coincide). No permite shell arbitrario,
  edición de `.git`, rutas escapadas ni renombrados cruzados; `WRITE` nunca crea
  archivos nuevos.
- `scripts/path_policy.py`: matcher por componentes memoizado; una sola grafía
  por ruta. Escritura confinada POSIX `dir_fd/O_NOFOLLOW`, sin seguir enlaces
  simbólicos. La lectura ofrece dos niveles y los declara en `CONFINEMENT`:
  `POSIX_DIRFD`, o `PATH_CHECKS` en hosts sin `dir_fd`, más débil (ver §7).
- `scripts/verify_invariants.py`: verificación tipada de observaciones, nunca
  equivalencia matemática de todo el sistema. Implementa `exact` (estricto por
  tipo: `1`, `1.0` y `true` son observaciones distintas), `ordered`, `unordered`,
  `numeric_tolerance` y `resource_non_regression`. `normalized` y `schema`, que
  `references/paridad.md` también nombra, responden `UNVERIFIED`.
- `scripts/evidence_graph.py`: valida estructura/procedencia declarada, no la
  veracidad de pruebas externas ni causalidad. Un nodo sin enlaces deja el
  grafo en `PARTIAL`: una afirmación aislada no acredita procedencia.

**Frontera de confianza:** si el mismo proceso/principal puede alterar el
contrato, los respaldos o los permisos del runner, no existe enforcement contra
ese agente. Se necesita un principal/servicio independiente o sandbox OS que
impida invocaciones alternativas. Llamarlo «runner confiable» es condicional.

## 2. Modelo de contrato (ejemplo; NO autorizado ni ejecutable sin valores reales)

```json
{
  "protocol": "teseo-v2.5",
  "runId": "RUN-REEMPLAZAR",
  "approved": false,
  "expiresAt": "2026-12-01T00:00:00Z",
  "stateDir": "/directorio-controlado-fuera-de-worktree",
  "authorizedOperations": ["WRITE", "RECOVER"],
  "repository": {
    "refactorWorktree": "/ruta-real-worktree-refactor",
    "gitDir": "/ruta-gitdir-propio",
    "gitCommonDir": "/ruta-common-gitdir",
    "expectedBranch": "refs/heads/feat/teseo",
    "lastVerifiedCommit": "OID-GIT-VERIFICADO",
    "baselineCommit": "OID-GIT-VERIFICADO"
  },
  "scope": {
    "segment": "SEG-001",
    "allowedPaths": ["src/*.py"]
  }
}
```

`approved: false` es intencional. La autorización la emite el coordinador y
caduca; editar este ejemplo no genera permiso. El runner comprueba que
contract/state no estén dentro del worktree y que no sean escribibles por
otros grupos, pero **no demuestra separación entre agente y coordinador**.
`approved` sólo vale como `true` booleano; `authorizedOperations` y
`allowedPaths` tienen que ser listas.

Campo opcional `maxContentBytes`: tamaño máximo por archivo, para el objetivo y
la carga útil. Por defecto 2 000 000 de bytes; el contrato puede bajarlo o
subirlo hasta 64 MiB, nunca más.

En `allowedPaths`, `*` no cruza `/` pero **sí** casa con nombres que empiezan
por punto (`src/*` incluye `src/.env`). `.git`, `..` y las rutas no canónicas
(`src/./x`) se rechazan siempre.

Intent `WRITE`:

```json
{
  "runId": "RUN-REEMPLAZAR",
  "stepId": "STEP-001",
  "target": "src/modulo.py",
  "expectedBeforeSha256": "HASH-REAL-ANTES",
  "expectedAfterSha256": "HASH-REAL-DESPUES",
  "dependsOn": ["RUN-OTRO/STEP-007"]
}
```

`dependsOn` es opcional y ordena pasos entre agentes que comparten un
`stateDir`. Cada entrada es `runId/stepId` y tiene que figurar como
`COMMITTED` en el ledger; si falta alguna, el `WRITE` responde
`DEPENDENCY_NOT_MET:...` sin tocar nada. `RECOVER` no está sujeto a
dependencias. Varios worktrees en paralelo se integran con
`references/concurrencia-y-orden.md`.

Uso condicionado al contrato confiable:

```bash
python scripts/teseo_runner.py write --contract /control/run.json \
  --intent /control/intent.json --content-file /control/contenido-nuevo
python scripts/teseo_runner.py create --contract /control/run.json \
  --intent /control/intent-create.json --content-file /control/contenido-nuevo
python scripts/teseo_runner.py recover --contract /control/run.json \
  --intent /control/intent.json
```

### Creación controlada de archivos nuevos (`CREATE`, opt-in)

Para proyectos en modo greenfield preventivo o pasos autorizados que crean un
módulo nuevo, el coordinador puede añadir `"CREATE"` a `authorizedOperations`.
`WRITE` sigue rechazando archivos inexistentes (`NEW_FILES_NOT_SUPPORTED`).

- El intent de `CREATE` omite `expectedBeforeSha256` (o lo fija en `null`);
  enviar un hash previo en `create` responde `CREATE_EXPECTS_NO_BEFORE`.
- Puede incluir `"mode"` (entero octal con lectura para el dueño, sin bits
  especiales; por defecto `0o644`).
- Si faltan directorios padres dentro del alcance, se crean confinados bajo
  `dir_fd + O_NOFOLLOW`; si el archivo ya existe (o es un symlink/directorio),
  responde `TARGET_ALREADY_EXISTS` y no sobrescribe nada.
- Respeta `dependsOn`, `stepApproval: "coordinator"`, locks duales y cadena de
  ledger (`created: true`, `backupName: null`).
- `RECOVER` de un paso `CREATE` borra el archivo únicamente si su contenido en
  disco sigue coincidiendo con `expectedAfter`; si se modificó fuera del paso,
  responde `SOURCE_CONTENT_DRIFT`.

### Gestión oficial del estado (`scripts/teseo_state.py`)

Para evitar scripts ad-hoc que manipulen `TRACE-LEDGER.jsonl`,
`INVENTARIO-PIEZAS.jsonl`, `RUN-STATE.json` o `RUN-CONTRACT.json`, usa
`scripts/teseo_state.py` (compañero de escritura del validador de sólo lectura
`scripts/process_trace.py`):

- `init-run`: crea `TRACE-LEDGER.jsonl` (`RUN_START`), `INVENTARIO-PIEZAS.jsonl`
  y `RUN-STATE.json` validados antes de escribir.
- `event`: anexa un evento encadenado con timestamp UTC monótono y validación
  previa. **Bloquea `EVAL_VERDICT` y `role=evaluator`** para impedir
  auto-certificaciones casuales.
- `record-verdict`: registra `EVAL_VERDICT` ligado por `verdictFile` +
  `verdictSha256` a un archivo externo fuera de `stateDir` y del worktree.
- `upsert-piece` / `update-state`: validan inventario y snapshot contra la traza
  viva antes de reemplazar atómicamente.
- `advance-contract`: actualiza `lastVerifiedCommit` sólo tras verificar la
  cadena del ledger y un último `GATE` en `PASS`.
- `sync-mirror`: copia artefactos canónicos a un espejo visible (p. ej. de WSL
  ext4 al escritorio de Windows) verificando SHA-256 byte a byte y declarando
  `authoritative: false`.

La sustitución exige coincidencia del contenido original por SHA-256. El
estado `PREPARED` y el before-image se almacenan **antes** de sustituir el
archivo; `COMMITTED` se anota tras validación. En interrupción después de
`PREPARED`, una nueva escritura del mismo paso queda bloqueada, y un operador
puede solicitar `RECOVER` si el estado coincide con el before-/after-image.
No se borra automáticamente el árbol ni se ejecuta `git reset --hard`.

Reglas del ledger que el operador debe conocer:

- `ALREADY_AT_BASELINE`: hubo `PREPARED` pero el proceso murió antes de
  reemplazar. El paso queda cerrado con una fila `RECOVER` (`noop`); para
  reintentarlo hace falta un `stepId` nuevo.
- `STEP_ALREADY_RECOVERED_NEW_STEP_REQUIRED`: un paso recuperado está cerrado.
  El ledger dice `COMMITTED`, pero el archivo volvió a su before-image; repetir
  el `WRITE` no puede responder `ALREADY_APPLIED`.
- `LOCK_TIMEOUT` (30 s): otro runner retiene el ledger; no se espera sin límite.
- Una última línea truncada del ledger (crash a mitad de `append`) se recorta y
  se avisa con `LEDGER_TORN_TAIL_IGNORED`; una línea corrupta en medio es
  `LEDGER_CORRUPT`.
- Una fila del ledger reescrita es `LEDGER_TAMPERED:n` y una fila que ya no
  encaja con la anterior, `LEDGER_CHAIN_BROKEN:n`. Ninguna de las dos
  decontinúa: no se toca ningún archivo.
- Contrato o intent malformados, tipos inesperados, `approved` distinto de
  `true` o `authorizedOperations` que no sea lista: `BLOCKED`, nunca traceback.

### Aprobación por paso (opcional)

Por defecto el contrato autoriza un alcance y una caducidad, no el contenido: el
`expectedAfterSha256` lo declara el propio agente. Un coordinador que deba
aprobar cada cambio añade al contrato `"stepApproval": "coordinator"`. Entonces
cada `WRITE` exige una fila en `<stateDir>/approvals.jsonl` que coincida
exactamente en paso, ruta y hash del contenido:

```json
{"runId": "RUN-REEMPLAZAR", "stepId": "STEP-001", "target": "src/modulo.py", "expectedAfterSha256": "HASH-REAL-DESPUES"}
```

`expiresAt` es opcional y usa el mismo formato que el contrato. Sin fila
coincidente el runner responde `STEP_NOT_APPROVED`. El archivo tiene que ser
regular, sin enlace simbólico ni permisos de escritura para grupo u otros: la
aprobación sólo significa algo si el agente no puede escribir en `stateDir`.
`RECOVER` no requiere aprobación, porque restaura el before-image. Un contrato
sin el campo sigue funcionando como antes.

### Compuerta ejecutable bajo contrato (opcional)

Para que la compuerta compilar → aserciones → smoke tenga enforcement, el
contrato puede llevar una sección `gate`:

```json
"gate": {"commands": [
  {"name": "compile", "argv": ["dotnet", "build", "--no-restore"], "timeout": 600, "cwd": "."},
  {"name": "assertions", "argv": ["python", "-m", "pytest", "tests/golden"], "timeout": 900, "cwd": "."}
]}
```

`scripts/gate_runner.py run --contract ...` ejecuta **sólo ese argv literal** —
nunca un comando descubierto en el repositorio — dentro del worktree
autorizado, con los locks del ledger y del worktree tomados (nadie escribe
durante la compuerta), timeout obligatorio por comando, y anota en el ledger
encadenado el resultado, la duración y el SHA-256 de la salida (log acotado en
`stateDir`). `gate_runner.py plan` imprime lo que ejecutaría y no ejecuta
nada. Con FAIL o BLOCKED el baseline no se mueve; con PASS, avanzarlo es
decisión del coordinador, jamás de esta herramienta.

**No es un sandbox OS**: un build hace lo que un build hace. Se garantiza qué
comandos, dónde, con qué timeout y la cadena de evidencia; el aislamiento lo
aporta el propio argv (por ejemplo un contenedor). La invocación sin shell
elimina la inyección; los comandos de clase PROTECTED (`clean`, `reset`,
`push`, …) no deben aparecer en un contrato de compuerta: es una regla del coordinador, no una comprobacion del gate — `load_gate` valida formas (nombre, argv, timeout, cwd), no la clase del comando.

## 3. Estados, rehidratación e integridad de contexto

```text
ISSUED -> DISCOVERY -> BASELINED -> AUTHORIZED
                                       |
                                     WRITE
                                       |
                               PREPARED + backup
                                   /          \
                          COMMITTED            INTERRUPTED
                              |                     |
                            VERIFY                 RECOVER
                              |                     |
                       ACCEPT / PARTIAL         REVALIDATE
                              |                     |
                              +------- RECOVER ------+
                                              |
                            paso cerrado: reintentar exige stepId nuevo
```

Cada reanudación revalida identidad Git, ruta, rama, HEAD, fecha y alcance.
Checkpoint/ledger fuera del worktree. Cada fila del ledger lleva el SHA-256 de
la anterior: una fila reescrita, borrada o reordenada en medio se detecta en la
siguiente lectura (`LEDGER_TAMPERED`, `LEDGER_CHAIN_BROKEN`). Un truncamiento
por el final **no** es detectable desde dentro de la cadena: cada resultado
devuelve `ledgerHead` para que el coordinador lo fije fuera. Las filas
anteriores al encadenado se admiten sólo como prefijo y se avisan con
`LEDGER_UNCHAINED_ROWS:n`. Un coordinador exclusivo debe proteger el directorio
de control y resolver multiagente / CAS entre procesos y hosts.

El mismo mecanismo registra la **traza del proceso** (`TRACE-LEDGER.jsonl`,
encadenada) y el **inventario de piezas** (`INVENTARIO-PIEZAS.jsonl`, toda
pieza existente con estante y ubicación); `scripts/process_trace.py` valida
ambos. El estado `PENDING_VERIFICATION` cubre la espera del evaluador: vencido
`verdictDueAt` sin veredicto, el baseline verificado no avanza y el trabajo
nuevo puede continuar — nunca se avanza sin veredicto y nunca se congela todo
el run (`references/evaluacion-y-observabilidad.md`).

## 4. Limitaciones abiertas y restricciones de v2.5

1. Este runner admite únicamente operaciones de un archivo por paso en POSIX:
   `WRITE` sobre archivos regulares existentes y `CREATE` opt-in (cuando el
   contrato lo autoriza explícitamente) para archivos nuevos sin sobrescribir.
   `git add/commit`, borrados permanentes, reestructuración multiarchivo y
   cambios externos siguen fuera del runner y requieren coordinación explícita.
2. El runner toma dos locks POSIX locales: uno sobre el ledger (`stateDir`) y
   otro sobre el directorio git del worktree. Así, dos coordinadores con
   ledgers distintos sobre el mismo worktree se excluyen entre sí
   (`WORKTREE_LOCK_TIMEOUT`); antes, el segundo sobrescribía al primero y ambos
   ledgers decían `COMMITTED`. **No coordina máquinas distintas**, y procesos
   que no cooperen pueden modificar el archivo tras preflight. La sustitución es
   atómica en el directorio padre; no equivale a aislamiento global y sigue
   existiendo un límite TOCTOU frente a otros escritores.
3. Restaurar un before-image **no revierte** datos, correos, eventos, recursos
   externos ni migraciones. Evaluar cada efecto según E(P), aislar y ensayar
   recuperación separada. Ante efectos irreversibles, no ejecutar prueba real.
4. Los procesos/compiladores de terceros no se ejecutan por discovery pasivo.
   Un test de integración real requiere sandbox y permiso explícito.
5. Un test/evidence graph generado por el mismo ejecutor no certifica por sí
   mismo su integridad; un verificador independiente debe validar las capturas.
6. En sistemas no POSIX el runner y el guard responden `BLOCKED`
   (`UNSUPPORTED_PLATFORM`, `TRUSTED_GIT_UNAVAILABLE`); el descubrimiento
   funciona con comprobaciones de ruta y lo declara. Nunca degradar las
   garantías silenciosamente: la única excepción escrita es el modo
   `CUSTODIA_GIT_AUTORIZADA` (`adopcion-y-estado.md` §6.5), que abre el titular
   y cuyo veredicto no pasa de `PARTIAL`. El guard no inspecciona submódulos ni recursa en
   ellos (aplicaría su propia configuración) y rechaza objetivos dentro de uno.
7. `RECOVER` recrea un objetivo borrado sólo si el respaldo es válido y el
   ledger registró su modo. Una fila anterior a ese registro responde
   `RECOVERY_MODE_UNKNOWN` y no crea nada; si también falta el directorio,
   `TARGET_DIRECTORY_MISSING`. Un `WRITE` nunca crea archivos.
8. Se conservan bytes, modo y dueño; **no** xattrs, ACLs, enlaces duros ni
   flags especiales del archivo.
9. Límite de contenido: 2 MB por archivo por defecto (objetivo y carga útil);
   el contrato puede fijarlo con `maxContentBytes`, hasta 64 MiB.
10. Por defecto la autorización cubre alcance y caducidad, **no el contenido**.
    Active `stepApproval: "coordinator"` cuando deba aprobarse cada cambio
    (ver §2); sólo sirve si el agente no puede escribir en `stateDir`.

## 5. Diferencial, integral e invariantes

Diferencial: contrastar el cambio local y sus dependencias afectadas respecto a
un baseline con entorno fijo. Integral (analogía): comprobar que una secuencia
de pasos aceptados no acumula desviaciones entre S0 y Sn.

La aceptación requiere evidencias separadas por invariante: funcional, datos,
transacciones, seguridad, estado temporal, y rendimiento contratado. No se
resume con una nota global que esconda un `FAIL` crítico. `VERIFIED` significa
solo que **las observaciones declaradas pasaron**, `PARTIAL` que hubo lagunas,
y `BLOCKED` que un contrato crítico falló o el aislamiento no es confiable.

## 6. Integración opcional con Code Graph

`devcicm/code-graph` es el lector de estructuras para los lenguajes que el
escaneo de `impact_graph.py` no alcanza (C#, Java, Go, Rust, PHP, …), y también
para lo que un escaneo de texto no ve: cargas dinámicas, reexports y símbolos a
través de barrels. Tres modos, por orden de preferencia:

1. **Escaneo integrado** (por defecto): Python y JS/TS, sin ejecutar nada.
2. **`--code-graph graph.json`**: se importa el `graph.json` que code-graph ya
   escribió. Sólo cubre el baseline: no hay punta de rama y nada se marca como
   import roto. Teseo no ejecuta nada.
3. **`--run-code-graph analyze.mjs`**: Teseo ejecuta code-graph sobre el
   baseline y sobre la punta de cada rama. Es opt-in y es el único lugar donde
   estos scripts lanzan un programa: ejecuta `node` y el analizador que el
   coordinador nombra, nunca uno descubierto en el repo.

En todos los casos code-graph aporta **observaciones**, no autorizaciones: sus
puntuaciones de riesgo ni sus inferencias se convierten en permisos. Lo que él
decide que resuelve, Teseo lo toma como dado y su `warnings` es parte de la
evidencia; las relaciones declaradas (`@rel`) y los puentes HTTP no se siguen
como cargas de módulos. No impone Node ni dependencia obligatoria al protocolo
de refactor: sin code-graph, el escaneo integrado sigue funcionando y reporta
lo que no ve.

## 7. Plataformas y versiones

| Componente | Host | Notas |
|---|---|---|
| `teseo_runner.py`, `git_guard.py` | POSIX con `/usr/bin/git` ≥ 2.31 | En Windows usar WSL. Fuera de POSIX: `BLOCKED`. Partición Windows/WSL, oráculo al otro lado y modo `CUSTODIA_GIT_AUTORIZADA`: `adopcion-y-estado.md` §6 |
| `path_policy.py` (escritura) | POSIX | `dir_fd` + `O_NOFOLLOW` |
| `discover.py`, `environment_probe.py` | cualquier OS | `CONFINEMENT=PATH_CHECKS` fuera de POSIX |
| `verify_invariants.py`, `evidence_graph.py`, `version_audit.py` | cualquier OS | sólo biblioteca estándar |

Python ≥ 3.9. `pyproject.toml` se analiza desde 3.11 (`tomllib`); antes se
informa como no verificado. El guard necesita git ≥ 2.31 por
`rev-parse --path-format`. Los tests que exigen POSIX se omiten con motivo en
los demás hosts.
