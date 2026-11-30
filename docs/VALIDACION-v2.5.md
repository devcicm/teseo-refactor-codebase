# Validación técnica — Teseo v2.5.0-rc.2

**Fecha:** 2026-11-28 (primera versión 2026-10-14). **Base:** Teseo v2.4 (original local preservado y worktree separado). **Cambios:** v2.5 en `feat/teseo-v2.5`.

`rc.2` sustituye a `rc.1`: la auditoría adversaria del 2026-11-28 encontró
defectos en el candidato y su artefacto no se sobrescribe. La licencia pasa a
ser MIT (`LICENSE`, incluida en el paquete). El 2026-11-29, tras la ronda
adversarial de enjambre y la revalidación de abajo, el candidato se promueve a
**`2.5.0` release** (`VERSION.json`: `release` / `RELEASED`).

## Paridad documental

- `references/criterios.md`: idéntico al de v2.4; 77 IDs N10, D6, FE24, BE22, ALG5, RES5, OBJ5.
- `crear_skill_refactor_v2.4.py`: conservado por compatibilidad histórica. Su contenido no cambió; la rama sólo añade el salto de línea final que hace cierto el SHA-256 que `VALIDACION-v2.4.md` registra (en `main` el archivo no coincide con su propio registro).
- Fuentes v2.5 canónicas en árbol Git; nuevo empaquetador sólo lee las fuentes y verifica manifiesto.

## Pruebas ejecutadas

Entornos de la revisión del 2026-11-29 (ronda adversarial de enjambre, 172 tests):

| Entorno | Python | git | Resultado |
|---|---|---|---|
| Contenedor `python:3.12-slim-trixie` | 3.12 | 2.47.3 | 172: 170 PASS + 2 omitidos con motivo |
| WSL Ubuntu 22.04 (POSIX) | 3.10.12 | 2.34.1 | 172: 171 PASS + 1 omitido con motivo (la simulación necesita git ≥ 2.40) |
| Windows nativo | 3.14 | sin `/usr/bin/git` | 172: 96 PASS + 76 omitidos con motivo |

Historial de la ronda anterior (2026-11-28, 145 tests): CI GitHub `4530418` 74/74
en ubuntu/macos y 74: 27 PASS + 47 omitidos en windows; contenedor 143 PASS +
2 omitidos; WSL 144 PASS + 1 omitido; Windows nativo 69 PASS + 76 omitidos.

Antes de esta revisión la misma suite en Windows daba 16 errores. El commit que
lleva este informe añade los últimos 6 tests (145 en total); su resultado de CI
consta en el propio PR.

| Grupo | Tests | Alcance |
|---|---|---|
| Git guard | 18 | preflight, ramas, HEAD, symlink, alcance, protocolos; filtros `clean` del repo nunca ejecutados; filtro roto no tumba `status`; submódulo; timeout → `BLOCKED`; pintar un parche no ejecuta drivers del repo |
| Runner | 32 | escritura atómica conservando modo/dueño, idempotencia, recuperación (también de un objetivo borrado), paso cerrado, contratos malformados → `BLOCKED`, ledger truncado y encadenado, timeout de lock, límite por contrato, aprobación por paso, lock por worktree entre coordinadores, `dependsOn` |
| Kernel derivado del código | 17 | puntos de entrada y kernel a partir de los imports, span y trazas, imports rotos al borrar o renombrar, **símbolos rotos (`BREAKS_REFERENCE`)**, regresión frente a import nuevo y opcional, punto ciego medido (`resolution`/`blind_spots`), ambigüedad, alias de `tsconfig`, grafo C# de code-graph, ejecutor opt-in, lectura de un commit sin escribir |
| Integración en paralelo | 14 | kernel primero, lotes sólo para ramas independientes, restricciones declaradas y ciclos, simulación de conflictos sin escribir en el repo, núcleo derivado frente a `--core-paths`, `--code-graph` y `--run-code-graph`, exclusión mutua de fuentes, CLI |
| Compuerta ejecutable | 7 | PASS/FAIL/BLOCKED con evidencia en el ledger encadenado, logs con hash, modo plan que no ejecuta, timeout y cwd inválido, argv malformado → `BLOCKED`, exclusión con escritores |
| Telemetría de runtime | 6 | aristas runtime vs estáticas, cobertura de flujos propagada por la traza, pin de build → `UNVERIFIED`, lista blanca de atributos (secretos intactos), volcados malformados, CLI |
| Traza del proceso e inventario | 15 | cadena de la traza (reescritura y borrado detectados), anidamiento de spans, veredicto sólo del evaluador, tail roto avisado sin escribir, reglas del estante (ubicación obligatoria, evidencia por estado), cruces con el ledger y con el checkout, `OPER` con pieza y ubicación en cada operación, `INCIDENT` con tipo del catálogo/causa/solución, patrones y recurrencia en el resumen, catálogo validado, CLI |
| Snapshot de estado (RUN-STATE) | 6 | esquema y estados, commits congelados bien formados, pendientes cruzados contra el estante (existentes, no cerrados), binding de runId con la traza, `PENDING_VERIFICATION` sin plazo avisado, CLI |
| Adversarial transversal | 14 | PATH falso, `runtime_probe` pasivo, discovery en el host actual, fsmonitor, matcher, comparadores estrictos, JSON no estándar, inventario de aserciones |
| Evidence Graph | 6 | estructura, enlaces, nodo aislado → `PARTIAL` |
| Contrato de versión | 10 | versión, catálogo, protocolos del guard por comportamiento, `pyproject` en Python < 3.11, workspaces anidados |

