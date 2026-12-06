# Checklist de Cierre Local — Teseo `2.5.1-rc.1`

Estado actual: **candidato local en `feat/teseo-v2.5.1`** (sin `git push` y sin promoción de `2.5.1-rc.1` -> `2.5.1` estable hasta autorización explícita del titular).

## Verificaciones completadas en local
- [x] `references/criterios.md` inmutable (`0` bytes de diff vs `v2.5.0`).
- [x] 10 Claves Obligatorias empaquetadas en `references/claves-obligatorias.md` y referenciadas en `SKILL.md`.
- [x] Suite completa en verde en **Windows nativo** y **WSL (`Ubuntu-22.04`)**.
- [x] Paquete determinista `dist/refactor-codebase-v2.5.1-rc.1.zip` verificado con `MANIFEST.sha256` y `INSTALLED_PACKAGE: PASS` en `C:\Users\Carlos Ivan\.claude\skills\refactor-codebase`.
- [x] Piloto en campo ejecutado sobre copia aislada `B:\ans-teseo-piloto` con evaluador externo de solo lectura (`B:\ans-teseo-eval\EVAL-VERDICT.json`), 0 ciclos top-level y 599/599 pruebas en verde.
- [x] Extensiones de gobernanza integradas: `git_guard.py windows-custody` (techo `PARTIAL` explícito), `migration_audit.py` (expand-contract BD) y `security_slo_audit.py` (secretos pasivos, lockfiles/SBOM, CI/CD, feature flags y presupuestos SLO/SLI).

## Pendiente únicamente bajo autorización explícita del titular
- [ ] Revisar notas de `docs/BITACORA-2026-12-05.md`.
- [ ] Promover `VERSION.json` de `2.5.1-rc.1` -> `2.5.1` (y sincronizar `MANIFEST.sha256`).
- [ ] Ejecutar `git push` de `feat/teseo-v2.5.1` y crear tag `v2.5.1` si se aprueba.
