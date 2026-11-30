# Concurrencia y orden entre agentes

Aplica cuando varios agentes refactorizan en paralelo, con un worktree por
agente, sobre el mismo repositorio. Dice qué garantiza el runner, qué no, y en
qué orden se integra. Lo que aquí se afirma como comprobado se ejecutó sobre
el runner publicado con repositorios desechables.

## 1. Unidades y su alcance

| Unidad | Qué es | Regla |
|---|---|---|
| worktree | checkout y rama propios de un agente | un contrato nombra exactamente un worktree y un run |
| `RUN-CONTRACT.json` | alcance, caducidad e identidad anclada | tras cada commit verificado, el coordinador reancla `lastVerifiedCommit` |
| `stateDir` | ledger, respaldos y aprobaciones | pertenece a un coordinador; pueden compartirlo varios agentes |
| paso (`stepId`) | una sustitución atómica | puede declarar `dependsOn` |

## 2. Qué garantiza el runner

- **Un ledger compartido serializa.** Ocho agentes a la vez sobre un worktree
  con el mismo contrato aplican sus ocho pasos y el ledger queda íntegro. Dos
  agentes sobre el mismo archivo: uno se aplica y el otro recibe
  `SOURCE_CONTENT_DRIFT`.
- **Dos locks, dos alcances.** Uno sobre el ledger (`stateDir`) y otro sobre el
  directorio git del worktree. Dos coordinadores con ledgers distintos sobre el
  mismo worktree se excluyen entre sí (`WORKTREE_LOCK_TIMEOUT`). Sin el segundo
  lock, el cambio de uno se perdía con ambos ledgers diciendo `COMMITTED`.
- **La identidad está anclada.** Tras confirmar en su worktree, el siguiente
  paso del mismo agente da `HEAD_DRIFT` hasta que el coordinador reancla.
- **`dependsOn`.** Un paso espera a que otros pasos, de cualquier run, consten
  como `COMMITTED` en el ledger compartido.

## 3. Qué no garantiza

- **Solape entre worktrees.** Diez worktrees pueden cambiar el mismo archivo y
  los diez reciben `APPLIED`: cada uno escribe en su checkout. El conflicto
  aparece al integrar el segundo, y el runner no lo ve.
- **Orden de integración.** No hay cola ni rebase automático. Nadie obliga a
  los demás worktrees a rebasar sobre el commit verificado nuevo: sus contratos
  siguen siendo válidos sobre el baseline viejo.
- **Coordinación entre máquinas.** Los dos locks son locales.
- **Que compile.** El runner no compila ni ejecuta aserciones; eso es la
  compuerta de §6.

## 4. El kernel sale del código, no de unas carpetas

Nadie tiene que decir dónde está el núcleo. `scripts/impact_graph.py` lo deriva
de los imports del propio repositorio:

- **Puntos de entrada**: módulos del programa donde empieza el uso (scripts
  con `__main__`, `manage.py`, `wsgi.py`; en JS/TS, los módulos que nadie
  importa). Los tests no cuentan: ejercitan el código, no son sus usuarios.
- **Kernel**: módulos a los que llega (casi) todo punto de entrada. Romperlos
  deja el programa inutilizado. El umbral (0,9) admite algún punto de entrada
  que no pase por ahí.
- **Criticidad de un cambio**, por lo que lo alcanza y no por lo que hace:
  `KERNEL` (llegan todos los puntos de entrada), `SHARED` (la mitad o más),
  `LOCAL`, `ISOLATED`, o `BREAKS_IMPORT` si un import del proyecto que resolvía
  en el baseline deja de resolver en la punta de la rama.
- **Span**: cuántos puntos de entrada alcanzan el cambio, cuántos módulos
  dependen de él y a qué profundidad.
- **Trazas**: una cadena de imports por punto de entrada, desde éste hasta el
  archivo cambiado.
- **`unusable`**: un import roto está en el camino de todos los puntos de
  entrada. Ese cambio dejaría el programa sin poder arrancar.
- **Lo que el escaneo no ve se mide, no se oculta** (`resolution` y
  `blind_spots`): cada import cae en una categoría (resuelto, externo, del
  proyecto sin resolver, dinámico sin ruta literal, opcional por estar dentro
  de un `try/except ImportError`, ambiguo) y los que el escaneo no puede ver se
  listan con archivo y línea. Un kernel derivado con diez imports dinámicos sin
  resolver es más débil que uno derivado sin ninguno: ese número es parte del
  resultado. Python se lee con el módulo `ast` (los `import()` con ruta literal
  sí se resuelven) y los alias de `tsconfig.json`/`jsconfig.json` (`@/*`) se
  resuelven con su `paths`.

**Dos motores.** El escaneo integrado lee Python y JS/TS. Para cualquier otro
lenguaje, `devcicm/code-graph` hace la lectura y su `graph.json` se importa
(`--code-graph`, sólo baseline) o se le ejecuta sobre el baseline y sobre la
punta de cada rama (`--run-code-graph`, opcional porque ejecuta `node` y el
analizador). Con el grafo importado no hay punta de rama: nada se marca como
import roto, y así se dice.

## 5. De dónde sale el orden

No se adivina. `scripts/integration_order.py` combina tres fuentes:

1. **El kernel** (§4), derivado de los imports del baseline. Un cambio que lo
   toca va primero y se verifica solo: es la referencia sobre la que se
   revalidarán los demás. Validarlo al final sería un big-bang. Una rama con
   `unusable` se marca: la compuerta la va a rechazar, y hay que arreglarla
   antes de integrar nada.
2. **Restricciones declaradas** (`--before A,B`). Vienen del plan: las reglas
   de orden de `criterios.md` y los segmentos con dependencia.
