# OPL Release Architecture

## Three Orthogonal Responsibilities

1. **`one-person-lab` (OPL Framework v2)**: Owns the local runtime (`opld`, `opl.db`, Pack/Workspace/Connect/Runway/Ledger) and its own `publish-framework.yml`. It is a peer product inside `fleet.json`, not the family DevOps controller.
2. **`opl-catalog` (Software Catalog Trust Root)**: Owns consumer-facing package metadata (`catalog-index.json`, descriptors, allowlists, signing public keys, and SLSA build provenance). It carries zero cross-repo write secrets.
3. **`opl-release` (Horizontal Release Platform)**: Owns unified release configuration (`opl.release.v1`), standard lane receipts (`opl.release-receipt.v1`), the canonical [naming and versioning standard](naming-and-versioning.md), reusable release workflows, and candidate freeze/resume automation.

## Zero-Hardcoding Protocol Model

`opl_release.observe` never branches on `subject_id` or `product_id`. Every lane resolves through two uniform abstractions:

1. **Standard Receipt (`opl.release-receipt.v1`)**: Any owner workflow (macOS candidate build, OpenWrt build, Cloud production deployment, clean-VM qualification) emits a uniform `release-receipt.json` artifact named `opl-release-receipt-<subject_id>-<lane>-<run_id>`.
2. **Protocol Probes (`opl_release.probes`)**: Channel verification dispatches strictly on `channel.kind`:
   - `oci`: GHCR anonymous/token OCI manifest + digest check (`latest-stable` or declared tag)
   - `github_release`: GitHub `/releases/latest` + tag commit + optional `asset_pattern`
   - `github_prerelease`: GitHub `/releases` matching `tag_pattern` + optional `asset_pattern`
   - `sparkle_appcast`: GitHub release tag asset `appcast.xml` parsed for Sparkle `shortVersionString` and `version`

## Security Boundary

- **Read-only CLI (`opl_release observe`)**: Reads products, catalog channels, controller runs, and receipts when an operator explicitly requests a fleet report. It is not a scheduled workflow.
- **Control Plane (`control-daily-releases.yml`)**: The dispatch job is isolated behind the `release-control` environment / `ENABLE_DAILY_CONTROL` opt-in guard. `one-person-lab` retains the GHCR-bound `one-person-lab-packages/*` publisher (`publish-package.yml`) invoked by both public and private package owner repositories with their own scoped tokens and signing environments; `opl-release` owns cross-product daily dispatch, `opl.release-receipt.v1`, and `reusable-macos-sparkle-release.yml`.

## Daily Owner Dispatch

An owner can declare `daily_dispatch: true` on one lane in `.opl-release.json`. For legacy `product-release.json`, put the field on the primary publisher declaration at the top level or in one `observed_publishers` entry. The lane's `workflow` selects the receiver. This setting is independent of the product's version preparation strategy and primary publication lane. During cutover, a subject requires `enable_owner_dispatch: true` in `fleet.json` to enter the dispatch matrix. Fleet entries marked `observe_only` are excluded. See the [migration sequence](migration-cutover.md#switching-an-owner-schedule).

On the central GitHub schedule, a separate job dispatches the owner workflow on `main` with the single string input `opl_release_control_run_id`. The owner receiver uses the shared `gaofeng21cn/opl-release/.github/actions/verify-dispatch@v1` composite action (backed by authenticated `gh api` verification of the scheduled controller provenance, exact dispatch run/event/actor identity with optional `expected_actor_id`, optional `target_tag` non-existence, and bounded active-concurrency/control-marker idempotency) before applying its own release rules. `control-daily-releases.yml` uses `client-id` on `actions/create-github-app-token` and filters out disabled local `schedule` `skipped` runs during fleet observation so true dispatch outcomes stay visible in the `Action Required` summary.

For the Framework Package lane, the central controller dispatches the Framework workflow once. The receiver selects individual packages from [the Catalog daily release list](https://github.com/gaofeng21cn/opl-catalog/blob/main/daily-release-packages.json). A manually selected package is handled by the Framework workflow. The fleet manifest registers the Framework once as the release subject.

The controller checks for the matching owner run before issuing a POST. It verifies the same workflow, ref, dispatch event, actor and exact marker after the POST. If GitHub returns an empty response or a transport error, it checks existing runs. Reruns of the controller only reconcile the existing request. Each declared lane produces a dispatch receipt, including an `unknown` result when GitHub cannot confirm the run. Publication remains with the owner workflow.

An explicit `opl_release observe` report displays dispatch evidence for enabled subjects from the most recent scheduled controller run on `main`. It distinguishes a pending dispatch, a terminal job with a missing receipt, and an unknown outcome. The report shows the receipt's original attempt when a subject's job was outside a controller rerun. Product qualification and published-channel readback remain independent.