## Identidad de versión auditada

La distribución candidata se identifica en `VERSION.json` como `2.5.0-rc.2`;
el runner usa el protocolo `teseo-v2.5`, admitido ahora explícitamente por
`git_guard.py` junto al protocolo histórico `teseo-v2.4`. El catálogo se
mantiene con cuenta 77 + SHA-256 y existe `CAPABILITIES.json` para separar
promesas, implementación y cobertura de pruebas. Para pruebas actualizadas,
consultar `scripts/version_audit.py --self-check` y suite actual de tests.

## Auditoría adversaria (2026-11-29): ronda de enjambre

Cinco agentes adversarios independientes atacaron superficies distintas
(telemetría/evidencia, kernel/rutas, traza/estado, planificador, docs contra
comportamiento): 65 hallazgos documentados, cada uno con sonda ejecutada.
Arreglados 46 (verificados re-ejecutando la sonda del atacante); 2 rechazados
por contradecir contratos establecidos de la suite (replay de incidentes y
veredicto sobre span no trazado); el resto son precisiones documentales
corregidas o límites ya declarados. Adiciones notables del código: derivación
de raíces memoizada O(N) en telemetría (una cadena de 100k spans ya no cuesta
~18 min), normalización de separadores Windows en las rutas runtime, JSON
estricto (claves duplicadas y literales NaN/Infinity rechazados), ciclos de
importación tratados como unidad de entrada en el kernel, paquetes namespace
PEP 420 resueltos, `RUN_START` exigido en primera posición de la traza,
`BASELINE_DIVERGED` para ramas rebasadas en la simulación (verificado con git
real), renombres de git que registran ambos paths, `_timestamp` estricto
reproducible entre intérpretes, y `RecursionError` capturado en todos los CLI.
Los 27 tests nuevos del módulo `test_v25_swarm` fijan cada arreglo por su
hallazgo (informe:índice).

## Auditoría adversaria (2026-11-28)

Hallazgos reproducidos con sondas sobre fixtures desechables y corregidos en el
mismo changeset. Detalle en `AUDITORIA-DE-VERSIONADO.md`, que también registra
los puntos abiertos después atendidos (inventario anidado, recuperación de un
archivo borrado, límite por contrato, ledger encadenado, aprobación por paso).

