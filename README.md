<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/opl-release-logo-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/opl-release-logo.png" />
    <img src="assets/branding/opl-release-logo.png" alt="OPL Release logo" width="132" />
  </picture>
</p>

# OPL Release (`gaofeng21cn/opl-release`)

OPL Release is the horizontal release control plane for One Person Lab products. It provides reusable GitHub Actions, protocol-based observation and dispatch, immutable channel snapshots, qualification-bound promotion and rollback, and shared release-note generation. The repository is in the `1.0.0` version epoch.

## Separation of Duties

| Repository | Responsibility | Authority |
| --- | --- | --- |
| [`one-person-lab`](https://github.com/gaofeng21cn/one-person-lab) | OPL Framework v2 runtime | Local `opld`, `opl.db`, Pack/Workspace/Connect/Runway/Ledger and its own `publish-framework.yml` |
| [`opl-catalog`](https://github.com/gaofeng21cn/opl-catalog) | Read-only software catalog | Static consumer package index (`catalog-index.json`), allowlists, public keys and SLSA provenance attestation |
| [`opl-release`](https://github.com/gaofeng21cn/opl-release) | Horizontal release platform | `.opl-release.json` and legacy fleet protocol, `opl.release-receipt.v1`, reusable workflows, candidate control, channel snapshots and read-only fleet dashboard |
| Product owner repositories | Product build and publication | Product source, release artifacts, product-specific qualification and owner-side publication authority |

OPL Release observes and coordinates owner repositories. It does not take ownership of product implementation, package trust policy or owner publication authority.

## Core Principles

- **Zero product hardcoding.** Channel probes and lane summaries dispatch by declared protocol (`oci`, `github_release`, `github_prerelease`, `sparkle_appcast`) and standard receipts. They do not branch on `product_id` or maintain product-specific probe code.
- **One daily controller with forward compatibility.** `control-daily-releases.yml` owns scheduled preparation and owner dispatch. A fleet entry marked `observe_only` remains eligible for observation while being excluded from dispatch and mutation. This lets products such as `opl-cloud` move to the forward pipeline before enabling centralized dispatch. Owner repositories retain publication authority.
- **Released tooling at the boundary.** `opl.package.v2` publication uses the released `opl` CLI instead of checking out Framework internals or pinning pre-v2 tooling commits.
- **Promote the same bytes.** Canary qualification and Stable promotion point to immutable snapshots under `channels/snapshots/`. Promotion changes a channel pointer and does not rebuild or replace the snapshot digest.

## Channel Lifecycle

`publish-channel-snapshot` records a content-addressed snapshot under `channels/snapshots/` and can update the Canary pointer. Qualification is bound to that snapshot by `emit-channel-qualification`. Stable promotion requires all three qualification gates: `clean_vm_install_login`, `ui_all_pages_walkthrough` and `ux_cognitive_review`. `promote-channel` then atomically advances the Stable pointer to the already-qualified snapshot with the same digest. `rollback-channel` restores a channel pointer to a previous immutable snapshot.

The weekly promotion workflow coordinates snapshot selection, clean-VM installation and login, the full UI walkthrough, UX review, qualification receipt generation and same-digest promotion. A dry run validates the path without pushing the Stable pointer.

## Unified Release Notes

`scripts/release-note-writer/` is the shared release-note generation surface for the product family:

- `generate-product-notes.mjs` gathers product release context and produces full GitHub Release notes plus concise Sparkle 2 appcast update notes.
- `writer.mjs` owns the shared provider policy and fallback transport used by the generator and compatible aggregators.

The Sparkle notes are passed to Sparkle 2 `generate_appcast.sh` through `--release-notes-file`, so GitHub Releases and macOS appcast entries use the same generated product context with audience-appropriate detail.

## Quick CLI Usage

```bash
PYTHONPATH=src python3 -m opl_release validate --fleet fleet.json
PYTHONPATH=src python3 -m opl_release observe --fleet fleet.json --output fleet-report.json
PYTHONPATH=src python3 -m opl_release emit-receipt --subject-id opl-netfleet --lane macos-candidate --stage candidate_built --version 0.9.32 --tag v0.9.32 --output release-receipt.json
```

See [architecture](docs/architecture.md), [naming and versioning standard](docs/naming-and-versioning.md), [migration and cutover](docs/migration-cutover.md), and the [release-note writer guide](scripts/release-note-writer/README.md).
