# OPL Package ID & Versioning Standard

This document defines the canonical naming and semantic versioning rules for the One Person Lab (OPL) ecosystem.

## 1. Software Catalog Package IDs (`gaofeng21cn/opl-catalog`)

### Rules for New Packages

1. **Concise semantic `kebab-case`**: Every newly registered `package_id` MUST use 2 to 4 descriptive lowercase hyphen-separated words matching:
   ```regex
   ^[a-z][a-z0-9]{1,}(?:-[a-z0-9]+){1,3}$
   ```
2. **No new opaque abbreviations**: Do not introduce new 2- or 3-letter acronym IDs (such as `obf` or `occ`) or redundant `-workflow` suffixes.
3. **Layer-based `opl-` prefix boundary**:
   - **Use `opl-*`** for horizontal platform capabilities, core extensions, and standalone multi-machine tools (e.g., `opl-flow`, `opl-persona`, standalone `opl-netfleet`, `opl-fleet-bridge`, `opl-fleet-cockpit`).
   - **Omit `opl-`** for domain applications, skills, and specialized agents (e.g., `photo-steward`, `kindle-pilot`, `kvm-bridge`, `rednote-steward`).

### Backwards-Compatibility Grandfathering

- Existing published IDs (`mag`, `mas`, `obf`, `occ`, `oma`, `rca`, `agent-old-photo-workflow`) are **frozen immutable** to protect installed user environments, `opl pack` state, and GHCR OCI package history (`ghcr.io/gaofeng21cn/one-person-lab-packages/<package_id>`).
- User-facing titles are normalized via `presentation.display_name_i18n` / `identity.name` rather than breaking package IDs.
- Automated enforcement lives in `gaofeng21cn/opl-catalog` (`scripts/validate-catalog.mjs`).

---

## 2. Versions & Git Release Tags (All Fleet Products & Packages)

1. **Pure SemVer 2.0 (`MAJOR.MINOR.PATCH`)**:
   - All `opl.package.v2` manifests, `opl-catalog` `v2_release.version` entries, and product `product-version.json` / `package.json` / `pyproject.toml` descriptors MUST use strict numeric `MAJOR.MINOR.PATCH` (no `CalVer` dates, no `v` prefix inside JSON version fields).
2. **Lifecycle graduation (`0.x.y` -> `1.0.0`)**:
   - Use `0.x.y` during active pre-GA iteration.
   - Graduate a product to `1.0.0` once it reaches sustained production maturity instead of accumulating high `0.9.99+` patch chains.
3. **Single-product repositories use `vX.Y.Z` tags**:
   - Single-product repositories MUST tag releases cleanly as `vMAJOR.MINOR.PATCH` (`vX.Y.Z`).
   - Scoped tag prefixes (e.g., `framework-v0.3.39` in `one-person-lab`) are permitted **only** in multi-artifact repositories that publish distinct release trains from one repository.
4. **Single version truth per repository**:
   - Repositories delivering multiple surfaces (e.g., `photo-steward` publishing both `opl.package.v2` and macOS DMG, or `opl-netfleet` publishing OpenWrt packages and macOS DMG) MUST synchronize all surface manifests from one canonical version on each release.
