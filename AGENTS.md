# OPL Release Development & Agent Instructions

`opl-release` (`gaofeng21cn/opl-release`) is the horizontal release orchestration, channel snapshot, and shared release-tooling repository for One Person Lab.

## Ownership & Boundaries

- **Protocol-Driven Coordination**: Dispatch and observe strictly via `.opl-release.json` protocols and `opl.release-receipt.v1` schemas. Do not hardcode product-specific branches or bypass owner-side qualification gates.
- **Immutable Snapshots**: Canary qualification and Stable promotion operate on immutable content-addressed snapshots under `channels/snapshots/` without rebuilding bytes.
- **Zero Private Disclosure**: Never commit credentials, signing keys, private repository names, internal LAN/origin addresses, or personal home paths.

## Local Verification

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
PYTHONPATH=src python3 -m opl_release validate --fleet fleet.json
node scripts/public-disclosure-check.mjs --root .
```
