# Shared release-note writer

This directory owns the shared prose provider policy and fallback transport for OPL products (such as OPL DSH and One Person Lab App Stable/Nightly). It does not own product release state, evidence acceptance, or qualification.

Edit **[policy.json](policy.json)** once to change provider order, Gateway endpoint, reasoning effort, timeout, Copilot CLI version, or credit budget. Consumers resolve `opl-release` `main` (or pin a commit/tag) once when preparing new notes and fetch `policy.json` and `writer.mjs` from that immutable commit.

## Module & CLI Interface

- `policy`: Parsed and validated `opl_release_note_writer.v1` JSON policy.
- `writeWithReleaseNoteFallback(prompt, accept, mechanical, options)`: Tries configured providers in policy order (`copilot` via `GITHUB_TOKEN`, then `gateway` via `OPL_RELEASE_NOTES_CODEX_API_KEY`), calling `accept(content, providerId)` to validate product formatting, and falling back to `mechanical()` when providers fail or reject.
- `runCopilotReleaseNotes(prompt, token, model = 'auto')`: Runs isolated Copilot CLI in a clean temporary home without exposing Gateway credentials or repository checkouts.
- `prepareCopilot()` / `node scripts/release-note-writer/writer.mjs --prepare`: Optional bootstrap for `@github/copilot@<version>`; failures leave Gateway and mechanical writers available.
- `node scripts/release-note-writer/writer.mjs --help`: Prints CLI usage and exported symbols.

Run `node --test tests/release_note_writer.test.mjs` in `opl-release` to verify policy and fallback behavior.