| Hallazgo | Antes | Ahora |
|---|---|---|
| Metadatos del archivo | WRITE dejaba `0755 → 0600`; RECOVER no restauraba el modo | modo y dueño se conservan y se restauran |
| WRITE tras RECOVER | `ALREADY_APPLIED` con el archivo en el before-image | `BLOCKED: STEP_ALREADY_RECOVERED_NEW_STEP_REQUIRED` |
| Paso interrumpido antes de reemplazar | bloqueado de forma permanente | se cierra; reintentar exige `stepId` nuevo |
| Contrato malformado | traceback, exit 1; `"approved": "false"` aceptado | `BLOCKED`, exit 2, con motivo |
| Filtros de git | `git status` del guard ejecutaba `clean`/`process`, también en submódulos | neutralizados; submódulos no se recorren |
| Timeout de git | `TimeoutExpired` sin capturar | `BLOCKED: GIT_TIMEOUT` |
| `runtime_probe.py` | lanzaba `node` del PATH reportando 0 comandos | pasivo; `--node` explícito |
| Comparador `exact` | `1` == `true` == `1.0` | estricto por tipo; JSON sin `NaN` ni claves duplicadas |
| Evidence Graph | `VERIFIED` sin ninguna arista | nodo aislado → `PARTIAL` |
| Discovery en Windows | 0 candidatos y 0 artefactos, sin aviso; `--self-test` fallaba | funciona y declara `confinement` |
| Runner en Windows | `ModuleNotFoundError: fcntl` | `BLOCKED: UNSUPPORTED_PLATFORM` |
| `pyproject.toml` en Python < 3.11 | `ModuleNotFoundError: tomllib` | reportado como no verificado |
| Matcher con varios `**` | crecimiento exponencial | memoizado, tiempo constante |
| Clon con `core.autocrlf=true` | 46/46 archivos CRLF; `--check` y build fallan para siempre; manifiesto escrito con CRLF | 0 CRLF por `.gitattributes`; manifiesto en bytes |
| Ledger truncado | ilegible de forma permanente | cola recortada y avisada |

## Hipótesis que la evidencia refutó

Se intentaron y **no** se reprodujeron; no se modificó nada por su causa.

- `fsmonitor` de un submódulo ejecutado por el guard: `-c core.fsmonitor=false`
  se propaga al submódulo (git 2.34.1). El caso real era otro: filtros.
- Nombre de archivo no UTF-8 revienta la salida del guard: no revienta.
  Residual: el JSON sale con bytes no UTF-8.
- `sqlite_probe.py` falla en Windows: funciona.
- Codificación por defecto en Windows: sólo aparece sin modo UTF-8
  (`PYTHONUTF8=0`); era real y se corrigió con `encoding` explícito.

## Límites / NO VERIFICADO

- La suite verifica herramientas y fixtures; **NO** demuestra equivalencia completa de aplicaciones ajenas.
- No se ha probado un runner con aislamiento fuerte de principal/OS, porque esta ejecución local no dispone de un coordinador independiente. No prometer enforcement universal.
- No se ha validado recuperación de estados externos, servicios ni transacciones distribuidas.
- No se ha implementado enforcement de commits, renombrados multiarchivo, movimiento de ramas ni concurrencia distribuida.
- No se han ejecutado los 77 criterios como analizadores automáticos; son catálogo de auditoría.
- macOS se ejecuta en el CI de GitHub (`macos-latest`, ARM), no en hardware
  propio.
- Requisito git ≥ 2.31 tomado de las notas de versión (`rev-parse
  --path-format`); no se ejecutó contra un git anterior. La simulación de
  conflictos de `integration_order.py` se ejecutó con git 2.47.3; con 2.34.1
  responde `NOT_TESTED`, como está previsto.
- El runner no coordina entre máquinas ni detecta en escritura que dos worktrees
  cambian el mismo archivo (ver `concurrencia-y-orden.md` §3).
- Los tres jobs del CI (Linux, macOS, Windows) corren en cada push; el último
  resultado consta en el PR.
- El ZIP es determinista por plataforma/toolchain: Linux y Windows producen
  hashes distintos para las mismas fuentes.

## Comandos reproducibles

```bash
python -m unittest discover -s tests -v
python scripts/version_audit.py --self-check
python crear_skill_refactor_v2.5.py --check
python crear_skill_refactor_v2.5.py
(cd dist/refactor-codebase && sha256sum -c MANIFEST.sha256)
```
