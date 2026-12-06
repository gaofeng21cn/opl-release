# Shared release-note writer (`gaofeng21cn/opl-release`)

`opl-release/scripts/release-note-writer` is the **single authoritative SSOT** for release-note provider policy, LLM fallback transport, and unified product/Sparkle release-note generation across the One Person Lab ecosystem.

Edit **[policy.json](policy.json)** once to change provider order, Gateway endpoint, reasoning effort, timeout, Copilot CLI version, or credit budget.

## Architecture & Two Entry Points

1. **Unified Product & Companion CLI (`generate-product-notes.mjs`)**:
   - Used directly by `reusable-macos-sparkle-release.yml` and owner release workflows (`opl-gateway-companion`, `opl-fleet-agent`, `opl-fleet-host`, `opl-fleet-link`, `photo-steward`, `opl-fleet-cockpit`, `opl-netfleet`, `one-person-lab-cloud`).
   - Automatically resolves the predecessor SemVer tag (skipping rolling channel tags like `macos-stable`), collects Git commit subjects in the release window, strips robot preparation/sync commits (`chore: prepare ...`, `Sync ... Cask`), invokes `writeWithReleaseNoteFallback` (`copilot-auto` → OPL Gateway `deepseek-flash` → `gpt-6-luna` → deterministic mechanical grouping), and appends accurate per-surface installation & verification instructions plus the `compare` link.
   - Emits both `--output release-notes.md` (for GitHub Releases) and `--sparkle-output sparkle-notes.md` (embedded into Sparkle 2 `appcast.xml` via `generate-appcast.sh --release-notes-file`).

2. **Low-Level Fallback Transport (`writer.mjs`)**:
   - Consumed by `generate-product-notes.mjs` and rich multi-repo aggregators such as `one-person-lab-app` (`prepare-shared-release-note-writer.mjs` resolving `gaofeng21cn/opl-release`).
   - Exports `policy`, `writeWithReleaseNoteFallback(prompt, accept, mechanical, options)`, `runCopilotReleaseNotes`, and `prepareCopilot`.

## Verification

```bash
node --test tests/release_note_writer.test.mjs tests/generate_product_notes.test.mjs
```
