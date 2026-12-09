<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/opl-release-logo-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/opl-release-logo.webp" />
    <img src="assets/branding/opl-release-logo.webp" alt="OPL Release logo" width="132" decoding="async" />
  </picture>
</p>

<p align="center"><strong>English</strong> | <a href="./README.zh-CN.md">简体中文</a></p>

<h1 align="center">OPL Release</h1>

<p align="center"><strong>Horizontal release control plane, immutable channel snapshots, and qualification-bound promotion for One Person Lab.</strong></p>

OPL Release is the horizontal release control plane for One Person Lab products (`1.0.0` version epoch). It provides reusable GitHub Actions workflows, protocol-based observation and dispatch, content-addressed channel snapshots, qualification-bound Canary-to-Stable promotion and rollback, shared release-note generation, and reusable zero-disclosure static checks.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/opl-release-overview-dark.webp" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/opl-release-overview.webp" />
    <img src="assets/branding/opl-release-overview.webp" alt="OPL Release Horizontal Release Control Plane Overview" width="100%" decoding="async" loading="lazy" />
  </picture>
</p>

## Separation of Duties

| Repository | Responsibility | Authority |
| --- | --- | --- |
| `one-person-lab` | OPL Framework v2 runtime | Local `opld`, `opl.db`, Pack/Workspace/Connect/Runway/Ledger, and `publish-framework.yml` |
| `opl-catalog` | Read-only software catalog | Static consumer package index (`catalog-index.json`), allowlists, public keys, and SLSA provenance |
| `opl-release` | Horizontal release platform | `.opl-release.json` fleet protocol, `opl.release-receipt.v1`, reusable workflows, channel snapshots, and fleet observation |
| Product owner repositories | Product build & publication | Product source, release artifacts, product-specific qualification, and owner-side publication authority |

OPL Release observes and coordinates owner repositories without taking over product implementation, package trust policy, or owner publication authority.

## Core Principles

- **Zero product hardcoding**: Channel probes and lane summaries dispatch strictly by declared protocol (`oci`, `github_release`, `github_prerelease`, `sparkle_appcast`) and standard receipts rather than branching on `product_id`.
- **One daily controller with forward compatibility**: `control-daily-releases.yml` coordinates scheduled preparation and owner dispatch. Entries marked `observe_only` remain observable while excluded from dispatch and mutation.
- **Released tooling at the boundary**: `opl.package.v2` publication uses the released `opl` CLI rather than checking out Framework internals.
- **Promote the exact same bytes**: Canary qualification and Stable promotion target immutable snapshots under `channels/snapshots/`. Promotion atomically advances a channel pointer without rebuilding or replacing the snapshot digest.

## Channel Lifecycle

`publish-channel-snapshot` records a content-addressed snapshot under `channels/snapshots/` and updates the Canary pointer. Qualification is bound to that exact digest via `emit-channel-qualification`. Stable promotion requires all three qualification gates (`clean_vm_install_login`, `ui_all_pages_walkthrough`, `ux_cognitive_review`), after which `promote-channel` advances Stable to the qualified snapshot. `rollback-channel` restores a channel pointer to a prior immutable snapshot.

## Shared Release Notes & Zero-Disclosure Scanner

- **`scripts/release-note-writer/`**: Generates audience-tailored GitHub Release notes alongside concise Sparkle 2 macOS appcast update notes (`--release-notes-file`) from one verified product release context.
- **`scripts/public-disclosure-check.mjs`**: Zero-dependency static scanner that blocks accidental personal filesystem paths, credential-shaped tokens, and caller-specified private identifiers before publication.

## Quick CLI Usage

```bash
PYTHONPATH=src python3 -m opl_release validate --fleet fleet.json
PYTHONPATH=src python3 -m opl_release observe --fleet fleet.json --output fleet-report.json
node scripts/public-disclosure-check.mjs --root .
```

See [architecture](docs/architecture.md), [naming and versioning standard](docs/naming-and-versioning.md), [migration and cutover](docs/migration-cutover.md), and the [release-note writer guide](scripts/release-note-writer/README.md).
