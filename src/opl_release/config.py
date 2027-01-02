"""Unified `.opl-release.json` (`opl.release.v1`) parser and fleet manifest validator."""
from __future__ import annotations

import re
from pathlib import Path

from .common import ReleaseError, read_json, validate_pathspec

WORKFLOW_FILE_RE = re.compile(r'^[A-Za-z0-9_.-]+\.ya?ml$')
SUBJECT_ID_RE = re.compile(r'^[a-z0-9][a-z0-9.-]*$')
LANE_RE = re.compile(r'^[a-z0-9][a-z0-9-]*$')
REPO_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
ALLOWED_CHANNEL_KINDS = {'oci', 'github_release', 'github_prerelease', 'sparkle_appcast'}


def _normalize_channel(raw_channel: dict | None) -> dict | None:
    if not raw_channel:
        return None
    if not isinstance(raw_channel, dict):
        raise ReleaseError('Channel definition must be an object')
    kind = raw_channel.get('kind')
    if kind not in ALLOWED_CHANNEL_KINDS:
        raise ReleaseError(f'Unsupported channel kind: {kind!r}')
    return dict(raw_channel)


def normalize_release_config(raw: dict) -> dict:
    """Validate an `opl.release.v1` release configuration object."""
    if not isinstance(raw, dict):
        raise ReleaseError('Release config must be a JSON object')
    schema = raw.get('schema_version')
    if schema != 'opl.release.v1':
        raise ReleaseError(f'Unsupported release schema version: {schema!r}')
    return _validate_v1(raw)


def _validate_v1(cfg: dict) -> dict:
    subject_id = cfg.get('subject_id', '')
    repo = cfg.get('repository', '')
    if not SUBJECT_ID_RE.fullmatch(subject_id):
        raise ReleaseError(f'Invalid subject_id: {subject_id!r}')
    if not REPO_RE.fullmatch(repo):
        raise ReleaseError(f'Invalid repository: {repo!r}')
    if cfg.get('kind') not in ('product', 'package'):
        raise ReleaseError('kind must be product or package')
    if cfg.get('schedule') not in ('daily_patch', 'owner_schedule', 'manual'):
        raise ReleaseError('Invalid schedule')
    lanes = cfg.get('lanes')
    if not isinstance(lanes, list) or not lanes:
        raise ReleaseError('Release config must declare at least one lane')
    seen_lanes: set[str] = set()
    normalized_lanes: list[dict] = []
    for item in lanes:
        if not isinstance(item, dict):
            raise ReleaseError('Each release lane must be an object')
        lane_id = item.get('lane', '')
        workflow = item.get('workflow', '')
        if not LANE_RE.fullmatch(lane_id) or lane_id in seen_lanes:
            raise ReleaseError(f'Invalid or duplicate lane: {lane_id!r}')
        if not WORKFLOW_FILE_RE.fullmatch(workflow):
            raise ReleaseError(f'Invalid lane workflow: {workflow!r}')
        seen_lanes.add(lane_id)
        entry = dict(item)
        if 'daily_dispatch' in entry and entry['daily_dispatch'] is not True:
            raise ReleaseError('daily_dispatch must be true when declared')
        if 'channel' in entry and entry['channel'] is not None:
            entry['channel'] = _normalize_channel(entry['channel'])
        normalized_lanes.append(entry)
    if sum(bool(lane.get('daily_dispatch')) for lane in normalized_lanes) > 1:
        raise ReleaseError('Only one lane may declare daily_dispatch')
    out = dict(cfg)
    out['lanes'] = normalized_lanes
    return out


def load_release_config_from_dir(root: Path) -> dict:
    """Load `.opl-release.json` from a local checkout and validate paths."""
    cfg_path = root / '.opl-release.json'
    if not cfg_path.is_file():
        raise ReleaseError(f'Missing .opl-release.json in {root}')
    cfg = normalize_release_config(read_json(cfg_path))
    for entry in cfg.get('delivery_paths', []):
        validate_pathspec(root, entry)
    return cfg


def validate_fleet_manifest(fleet: dict) -> dict:
    if not isinstance(fleet, dict) or fleet.get('schema_version') != 'opl.release-fleet.v1':
        raise ReleaseError('Fleet manifest must declare schema_version opl.release-fleet.v1')
    products = fleet.get('products')
    if not isinstance(products, list) or not products:
        raise ReleaseError('Fleet manifest must list at least one product')
    seen: set[str] = set()
    for row in products:
        sid = row.get('subject_id', '')
        repo = row.get('repository', '')
        if not SUBJECT_ID_RE.fullmatch(sid) or sid in seen:
            raise ReleaseError(f'Invalid or duplicate subject_id in fleet.json: {sid!r}')
        if not REPO_RE.fullmatch(repo):
            raise ReleaseError(f'Invalid repository in fleet.json: {repo!r}')
        if 'enable_owner_dispatch' in row and not isinstance(row['enable_owner_dispatch'], bool):
            raise ReleaseError(f'enable_owner_dispatch must be a boolean for {sid!r}')
        seen.add(sid)
    return fleet
