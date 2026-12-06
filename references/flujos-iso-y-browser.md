# Flujos de lógica de negocio, catálogo de servicios, browser-use E2E, recursos faltantes e ISO/IEC 25010

Este anexo normativo formaliza las reglas operativas de Teseo para sistemas con múltiples flujos de negocio, servicios internos/externos, validación estricta FE ↔ BE, comprobación agéntica de navegador con captura de consola, compuerta de autorización ante recursos faltantes y alineación del ciclo de vida completo con **ISO/IEC 25010**.

Verificador ejecutable de referencia: `scripts/workflow_check.py` (esquema `teseo-workflow-registry-v1`, stdlib puro, pasivo por defecto).

---

## 1. Registro y reproducción de múltiples flujos de lógica de negocio

Cuando un proyecto, workspace o sistema expone múltiples flujos de negocio (por ejemplo: autenticación con emisión/validación de tokens, cobro/pago con persistencia en BD, procesamiento por tópicos/eventos o múltiples workspaces/APIs), **no basta probar endpoints aislados**.

Cada flujo debe registrarse en `workflows[]` con:

- `id`, `name`, `domain` (o tópico), `workspace` y `expectedFinalState`.
- `isolation`: mecanismo que evita interferencias entre flujos o sesiones (p. ej. `stateless-bearer-token`, `isolated-sqlite-fixture`, `dedicated-event-topic`).
- `preconditions[]`: estado inicial requerido antes de ejecutar el flujo.
- `steps[]`: secuencia ordenada de pasos (`ui_form`, `api`, `controller`, `persistence`, `event`, `browser_action`), cada uno enlazado a un `serviceId` declarado.
- `extract` y plantillas `{{var}}` para reproducir encadenamientos reales en loopback (`--base-url`), redactando automáticamente secretos (`token`, `password`, `secret`, `auth`, `cookie`) en los reportes.

Un registro con `workflows[]` vacío o pasos sin `serviceId` declarado es `BLOCKED`. Una ejecución con cero pasos comprobados es `UNVERIFIED`.

---

## 2. Paridad estricta FE ↔ BE: formularios, esquemas, tipado y configuración

Todo paso que cruce la frontera cliente/formulario ↔ endpoint/controlador debe declarar y reconciliar:

- `formSchema` (campos y tipos emitidos por el formulario/frontend) frente a `requestSchema` (campos y tipos exigidos por el backend):
  - Todo campo requerido por `requestSchema` debe existir en `formSchema` con tipo estrictamente compatible (`string`, `integer`, `number`, `boolean`, `array`, `object`, `null`; `boolean` jamás es `integer`, `float` jamás es `integer`).
  - Todo campo sobrante no declarado en el esquema del backend se marca como `FORM_EXTRA_UNDECLARED_FIELD`.
- `consumerExpectedFields` frente a `responseSchema`: todo campo esperado por el consumidor debe existir en la respuesta con tipo compatible.
- `requiredEnvVars`: configuraciones y variables de entorno necesarias por servicio y por paso, verificadas por presencia de clave sin exponer valores secretos (`environment_probe.py --check-safe-env` y `workflow_check.py --env-keys`).

---

## 3. Catálogo obligatorio de servicios internos y externos

Los contratos de servicio **no son el objetivo que el refactor cambia**, sino el **oráculo de punto a punto al compilar y arrancar** que demuestra que, tras el refactor, el sistema sigue conservando el mismo comportamiento (*¿sigue siendo el mismo barco de Teseo?*).

Todo servicio que participe en un flujo se registra en `services[]` indicando `kind` (`internal` | `external`) y `category` (`api`, `business_logic`, `billing`, `auth`, `cloud`, `storage`, `messaging`, `worker`, `ui`):

