"""Atomic Canary/Stable channel manifest snapshot publication, qualification gating, promotion, and rollback."""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Iterator

from .common import ReleaseError, read_json, write_json

MANIFEST_SCHEMA = 'opl_channel_manifest.v1'
QUALIFICATION_RECEIPT_SCHEMA = 'opl.channel-qualification-receipt.v1'
SNAPSHOT_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$')
SHA256_RE = re.compile(r'^sha256:[0-9a-f]{64}$')
HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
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
REQUIRED_QUALIFICATION_GATES = (
    'clean_vm_install_login',
    'ui_all_pages_walkthrough',
    'ux_cognitive_review',
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


@contextlib.contextmanager
def channel_lock(channels_dir: Path | str) -> Iterator[None]:
    root = Path(channels_dir)
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / '.channels.lock'
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def manifest_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return 'sha256:' + hashlib.sha256(canonical).hexdigest()


def _validate_sha256_or_hex64(value: Any, field_name: str) -> None:
    if not isinstance(value, str) or not (SHA256_RE.fullmatch(value) or HEX64_RE.fullmatch(value)):
        raise ReleaseError(f'{field_name} must be a 64-char lowercase sha256 hex digest, got {value!r}')


def _validate_non_empty_str(container: dict[str, Any], key: str, prefix: str) -> str:
    val = container.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ReleaseError(f'{prefix}.{key} must be a non-empty string, got {val!r}')
    return val


def _validate_optional_android_blocks(payload: dict[str, Any]) -> None:
    if 'android_carrier' in payload and payload['android_carrier'] is not None:
        carrier = payload['android_carrier']
        if not isinstance(carrier, dict):
            raise ReleaseError('android_carrier must be an object when present')
        for key in ('display_version', 'release_tag', 'apk_asset', 'mirror_base_path'):
            _validate_non_empty_str(carrier, key, 'android_carrier')
        if not str(carrier['mirror_base_path']).startswith('/'):
            raise ReleaseError('android_carrier.mirror_base_path must start with "/"')
        _validate_sha256_or_hex64(carrier.get('apk_sha256'), 'android_carrier.apk_sha256')
        if 'prerelease' in carrier and not isinstance(carrier['prerelease'], bool):
            raise ReleaseError('android_carrier.prerelease must be a boolean when present')

    if 'android_runtime' in payload and payload['android_runtime'] is not None:
        runtime = payload['android_runtime']
        if not isinstance(runtime, dict):
            raise ReleaseError('android_runtime must be an object when present')
        for key in (
            'studio_version',
            'release_tag',
            'archive_asset',
            'manifest_asset',
            'signature_asset',
            'signature_namespace',
            'mirror_base_path',
        ):
            _validate_non_empty_str(runtime, key, 'android_runtime')
        if not str(runtime['mirror_base_path']).startswith('/'):
            raise ReleaseError('android_runtime.mirror_base_path must start with "/"')
        _validate_sha256_or_hex64(runtime.get('archive_sha256'), 'android_runtime.archive_sha256')
        if 'prerelease' in runtime and not isinstance(runtime['prerelease'], bool):
            raise ReleaseError('android_runtime.prerelease must be a boolean when present')


def _is_android_prerelease_block(block: Any) -> bool:
    return isinstance(block, dict) and (
        block.get('prerelease') is True
        or '-' in str(block.get('display_version') or block.get('studio_version') or '')
        or '-' in str(block.get('release_tag') or '').removeprefix('android-runtime-').removeprefix('android-')
    )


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
    _validate_optional_android_blocks(payload)
    if channel == 'stable':
        for android_key in ('android_carrier', 'android_runtime'):
            if _is_android_prerelease_block(payload.get(android_key)):
                raise ReleaseError(f'Stable channel must not include prerelease {android_key} block')
    return payload


def build_channel_qualification_receipt(
    channels_dir: Path | str,
    *,
    snapshot_id: str,
    clean_vm_install_login: str,
    ui_all_pages_walkthrough: str,
    ux_cognitive_review: str,
    run_url: str | None = None,
    ui_atlas_ref: str | None = None,
    qualified_at: str | None = None,
) -> dict[str, Any]:
    root = Path(channels_dir)
    snapshot_path = root / 'snapshots' / f'{snapshot_id}.json'
    if not snapshot_path.exists():
        raise ReleaseError(f'Snapshot not found for qualification receipt: {snapshot_path}')
    snap_doc = validate_channel_manifest(read_json(snapshot_path), expected_channel='snapshot')
    gates = {
        'clean_vm_install_login': clean_vm_install_login,
        'ui_all_pages_walkthrough': ui_all_pages_walkthrough,
        'ux_cognitive_review': ux_cognitive_review,
    }
    for gate_name in ('clean_vm_install_login', 'ui_all_pages_walkthrough'):
        if gates[gate_name] not in ('passed', 'failed'):
            raise ReleaseError(f'Gate {gate_name} must be passed or failed, got {gates[gate_name]!r}')
    if ux_cognitive_review not in ('passed', 'optional', 'failed'):
        raise ReleaseError(f'Gate ux_cognitive_review must be passed, optional, or failed, got {ux_cognitive_review!r}')
    overall = (
        'passed'
        if clean_vm_install_login == 'passed'
        and ui_all_pages_walkthrough == 'passed'
        and ux_cognitive_review in ('passed', 'optional')
        else 'failed'
    )
    receipt: dict[str, Any] = {
        'schema': QUALIFICATION_RECEIPT_SCHEMA,
        'snapshot_id': snapshot_id,
        'snapshot_digest': manifest_digest(snap_doc),
        'status': overall,
        'qualified_at': qualified_at or _utc_now_iso(),
        'gates': gates,
    }
    if run_url:
        receipt['run_url'] = run_url
    if ui_atlas_ref:
        receipt['ui_atlas_ref'] = ui_atlas_ref
    return receipt


def validate_channel_qualification_receipt(
    receipt: Any,
    *,
    expected_snapshot_id: str,
    expected_snapshot_digest: str,
) -> dict[str, Any]:
    if not isinstance(receipt, dict):
        raise ReleaseError('Channel qualification receipt must be a JSON object')
    if receipt.get('schema') != QUALIFICATION_RECEIPT_SCHEMA:
        raise ReleaseError(f"Unsupported qualification receipt schema: {receipt.get('schema')!r}")
    if receipt.get('snapshot_id') != expected_snapshot_id:
        raise ReleaseError(
            f"Qualification receipt snapshot_id mismatch: {receipt.get('snapshot_id')!r} != {expected_snapshot_id!r}"
        )
    digest = receipt.get('snapshot_digest')
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest) or digest != expected_snapshot_digest:
        raise ReleaseError(
            f'Qualification receipt snapshot_digest mismatch for {expected_snapshot_id}: {digest!r} != {expected_snapshot_digest!r}'
        )
    gates = receipt.get('gates')
    if not isinstance(gates, dict):
        raise ReleaseError('Qualification receipt missing gates object')
    failed_gates = [
        g
        for g in REQUIRED_QUALIFICATION_GATES
        if (gates.get(g) not in ('passed', 'optional') if g == 'ux_cognitive_review' else gates.get(g) != 'passed')
    ]
    if receipt.get('status') != 'passed' or failed_gates:
        raise ReleaseError(
            f'Snapshot {expected_snapshot_id} failed Stable qualification gates: {failed_gates or [receipt.get("status")]}'
        )
    return receipt