3. **Acoplamiento detectado.** Archivos que dos ramas cambian a la vez
   (`overlap`) e identificadores que una rama empieza a usar y otra quita.
   Este último es un candidato: sólo el compilador lo confirma.

Orden resultante: una restricción declarada obliga a esperar; entre las que ya
pueden entrar, el kernel primero, luego las menos acopladas, luego por nombre.
Lotes: sólo comparten lote las ramas independientes de todas; las que tocan el
kernel, las que rompen un import, las acopladas y las que tienen una restricción
van solas, para que un rojo se atribuya sin buscar.

La simulación con `git merge-tree` dice de antemano en qué lote habrá conflicto
y sobre qué archivo. Escribe en un directorio de objetos desechable: el
repositorio no se toca.

## 6. La compuerta: compilar, afirmar, reanclar

Por cada lote, en el orden propuesto:

1. Rebasar las ramas del lote sobre el último commit verificado.
2. **Compilar.** Un identificador que una rama quita y otra usa, y el merge no
   ve, aparece aquí. Con telemetría del programa, `flows_for_changes` dice qué
   flujos dorados alcanza el lote (`telemetria-runtime.md`).
3. **Aserciones:** contrato de invariantes (`verify_invariants.py`), contratos
   de error y flujos dorados. Ver `aserciones.md`.
4. Smoke test de los flujos críticos.
5. **Verde:** ese commit es el nuevo baseline verificado; reanclar
   `lastVerifiedCommit` y los `expectedBeforeSha256` de los worktrees que
   quedan. **Rojo:** el lote es el culpable y el baseline no se mueve; si el
   lote tiene varias ramas, se abre y se repite entre ellas.

Los pasos 2–4 pueden ejecutarse con enforcement real mediante
`scripts/gate_runner.py`: sólo los comandos que el coordinador declaró en el
contrato (argv literal, timeout obligatorio), con los locks tomados, cada
resultado y el hash de su salida en el ledger. El gate nunca avanza el
baseline: con PASS decide el coordinador y reancla. No es un sandbox OS. Si la
compuerta se hace a mano, es exactamente la misma secuencia sin enforcement.

No se integra nada sin compilar. Cada lote es un eslabón de la cadena
P₀ → P₁ → … de `fundamentos.md` §2.

## 7. Uso

```bash
python scripts/integration_order.py --repo <worktree> --baseline <OID> \
  --branches feat/agent0,feat/agent1,feat/agent2 \
  --before feat/agent2,feat/agent0
```

La salida es una **propuesta**: `kernel` (el derivado del baseline, con sus
puntos de entrada), `impact` (por rama: criticidad, span, trazas, imports
rotos), `order`, `batches`, `reasons`, `simulation` y `gate`. El coordinador la
aprueba y ejecuta la integración.

Complementos opcionales:

- `--core-paths archivo`: globs (uno por línea) que se **suman** al kernel
  derivado, para lo que un import estático no alcanza a ver.
- `--graph archivo.json`: un analizador externo aporta el grafo,
  `{"edges": [[importer, imported], ...], "entrypoints": [...]}`. Sustituye el
  escaneo del baseline.
- `--code-graph graph.json`: el `graph.json` de `devcicm/code-graph`
  (`analyze.mjs --out graph.json --externals`). Cualquier lenguaje que él lea
  (C#, Java, Go, Rust, PHP…). Sólo baseline: nada se marca como import roto.
- `--run-code-graph ruta/a/analyze.mjs`: ejecuta code-graph sobre el baseline y
  sobre la punta de cada rama (ejecuta `node` y ese analizador). Ahí sí hay
  puntas de rama y se evalúan los imports rotos. Opcional, y el único lugar de
  estos scripts donde se lanza un programa.
- `--kernel-threshold`: cuota de puntos de entrada que deben llegar a un
  módulo para que sea kernel (0,9 por defecto).

Para mirar sólo el kernel, o un cambio concreto sin toda la integración:

```bash
python scripts/impact_graph.py --repo <directorio> --change src/kernel/engine.py
python scripts/impact_graph.py --graph grafo.json --change src/core/api.js
python scripts/impact_graph.py --code-graph graph.json        # cualquier lenguaje de code-graph
python scripts/impact_graph.py --repo <directorio> --run-code-graph ../code-graph/analyze.mjs
```

## 8. Límites

- Es un plan, no una cola: no rebasa, no fusiona ni compila.
- El kernel del escaneo integrado es una estimación mínima: lo que no ve está
  contado en `resolution` y listado en `blind_spots`, no escondido.
- Con `--code-graph`, quien resuelve es code-graph: su `warnings` dice lo que
  se saltó, y sin `--externals` deja fuera todo import que no resuelve (se
  avisa en `limitations`).
- Dos archivos con el mismo nombre de módulo no se resuelven: se cuentan como
  import sin resolver, no se elige uno.
- Lo marcado `export-ignore` en `.gitattributes` no entra en el grafo.
- Un módulo es crítico por lo que lo alcanza, no por lo que el cambio le hace.
  Sólo la compuerta dice si rompe.
- Un import nuevo que no resuelve se lista aparte (`new_unresolved_imports`):
  puede ser un import opcional guardado con `try/except ImportError`, y el
  escaneo de texto no distingue una cosa de la otra.
- `b_starts_using_what_a_removes` / `a_starts_using_what_b_removes` son heurísticas textuales: dan candidatos, no conflictos
  confirmados.
- Que una rama fusione limpio no dice que compile.
- La simulación necesita git ≥ 2.40 (`merge-tree --merge-base`); con menos,
  `simulation` sale `NOT_TESTED` y el orden se apoya sólo en §5.
