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
2. **Automated Conventional Commits SemVer Bumping**:
   - Release automation computes the next version from non-merge commits affecting delivery paths since the last published source commit:
     - Any commit matching `^feat(?:\([^)]+\))?!?:` -> bump **`MINOR + 1`** and reset **`PATCH = 0`** (`a.(b+1).0`).
     - Other commits (`fix:`, `perf:`, `refactor:`, `chore:`, `docs:`, etc.) -> bump **`PATCH + 1`** (`a.b.(c+1)`).
   - **`MAJOR` bumps remain strictly manual**: graduation from `0.x.y -> 1.0.0` or breaking upgrades `1.x.y -> 2.0.0` are declared explicitly by maintainers in the version descriptor or manual dispatch/tag; automation MUST preserve any manually pre-bumped higher version rather than overriding it.
   - **Monotonicity & no empty releases**: Versions MUST strictly advance and never regress. Never cut empty or no-op releases solely to change version numbers; apply graduations naturally on each repository's next real release.
3. **Lifecycle graduation (`0.x.y` -> `1.0.0`) & No `v0.*` Ceilings**:
   - Use `0.x.y` during active pre-GA iteration, and graduate a product to `1.0.0` once it reaches sustained production maturity instead of accumulating high `0.9.99+` or `0.1.99+` chains (current GA graduation candidates: `opl-netfleet`, `one-person-lab-cloud`, `opl-fleet-cockpit`, `opl-flow`).
   - All release workflows, self-updaters, manifest validators, and deployment gates MUST accept any valid SemVer tag matching `^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$` and MUST NOT hardcode `v0.*` ceilings.
4. **All single-product repositories use `vX.Y.Z` tags**:
   - Every single-product repository (including `one-person-lab` / OPL Framework) MUST tag new releases cleanly as plain `vMAJOR.MINOR.PATCH` (`vX.Y.Z`), with zero repo-specific tag prefixes.
   - Historical `framework-v*` releases in `one-person-lab` remain readable for backwards compatibility only.
5. **Single version truth per repository & independent version trains**:
   - Repositories delivering multiple surfaces (e.g., `photo-steward` publishing both `opl.package.v2` and macOS DMG, or `opl-netfleet` publishing OpenWrt packages and macOS DMG) MUST synchronize all surface manifests from one canonical version on each release.
   - Unify versioning rules across the ecosystem rather than forcing unrelated products onto identical version numbers.