def match_carrier_qualification_attestation(attestation: Any, snapshot_doc: dict[str, Any]) -> dict[str, str] | None:
    if not isinstance(attestation, dict):
        return None
    if attestation.get('schema') != 'opl_app_release_attestation.v1' or attestation.get('status') != 'passed':
        return None
    qual = attestation.get('clean_vm_ui_qualification')
    if not isinstance(qual, dict):
        return None
    if (
        qual.get('status') != 'passed'
        or qual.get('clean_vm_install_login') != 'passed'
        or qual.get('ui_all_pages_walkthrough') != 'passed'
    ):
        return None
    surface_count = qual.get('surface_count')
    violation_count = qual.get('violation_count')
    screenshot_count = qual.get('screenshot_count')
    if (
        not isinstance(surface_count, int) or isinstance(surface_count, bool) or surface_count < 7
        or not isinstance(violation_count, int) or isinstance(violation_count, bool) or violation_count != 0
        or not isinstance(screenshot_count, int) or isinstance(screenshot_count, bool) or screenshot_count < 7
    ):
        return None

    carrier = snapshot_doc.get('desktop_carrier') if isinstance(snapshot_doc.get('desktop_carrier'), dict) else {}
    base = snapshot_doc.get('opl_base') if isinstance(snapshot_doc.get('opl_base'), dict) else {}
    engines = snapshot_doc.get('runtime_engines') if isinstance(snapshot_doc.get('runtime_engines'), dict) else {}
    codex = engines.get('codex_cli') if isinstance(engines.get('codex_cli'), dict) else {}
    plugins = snapshot_doc.get('dsh_plugins') if isinstance(snapshot_doc.get('dsh_plugins'), dict) else {}

    expected_pairs = (
        ('shell_fingerprint', carrier.get('shell_fingerprint')),
        ('framework_sha', base.get('commit')),
        ('codex_version', codex.get('version')),
        ('dsh_composition_id', plugins.get('composition_id')),
    )
    for key, expected in expected_pairs:
        actual = qual.get(key)
        if not isinstance(actual, str) or not actual or actual != expected:
            return None

    run_url = qual.get('run_url')
    ui_atlas_ref = qual.get('ui_atlas_ref')
    if not isinstance(run_url, str) or not run_url.strip() or not isinstance(ui_atlas_ref, str) or not ui_atlas_ref.strip():
        return None
    return {'run_url': run_url, 'ui_atlas_ref': ui_atlas_ref}