- **`internal`**: servicios de API, lógica de negocio (p. ej. facturación, cobros, autenticación), workers o almacenamiento propios del repositorio/workspace.
- **`external` o `category: "cloud"`**: servicios de terceros o nube (pasarelas, SaaS, buckets, auth/correo en la nube, brokers externos). **Todo servicio `external` o `cloud` exige `isolationPolicy`** (p. ej. `mock`, `sandbox`, `stub`, `local-emulator`). Sin política de aislamiento → `BLOCKED` (`EXTERNAL_SERVICE_WITHOUT_ISOLATION_POLICY`).

Durante una reproducción loopback (`--base-url`), `workflow_check.py` rechaza llamadas vivas a servicios `external` o `cloud` salvo bandera explícita `--allow-external`.

### Notas operativas de Frontend y renovación de entornos
- **Tokens CSS dependientes de ámbito (`var()`):** sustituir un literal de color por un token redefinido por temas/selectores alcanzables no es refactor puro; exige oráculo de estilos computados.
- **Contratos ocultos en tests (`!important` y `className`):** comprobar tests antes de retirar `!important` o añadir clases utilitarias; si el elemento ya tiene clase/regla propia, el estilo va en su regla.
- **Huellas de flujo `browser-use`:** mantener separadas `referenceFingerprints` (`referenceSource`) de `observedFingerprints` (`observedSource`) para impedir comparaciones contra sí mismo (`BROWSER_FINGERPRINT_SELF_COMPARISON`).
- **Renovación limpia de versiones viejas de Teseo:** reemplazar la skill desde `dist/refactor-codebase`, verificar `sha256sum -c MANIFEST.sha256` y `python scripts/version_audit.py --self-check` (alcance `INSTALLED_PACKAGE`), mantener `stateDir` en ruta duradera (nunca `%TEMP%` ni `/mnt/c` en WSL) y rehidratar solo con `teseo_state.py brief --max-bytes`.

---

## 4. Declaración explícita de permitido, prohibido y deuda técnica

Todo registro exige un bloque `governance`:

- `permitted[]`: acciones, flujos y cambios expresamente permitidos dentro del alcance.
- `prohibited[]`: acciones expresamente prohibidas (p. ej. modificar esquemas de producción, alterar contratos públicos sin compatibilidad, tocar módulos fuera del alcance).
- `technicalDebt[]`: deuda técnica conocida que no se resuelve en el changeset actual; cada entrada debe declarar `id`, `area`, `description`, `impact` y `mitigationPlan`.

La omisión de `permitted` o `prohibited`, o una entrada incompleta de `technicalDebt`, bloquea la validación (`BLOCKED`).

---

## 5. Verificación agéntica `browser-use` E2E y captura obligatoria de consola

Cuando un flujo tiene interfaz web interactiva (`requiresBrowserE2E: true`), la comprobación E2E debe ejecutarse mediante un agente con navegador real (`browser-use`, Playwright, Puppeteer, Chrome DevTools o equivalente) — **nunca sustituido por `curl` o peticiones HTTP sin motor JS/DOM**.

La evidencia (`--browser-evidence`) se valida contra las siguientes reglas no negociables:

1. `tool` debe corresponder a un navegador/driver real (`BROWSER_TOOL_NOT_REAL_BROWSER` si se intenta sustituir por `curl`).
2. `consoleCaptureEnabled: true` y `networkCaptureEnabled: true` son obligatorios (`BROWSER_CONSOLE_CAPTURE_DISABLED` / `BROWSER_NETWORK_CAPTURE_DISABLED`).
3. `visitedUrls[]` y `actions[]` no pueden estar vacíos.
4. Cualquier error en `consoleErrors[]` (salvo patrón explícitamente justificado en `allowedConsolePatterns[]` con `pattern` y `reason`), cualquier excepción no capturada en `pageErrors[]`, cualquier recurso/petición fallida (`4xx`/`5xx`) en `failedRequests[]` o cualquier aserción fallida en `domAssertions[]` produce **`BLOCKED`** para forzar su corrección antes de avanzar.

---

## 6. Compuerta de recursos faltantes (`RESOURCE_MISSING_ASK_PERMISSION`)

