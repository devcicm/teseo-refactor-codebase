# Telemetría del programa como evidencia (etapa de runtime)

El grafo estático no ve lo que se teje en ejecución: inyección de dependencias,
reflection, getattr, HTTP entre servicios. Un volcado de spans de
OpenTelemetry con atributos de código sí. `scripts/telemetry.py` lo importa en
sólo lectura y produce tres cosas:

1. **Aristas de runtime**: `caller -> callee` cuando el padre y el hijo de una
   traza viven en archivos distintos y ambos llevan `code.filepath`. Cruzadas
   contra el grafo estático (`--static`), las que faltan ahí son
   `runtime_only`: los puntos ciegos del estático, ahora con evidencia de
   ejecución.
2. **Cobertura por flujo**: el span raíz nombra el flujo (`GET /orders`) y el
   nombre baja por la cadena de padres a cada archivo que la traza tocó.
   Con `--change archivo`, `flows_for_changes` dice qué flujos dorados debe
   correr la compuerta del lote — exactos, no todos.
3. **Pin de build**: `build.id` o `service.version`. Mezclar builds en el
   volcado (o spans sin ninguno) pone el informe en `UNVERIFIED`: no se sabe
   qué versión produjo la evidencia.

## Formato de entrada

JSON: `{"spans": [...]}` o lista plana. Cada span necesita `spanId` único,
`name`, y opcionalmente `parentSpanId` y `attributes`. Atributos leídos:
sólo `code.filepath`, `code.function`, `build.id`, `service.version`. Todo lo
demás — tokens, sentencias SQL, payloads — se ignora sin parsearlo: los spans
cargan secretos y la evidencia no debe convertirlos en fugas.

```json
{"spans": [
  {"spanId": "r", "name": "GET /orders", "attributes": {"code.filepath": "api.py", "build.id": "b42"}},
  {"spanId": "c", "name": "db.query", "parentSpanId": "r",
   "attributes": {"code.filepath": "orders.py", "build.id": "b42"}}
]}
```

```bash
python scripts/telemetry.py --spans spans.json --static edges.json --change src/orders.py
```

## Cómo entra al protocolo

- **Antes de integrar un lote**: `flows_for_changes` selecciona los flujos
  dorados de la compuerta; el coordinador los declara en el contrato de la
  compuerta (`gate_runner.py`) como argv concretos.
- **Puntos ciegos con evidencia**: una arista `runtime_only` entra al
  inventario como pieza `EVIDENCE` (con el volcado como fuente y su hash), y
  alimenta `blind_spots` de la siguiente planificación.
- El evaluador puede re-derivar: el volcado es un archivo de entrada como
  cualquier otro; su hash queda en la traza del proceso.

## Límites

- **Muestreo**: la ausencia de un span no demuestra ausencia de dependencia.
  Las aristas de runtime son prueba mínima de existencia, nunca catálogo
  exhaustivo; `runtime_only` vacío no significa "el estático está completo".
- **Pin de build**: sin `build.id`/`service.version` en los spans, la mezcla de
  versiones hace el informe `UNVERIFIED` — y la mezcla silenciosa es el error
  clásico: evidencia del baseline validating la punta.
- **Sin atributos de código no hay nada que importar**: si tu servicio no
  emite `code.*`, esta etapa no arranca; instrumentar es decisión del
  proyecto, no de la skill.
- La telemetría es **observación, nunca autorización**: una arista de runtime
  no autoriza escritura ni aprueba un paso — igual que code-graph.
- Los spans de producción pueden revelar rutas y nombres internos: el volcado
  se trata como dato no confiable y se guarda fuera del worktree, en el
  directorio de control.