def _read_snapshot(root: Path, snapshot_id: str) -> dict[str, Any]:
    if not SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise ReleaseError(f'Invalid snapshot_id: {snapshot_id!r}')
    path = root / 'snapshots' / f'{snapshot_id}.json'
    if not path.is_file():
        raise ReleaseError(f'Snapshot not found: {path}')
    doc = validate_channel_manifest(read_json(path), expected_channel='snapshot')
    if doc['snapshot_id'] != snapshot_id:
        raise ReleaseError(f'Snapshot identity mismatch: {snapshot_id!r}')
    return doc


def _snapshot_time(snapshot: dict[str, Any]) -> datetime:
    try:
        stamp = datetime.fromisoformat(str(snapshot['published_at']).replace('Z', '+00:00'))
        if stamp.tzinfo is not None:
            return stamp
    except ValueError:
        pass
    raise ReleaseError(f"Invalid snapshot publication time for {snapshot['snapshot_id']}")


def _previous_pointer(
    root: Path, channel: str, candidate: dict[str, Any],
    expected_id: str | None, expected_epoch: int | None, *, rollback: bool = False,
) -> dict[str, Any]:
    """Check the selected channel under channel_lock. Retries of the winner are no-ops."""
    path = root / channel / 'manifest.json'
    current = validate_channel_manifest(read_json(path), expected_channel=channel) if path.exists() else {}
    current_id = current.get('snapshot_id', '')
    epoch = current.get('channel_epoch', 0)
    if type(epoch) is not int or epoch < 0:
        raise ReleaseError(f'Invalid {channel} channel epoch')
    if current_id == candidate['snapshot_id']:
        return current
    if ((expected_id is not None and current_id != expected_id)
            or (expected_epoch is not None and epoch != expected_epoch)):
        action = ' rollback' if rollback else ''
        raise ReleaseError(
            f'Channel {channel}{action} CAS mismatch: expected previous snapshot {expected_id!r} '
            f'epoch {expected_epoch!r}, found {current_id!r} epoch {epoch}'
        )
    if not rollback:
        # Channel published_at is the time of promotion, so compare the immutable snapshots.
        candidate_time = _snapshot_time(candidate)
        if current and candidate_time <= _snapshot_time(_read_snapshot(root, current_id)):
            raise ReleaseError(f'{channel} requires a newer snapshot. Use rollback-channel for a previous release.')
    return current


def publish_channel_snapshot(
    channels_dir: Path | str,
    manifest_payload: dict[str, Any],
    *,
    update_canary: bool = True,
    expected_previous_snapshot_id: str | None = None,
    expected_previous_epoch: int | None = None,
) -> dict[str, Any]:
    root = Path(channels_dir)
    with channel_lock(root):
        snapshot_doc = dict(manifest_payload)
        snapshot_doc['channel'] = 'snapshot'
        validate_channel_manifest(snapshot_doc, expected_channel='snapshot')

        snapshot_id = snapshot_doc['snapshot_id']
        current = _previous_pointer(
            root, 'canary', snapshot_doc, expected_previous_snapshot_id, expected_previous_epoch,
        ) if update_canary else {}
        snapshot_path = root / 'snapshots' / f'{snapshot_id}.json'
        if snapshot_path.exists():
            existing = read_json(snapshot_path)
            if manifest_digest(existing) != manifest_digest(snapshot_doc):
                raise ReleaseError(f'Immutable snapshot {snapshot_id} already exists with different content')
        else:
            write_json(snapshot_path, snapshot_doc)

        canary_digest = None
        canary_updated = update_canary and current.get('snapshot_id') != snapshot_id
        if canary_updated:
            canary_doc = dict(snapshot_doc)
            canary_doc['channel'] = 'canary'
            canary_doc['channel_epoch'] = current.get('channel_epoch', 0) + 1
            canary_doc['published_at'] = snapshot_doc.get('published_at') or _utc_now_iso()
            validate_channel_manifest(canary_doc, expected_channel='canary')
            write_json(root / 'canary' / 'manifest.json', canary_doc)
            canary_digest = manifest_digest(canary_doc)
        elif update_canary:
            canary_digest = manifest_digest(current)

        return {
            'status': 'snapshot_published',
            'snapshot_id': snapshot_id,
            'snapshot_path': str(snapshot_path),
            'snapshot_digest': manifest_digest(snapshot_doc),
            'canary_updated': canary_updated,
            'canary_digest': canary_digest,
        }