Si el flujo o la verificación requiere una herramienta, runtime, librería o recurso ausente (por ejemplo `browser-use`, `playwright`, navegador Chromium, `node`, un fixture o una variable de entorno), Teseo aplica una regla estricta:

1. Comprobar de forma **pasiva** (`workflow_check.py --check-resources` con `requiredResources[]`), sin descargar ni instalar nada automáticamente.
2. Si falta cualquier recurso: devolver `BLOCKED` (`RESOURCE_MISSING_ASK_PERMISSION`) con `permissionRequest` detallando qué falta, para qué se requiere y cómo obtenerlo.
3. **Detener la ejecución y pedir permiso explícito al dueño** para obtenerlo/instalarlo, o permitir que el dueño lo instale. Prohibido auto-instalar en silencio y prohibido fingir `VERIFIED` omitiendo la comprobación.

---

## 7. Alineación de todo el ciclo de vida de software con ISO/IEC 25010

> **Cláusula de honestidad:** No existe una norma ISO exclusiva para refactorización de código. Teseo alinea operativamente todo su ciclo de vida (greenfield y brownfield) con el modelo de calidad de producto **ISO/IEC 25010** y toma como referencia de estructura de procesos el ciclo de vida **ISO/IEC/IEEE 12207**. Esta alineación es disciplina de ingeniería verificable, **no** constituye certificación ISO acreditada ni sustituye auditorías formales de terceros.

| Fase del ciclo de vida Teseo | Característica / Subcaracterística ISO/IEC 25010 | Evidencia y controles ejecutables en Teseo |
|---|---|---|
| **Fase 0A–0B** (Discovery y Arqueología AS-IS) | **Analizabilidad** (Mantenibilidad) y **Compatibilidad** | `discover.py`, `version_audit.py`, `impact_graph.py`, `ARQUITECTURA-AS-IS.md`, catálogo de servicios internos/externos |
| **Fase 0C–0D** (Salud pre-refactor y Entorno E(P)) | **Fiabilidad** (Madurez, Tolerancia a fallos) y **Seguridad** | `git_guard.py --require-clean`, `environment_probe.py --check-safe-env`, compuerta `RESOURCE_MISSING_ASK_PERMISSION` |
| **Fase 0E–0G** (Segmentación, Custodia Git y Jugadas) | **Modularidad** y **Modificabilidad** (Mantenibilidad) | `path_policy.py`, `RUN-CONTRACT.json`, `integration_order.py`, bloque `governance` (permitido, prohibido, deuda técnica) |
| **Fase 1** (Deconstrucción y Golden Master) | **Adecuación Funcional** (Completitud, Corrección) y **Testabilidad** | `verify_invariants.py`, `contract_check.py`, `workflow_check.py` (flujos de negocio, paridad FE↔BE y tipado estricto) |
| **Fase 2–3** (Auditoría de 77 criterios y Plan) | **Mantenibilidad** (Modularidad, Reusabilidad, Analizabilidad, Modificabilidad, Testabilidad) | `references/criterios.md` (77 criterios inmutables), clasificación `PURE_REFACTOR`, trazabilidad de deuda técnica |
| **Fase 4** (Ejecución incremental y Compuertas) | **Modificabilidad**, **Testabilidad**, **Fiabilidad** y **Usabilidad/Integridad UI** | `teseo_runner.py` (`WRITE`/`CREATE`/`RECOVER`), `gate_runner.py`, `workflow_check.py` (`--base-url` + `--browser-evidence` con captura de errores de consola), `teseo_state.py` |
| **Fase 5** (Evaluación externa, AS-BUILT y Cierre) | **Analizabilidad**, **Fiabilidad** y **Adecuación Funcional** | `process_trace.py --evaluator-dir`, `INVENTARIO-PIEZAS.jsonl` (incluyendo manifiesto `UNUSED`), `ARQUITECTURA-AS-BUILT.md`, marcadores epistémicos |
