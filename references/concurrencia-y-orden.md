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
  compuerta de §5.

## 4. De dónde sale el orden

No se adivina: se deriva de tres fuentes, que combina
`scripts/integration_order.py`.

1. **Restricciones declaradas** (`--before A,B`). Vienen del plan: las reglas
   de orden de `criterios.md` y los segmentos con dependencia.
2. **El núcleo** (`--core-paths`). Lo que el AS-IS identifica como módulos de
   alto fan-in: el kernel y los cores del sistema. Un cambio que lo toca va
   primero y se verifica solo, porque es la referencia sobre la que se
   revalidarán todos los demás. Validarlo al final sería un big-bang.
3. **Acoplamiento detectado.** Archivos que dos ramas cambian a la vez
   (`overlap`) e identificadores que una rama empieza a usar y otra quita
   (`usesRemoved`). Este último es un candidato: sólo el compilador lo confirma.

Orden resultante: restricciones declaradas → núcleo → menos acopladas →
nombre. Lotes: sólo comparten lote las ramas independientes de todas; las que
tocan el núcleo, las acopladas y las que tienen una restricción van solas, para
que un rojo se atribuya sin buscar.

La simulación con `git merge-tree` dice de antemano en qué lote habrá conflicto
y sobre qué archivo. Escribe en un directorio de objetos desechable: el
repositorio no se toca.

## 5. La compuerta: compilar, afirmar, reanclar

Por cada lote, en el orden propuesto:

1. Rebasar las ramas del lote sobre el último commit verificado.
2. **Compilar.** Un `usesRemoved` que el merge no ve aparece aquí.
3. **Aserciones:** contrato de invariantes (`verify_invariants.py`), contratos
   de error y flujos dorados. Ver `aserciones.md`.
4. Smoke test de los flujos críticos.
5. **Verde:** ese commit es el nuevo baseline verificado; reanclar
   `lastVerifiedCommit` y los `expectedBeforeSha256` de los worktrees que
   quedan. **Rojo:** el lote es el culpable y el baseline no se mueve; si el
   lote tiene varias ramas, se abre y se repite entre ellas.

No se integra nada sin compilar. Cada lote es un eslabón de la cadena
P₀ → P₁ → … de `fundamentos.md` §2.

## 6. Uso

```bash
python scripts/integration_order.py --repo <worktree> --baseline <OID> \
  --branches feat/agent0,feat/agent1,feat/agent2 \
  --core-paths nucleo.txt --before feat/agent2,feat/agent0
```

`nucleo.txt` lleva un glob por línea (`kernel/**`, `cores/**`). La salida es
una **propuesta** con sus razones: `order`, `batches`, `reasons`, `simulation`
y `gate`. El coordinador la aprueba y ejecuta la integración.

## 7. Límites

- Es un plan, no una cola: no rebasa, no fusiona ni compila.
- Núcleo es sólo lo declarado. Code Graph puede aportarlo como observación.
- `usesRemoved` es una heurística textual: da candidatos, no conflictos confirmados.
- Que una rama fusione limpio no dice que compile.
- La simulación necesita git ≥ 2.40 (`merge-tree --merge-base`); con menos,
  `simulation` sale `NOT_TESTED` y el orden se apoya sólo en §4.