def promote_channel(
    channels_dir: Path | str,
    *,
    snapshot_id: str | None = None,
    target_channel: str = 'stable',
    published_at: str | None = None,
    qualification_receipt: dict[str, Any] | None = None,
    require_qualification: bool = False,
    expected_previous_snapshot_id: str | None = None,
    expected_previous_epoch: int | None = None,
) -> dict[str, Any]:
    if target_channel not in ('stable', 'canary'):
        raise ReleaseError(f'Unsupported promotion target channel: {target_channel!r}')
    root = Path(channels_dir)
    with channel_lock(root):
        if snapshot_id is None:
            canary_path = root / 'canary' / 'manifest.json'
            if not canary_path.exists():
                raise ReleaseError('Cannot promote without --snapshot-id when canary/manifest.json does not exist')
            canary_manifest = validate_channel_manifest(read_json(canary_path), expected_channel='canary')
            snapshot_id = canary_manifest['snapshot_id']
            promoted_from = f'canary:{snapshot_id}'
        else:
            promoted_from = f'snapshot:{snapshot_id}'

        base_doc = _read_snapshot(root, snapshot_id)
        base_digest = manifest_digest(base_doc)

        if require_qualification and qualification_receipt is None:
            raise ReleaseError('Stable channel promotion requires a verified --qualification-receipt')
        if qualification_receipt is not None:
            validate_channel_qualification_receipt(
                qualification_receipt,
                expected_snapshot_id=snapshot_id,
                expected_snapshot_digest=base_digest,
            )

        target_path = root / target_channel / 'manifest.json'
        prev_doc = _previous_pointer(root, target_channel, base_doc, expected_previous_snapshot_id, expected_previous_epoch)
        previous_snapshot_id = prev_doc.get('snapshot_id')
        if previous_snapshot_id == snapshot_id:
            return {
                'status': 'unchanged',
                'channel': target_channel,
                'snapshot_id': snapshot_id,
                'previous_snapshot_id': previous_snapshot_id,
                'manifest_path': str(target_path),
                'manifest_digest': manifest_digest(prev_doc),
                'min_shell_abi': prev_doc.get('min_shell_abi', base_doc['min_shell_abi']),
            }

        promoted_doc = dict(base_doc)
        promoted_doc['channel'] = target_channel
        promoted_doc['channel_epoch'] = prev_doc.get('channel_epoch', 0) + 1
        promoted_doc['published_at'] = published_at or _utc_now_iso()
        promoted_doc['promoted_from'] = promoted_from
        promoted_doc.pop('rolled_back_from', None)
        if target_channel == 'stable':
            for android_key in ('android_carrier', 'android_runtime'):
                if _is_android_prerelease_block(promoted_doc.get(android_key)):
                    prev_block = prev_doc.get(android_key)
                    if isinstance(prev_block, dict) and not _is_android_prerelease_block(prev_block):
                        promoted_doc[android_key] = prev_block
                    else:
                        promoted_doc.pop(android_key, None)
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
            'qualification_verified': qualification_receipt is not None,
        }


def rollback_channel(
    channels_dir: Path | str,
    *,
    to_snapshot_id: str,
    target_channel: str = 'stable',
    published_at: str | None = None,
    expected_previous_snapshot_id: str | None = None,
    expected_previous_epoch: int | None = None,
) -> dict[str, Any]:
    if target_channel not in ('stable', 'canary'):
        raise ReleaseError(f'Unsupported rollback target channel: {target_channel!r}')
    root = Path(channels_dir)
    with channel_lock(root):
        base_doc = _read_snapshot(root, to_snapshot_id)
        target_path = root / target_channel / 'manifest.json'
        current = _previous_pointer(
            root, target_channel, base_doc, expected_previous_snapshot_id, expected_previous_epoch, rollback=True,
        )
        rolled_back_from = current.get('snapshot_id', 'unknown')
        if rolled_back_from == to_snapshot_id:
            return {
                'status': 'unchanged', 'channel': target_channel, 'snapshot_id': to_snapshot_id,
                'manifest_path': str(target_path), 'manifest_digest': manifest_digest(current),
            }

        rolled_doc = dict(base_doc)
        rolled_doc['channel'] = target_channel
        rolled_doc['channel_epoch'] = current.get('channel_epoch', 0) + 1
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
