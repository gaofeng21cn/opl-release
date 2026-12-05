"""Atomic Canary/Stable channel manifest snapshot publication, promotion, and rollback."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .common import ReleaseError, read_json, write_json

MANIFEST_SCHEMA = 'opl_channel_manifest.v1'
SNAPSHOT_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$')
VALID_CHANNELS = ('stable', 'canary', 'snapshot')
REQUIRED_FIELDS = (
    'schema',
    'channel',
    'snapshot_id',
    'published_at',
    'min_shell_abi',
    'desktop_carrier',
    'opl_base',
    'dsh_plugins',
    'runtime_engines',
    'catalog_snapshot',
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def manifest_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return 'sha256:' + hashlib.sha256(canonical).hexdigest()


def validate_channel_manifest(payload: Any, *, expected_channel: str | None = None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ReleaseError('Channel manifest must be a JSON object')
    for field in REQUIRED_FIELDS:
        if field not in payload:
            raise ReleaseError(f'Channel manifest missing required field: {field}')
    if payload.get('schema') != MANIFEST_SCHEMA:
        raise ReleaseError(f"Unsupported channel manifest schema: {payload.get('schema')!r}")
    channel = payload.get('channel')
    if channel not in VALID_CHANNELS:
        raise ReleaseError(f'Invalid channel {channel!r}; expected one of {VALID_CHANNELS}')
    if expected_channel and channel != expected_channel:
        raise ReleaseError(f'Expected channel {expected_channel!r}, got {channel!r}')
    snapshot_id = payload.get('snapshot_id')
    if not isinstance(snapshot_id, str) or not SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise ReleaseError(f'Invalid snapshot_id: {snapshot_id!r}')
    min_abi = payload.get('min_shell_abi')
    if not isinstance(min_abi, int) or isinstance(min_abi, bool) or min_abi < 0:
        raise ReleaseError(f'min_shell_abi must be a non-negative integer, got {min_abi!r}')

    opl_base = payload.get('opl_base')
    if not isinstance(opl_base, dict) or not isinstance(opl_base.get('version'), str):
        raise ReleaseError('opl_base.version must be a string')
    base_abi = opl_base.get('min_shell_abi', 0)
    if not isinstance(base_abi, int) or isinstance(base_abi, bool) or base_abi < 0:
        raise ReleaseError('opl_base.min_shell_abi must be a non-negative integer')
    if min_abi < base_abi:
        raise ReleaseError(
            f'Top-level min_shell_abi ({min_abi}) cannot be lower than opl_base.min_shell_abi ({base_abi})'
        )

    engines = payload.get('runtime_engines')
    if not isinstance(engines, dict) or 'codex_cli' not in engines or 'agy_cli' not in engines:
        raise ReleaseError('runtime_engines must declare both codex_cli and agy_cli')
    return payload


def publish_channel_snapshot(
    channels_dir: Path | str,
    manifest_payload: dict[str, Any],
    *,
    update_canary: bool = True,
) -> dict[str, Any]:
    root = Path(channels_dir)
    snapshot_doc = dict(manifest_payload)
    snapshot_doc['channel'] = 'snapshot'
    validate_channel_manifest(snapshot_doc, expected_channel='snapshot')

    snapshot_id = snapshot_doc['snapshot_id']
    snapshot_path = root / 'snapshots' / f'{snapshot_id}.json'
    if snapshot_path.exists():
        existing = read_json(snapshot_path)
        if manifest_digest(existing) != manifest_digest(snapshot_doc):
            raise ReleaseError(f'Immutable snapshot {snapshot_id} already exists with different content')
    else:
        write_json(snapshot_path, snapshot_doc)

    canary_digest = None
    if update_canary:
        canary_doc = dict(snapshot_doc)
        canary_doc['channel'] = 'canary'
        canary_doc['published_at'] = snapshot_doc.get('published_at') or _utc_now_iso()
        validate_channel_manifest(canary_doc, expected_channel='canary')
        write_json(root / 'canary' / 'manifest.json', canary_doc)
        canary_digest = manifest_digest(canary_doc)

    return {
        'status': 'snapshot_published',
        'snapshot_id': snapshot_id,
        'snapshot_path': str(snapshot_path),
        'snapshot_digest': manifest_digest(snapshot_doc),
        'canary_updated': update_canary,
        'canary_digest': canary_digest,
    }


def promote_channel(
    channels_dir: Path | str,
    *,
    snapshot_id: str | None = None,
    target_channel: str = 'stable',
    published_at: str | None = None,
) -> dict[str, Any]:
    if target_channel not in ('stable', 'canary'):
        raise ReleaseError(f'Unsupported promotion target channel: {target_channel!r}')
    root = Path(channels_dir)

    if snapshot_id is None:
        canary_path = root / 'canary' / 'manifest.json'
        if not canary_path.exists():
            raise ReleaseError('Cannot promote without --snapshot-id when canary/manifest.json does not exist')
        canary_manifest = validate_channel_manifest(read_json(canary_path), expected_channel='canary')
        snapshot_id = canary_manifest['snapshot_id']
        promoted_from = f'canary:{snapshot_id}'
    else:
        promoted_from = f'snapshot:{snapshot_id}'

    if not SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise ReleaseError(f'Invalid snapshot_id: {snapshot_id!r}')
    snapshot_path = root / 'snapshots' / f'{snapshot_id}.json'
    if not snapshot_path.exists():
        raise ReleaseError(f'Snapshot not found: {snapshot_path}')

    base_doc = validate_channel_manifest(read_json(snapshot_path))
    target_path = root / target_channel / 'manifest.json'
    previous_snapshot_id = None
    if target_path.exists():
        prev = read_json(target_path)
        if isinstance(prev, dict):
            previous_snapshot_id = prev.get('snapshot_id')

    promoted_doc = dict(base_doc)
    promoted_doc['channel'] = target_channel
    promoted_doc['published_at'] = published_at or _utc_now_iso()
    promoted_doc['promoted_from'] = promoted_from
    promoted_doc.pop('rolled_back_from', None)
    validate_channel_manifest(promoted_doc, expected_channel=target_channel)
    write_json(target_path, promoted_doc)

    return {
        'status': 'channel_promoted',
        'channel': target_channel,
        'snapshot_id': snapshot_id,
        'previous_snapshot_id': previous_snapshot_id,
        'promoted_from': promoted_from,
        'manifest_path': str(target_path),
        'manifest_digest': manifest_digest(promoted_doc),
        'min_shell_abi': promoted_doc['min_shell_abi'],
    }


def rollback_channel(
    channels_dir: Path | str,
    *,
    to_snapshot_id: str,
    target_channel: str = 'stable',
    published_at: str | None = None,
) -> dict[str, Any]:
    if target_channel not in ('stable', 'canary'):
        raise ReleaseError(f'Unsupported rollback target channel: {target_channel!r}')
    if not SNAPSHOT_ID_RE.fullmatch(to_snapshot_id):
        raise ReleaseError(f'Invalid snapshot_id: {to_snapshot_id!r}')
    root = Path(channels_dir)
    snapshot_path = root / 'snapshots' / f'{to_snapshot_id}.json'
    if not snapshot_path.exists():
        raise ReleaseError(f'Target rollback snapshot not found: {snapshot_path}')

    base_doc = validate_channel_manifest(read_json(snapshot_path))
    target_path = root / target_channel / 'manifest.json'
    rolled_back_from = 'unknown'
    if target_path.exists():
        current = read_json(target_path)
        if isinstance(current, dict) and isinstance(current.get('snapshot_id'), str):
            rolled_back_from = current['snapshot_id']

    rolled_doc = dict(base_doc)
    rolled_doc['channel'] = target_channel
    rolled_doc['published_at'] = published_at or _utc_now_iso()
    rolled_doc['rolled_back_from'] = rolled_back_from
    validate_channel_manifest(rolled_doc, expected_channel=target_channel)
    write_json(target_path, rolled_doc)

    return {
        'status': 'channel_rolled_back',
        'channel': target_channel,
        'snapshot_id': to_snapshot_id,
        'rolled_back_from': rolled_back_from,
        'manifest_path': str(target_path),
        'manifest_digest': manifest_digest(rolled_doc),
    }
