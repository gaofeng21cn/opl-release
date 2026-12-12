"""Assemble immutable Canary channel snapshots from verified published component releases."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any, Callable

from .channels import promote_channel, publish_channel_snapshot, validate_channel_manifest
from .common import ReleaseError, read_json

ANDROID_APK_ASSET = 'OnePersonLab-Android-arm64.apk'
ANDROID_RUNTIME_ARCHIVE_RE = re.compile(r'^opl-studio-android-(.+)-linux-arm64\.tar\.zst$')
ANDROID_RUNTIME_SIGNATURE_NAMESPACE = 'opl-studio-android-runtime-v1'


def _gh_json(endpoint: str) -> Any:
    res = subprocess.run(
        ['gh', 'api', endpoint],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise ReleaseError(f'GitHub API {endpoint} failed: {res.stderr.strip()}')
    return json.loads(res.stdout)


def _gh_release_asset_json(repo: str, tag: str, asset_name: str) -> Any:
    with tempfile.TemporaryDirectory(prefix='opl-asm-') as td:
        res = subprocess.run(
            ['gh', 'release', 'download', tag, '--repo', repo, '--pattern', asset_name, '--dir', td, '--clobber'],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise ReleaseError(f'Failed to download {asset_name} from {repo}@{tag}: {res.stderr.strip()}')
        return read_json(Path(td) / asset_name)


def _gh_release_asset_text(repo: str, tag: str, asset_name: str) -> str:
    with tempfile.TemporaryDirectory(prefix='opl-asm-txt-') as td:
        res = subprocess.run(
            ['gh', 'release', 'download', tag, '--repo', repo, '--pattern', asset_name, '--dir', td, '--clobber'],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise ReleaseError(f'Failed to download {asset_name} from {repo}@{tag}: {res.stderr.strip()}')
        return (Path(td) / asset_name).read_text(encoding='utf-8')


def _resolve_tag_commit(repo: str, tag: str) -> str:
    ref = _gh_json(f'repos/{repo}/git/ref/tags/{tag}')
    obj = ref.get('object') or {}
    while obj.get('type') == 'tag':
        tag_obj = _gh_json(f"repos/{repo}/git/tags/{obj['sha']}")
        obj = tag_obj.get('object') or {}
    sha = str(obj.get('sha') or '')
    if len(sha) != 40:
        raise ReleaseError(f'Unable to resolve 40-char commit for {repo}@{tag}: {sha!r}')
    return sha


_FRAMEWORK_TAG_RE = re.compile(r'^(?:framework-)?v((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))$')
_ANDROID_TAG_RE = re.compile(r'^(?:android-)?v([0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?)$')
_SEMVER_RANK_RE = re.compile(
    r'^(?:android-runtime-|android-|framework-)?v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?$'
)


def opl_semver_rank_key(
    raw: str,
) -> tuple[int, int, int, int, int, tuple[tuple[int, int | str], ...]] | None:
    """Return an OPL Epoch-1-aware SemVer 2.0.0 comparison key, or None if invalid.

    Epoch 1 (unified SemVer major 1..19) outranks Epoch 0 (0.x and legacy calendar 20+ releases).
    """
    if not isinstance(raw, str):
        return None
    match = _SEMVER_RANK_RE.fullmatch(raw.strip())
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    epoch = 1 if 1 <= major < 20 else 0
    pre_raw = match.group(4)
    if not pre_raw:
        return (epoch, major, minor, patch, 1, ())
    parts = pre_raw.split('.')
    if any(not part for part in parts):
        return None
    pre_key = tuple((0, int(part)) if part.isdigit() else (1, part.lower()) for part in parts)
    return (epoch, major, minor, patch, 0, pre_key)


def parse_framework_release_tag(tag: str) -> str | None:
    """Extract SemVer string from unified vX.Y.Z or legacy framework-vX.Y.Z release tags."""
    if not isinstance(tag, str):
        return None
    match = _FRAMEWORK_TAG_RE.fullmatch(tag.strip())
    return match.group(1) if match else None


def parse_android_release_tag(tag: str) -> str | None:
    """Extract SemVer string from android-vX.Y.Z(-prerelease) or unified vX.Y.Z release tags."""
    if not isinstance(tag, str):
        return None
    match = _ANDROID_TAG_RE.fullmatch(tag.strip())
    return match.group(1) if match else None


def _normalize_digest(raw_digest: Any) -> str | None:
    if not isinstance(raw_digest, str):
        return None
    hex_part = raw_digest.strip().lower().removeprefix('sha256:')
    if len(hex_part) == 64 and all(ch in '0123456789abcdef' for ch in hex_part):
        return f'sha256:{hex_part}'
    return None


def discover_android_release_pointers(
    releases: list[dict[str, Any]],
    *,
    checksum_fetcher: Callable[[str, str], str] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Extract highest-SemVer verified android_carrier and android_runtime pointers from GitHub release records."""
    ranked_releases: list[tuple[tuple[Any, ...], int, int, str, str, bool, dict[str, dict[str, Any]]]] = []
    for idx, rel in enumerate(releases):
        if not isinstance(rel, dict) or rel.get('draft'):
            continue
        tag = str(rel.get('tag_name') or '').strip()
        version = parse_android_release_tag(tag)
        if not version:
            continue
        rel_rank = opl_semver_rank_key(version)
        if rel_rank is None:
            continue
        is_prerelease = bool(rel.get('prerelease')) or ('-' in version)
        assets = {
            str(a.get('name')): a
            for a in (rel.get('assets') or [])
            if isinstance(a, dict) and isinstance(a.get('name'), str)
        }
        unified_tiebreak = 0 if tag.startswith('v') else -1
        ranked_releases.append((rel_rank, unified_tiebreak, -idx, tag, version, is_prerelease, assets))

    ranked_releases.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)

    android_carrier: dict[str, Any] | None = None
    for _, _, _, tag, version, is_prerelease, assets in ranked_releases:
        if ANDROID_APK_ASSET not in assets:
            continue
        apk_asset = assets[ANDROID_APK_ASSET]
        apk_sha = _normalize_digest(apk_asset.get('digest'))
        if apk_sha is None and 'Android-SHA256SUMS.txt' in assets and checksum_fetcher is not None:
            sums_text = checksum_fetcher(tag, 'Android-SHA256SUMS.txt')
            for line in sums_text.splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[-1].lstrip('*') == ANDROID_APK_ASSET:
                    apk_sha = _normalize_digest(parts[0])
                    if apk_sha:
                        break
        if apk_sha is not None:
            android_carrier = {
                'display_version': version,
                'release_tag': tag,
                'apk_asset': ANDROID_APK_ASSET,
                'apk_sha256': apk_sha,
                'mirror_base_path': f'/app-releases/{tag}',
                'prerelease': is_prerelease,
            }
            break

    runtime_candidates: list[tuple[tuple[Any, ...], tuple[Any, ...], int, int, str, str, bool, str, dict[str, Any]]] = []
    for rel_rank, unified_tiebreak, neg_idx, tag, _, is_prerelease, assets in ranked_releases:
        for asset_name, asset_obj in sorted(assets.items()):
            match = ANDROID_RUNTIME_ARCHIVE_RE.fullmatch(asset_name)
            if not match:
                continue
            studio_ver = match.group(1)
            manifest_name = f'{asset_name}.json'
            sig_name = f'{manifest_name}.sig'
            if manifest_name not in assets or sig_name not in assets:
                continue
            studio_rank = opl_semver_rank_key(studio_ver) or (0, 0, 0, 0, 0, ())
            rt_prerelease = is_prerelease or ('-' in studio_ver)
            runtime_candidates.append(
                (studio_rank, rel_rank, unified_tiebreak, neg_idx, tag, studio_ver, rt_prerelease, asset_name, asset_obj)
            )

    runtime_candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)

    android_runtime: dict[str, Any] | None = None
    for _, _, _, _, tag, studio_ver, rt_prerelease, asset_name, asset_obj in runtime_candidates:
        manifest_name = f'{asset_name}.json'
        sig_name = f'{manifest_name}.sig'
        archive_sha = _normalize_digest(asset_obj.get('digest'))
        if archive_sha is None and checksum_fetcher is not None:
            try:
                manifest_doc = json.loads(checksum_fetcher(tag, manifest_name))
                archive_sha = _normalize_digest(manifest_doc.get('archive_sha256'))
            except Exception:
                archive_sha = None
        if archive_sha is not None:
            android_runtime = {
                'studio_version': studio_ver,
                'release_tag': tag,
                'archive_asset': asset_name,
                'archive_sha256': archive_sha,
                'manifest_asset': manifest_name,
                'signature_asset': sig_name,
                'signature_namespace': ANDROID_RUNTIME_SIGNATURE_NAMESPACE,
                'mirror_base_path': f'/app-releases/{tag}',
                'prerelease': rt_prerelease,
            }
            break

    return android_carrier, android_runtime


def compute_official_profile_digest(cat_doc: dict[str, Any]) -> str:
    pkg_tuples: list[tuple[str, str, str]] = []
    for pkg in (cat_doc.get('packages') or []):
        if not isinstance(pkg, dict):
            continue
        manifest = pkg.get('manifest') if isinstance(pkg.get('manifest'), dict) else {}
        visibility = str(pkg.get('visibility') or manifest.get('visibility') or 'public')
        admission = str(manifest.get('publication_channel_admission') or pkg.get('publication_channel_admission') or '')
        if visibility != 'public' or admission == 'retired':
            continue
        v2_rel = manifest.get('v2_release') if isinstance(manifest.get('v2_release'), dict) else (pkg.get('v2_release') or {})
        codex_surface = manifest.get('codex_surface') if isinstance(manifest.get('codex_surface'), dict) else (pkg.get('codex_surface') or {})
        pkg_tuples.append((
            str(pkg.get('package_id') or manifest.get('package_id') or ''),
            str(v2_rel.get('version') or pkg.get('version') or manifest.get('version') or ''),
            str(
                pkg.get('payload_sha256')
                or v2_rel.get('payload_sha256')
                or codex_surface.get('carrier_source_commit')
                or ''
            ),
        ))
    pkg_tuples.sort()
    return 'sha256:' + hashlib.sha256(json.dumps(pkg_tuples, separators=(',', ':')).encode('utf-8')).hexdigest()


def default_live_sources(
    *,
    framework_repo: str,
    shell_repo: str,
    carrier_repo: str,
    catalog_repo: str,
    carrier_manifest_asset: str,
) -> dict[str, Any]:
    fw_releases = _gh_json(f'repos/{framework_repo}/releases?per_page=15')
    ranked_fw: list[tuple[tuple[Any, ...], int, int, dict[str, Any], str, str]] = []
    for idx, rel in enumerate(fw_releases if isinstance(fw_releases, list) else []):
        if not isinstance(rel, dict) or rel.get('draft') or rel.get('prerelease'):
            continue
        tag = str(rel.get('tag_name') or '')
        ver = parse_framework_release_tag(tag)
        rank = opl_semver_rank_key(ver) if ver else None
        if ver and rank is not None:
            ranked_fw.append((rank, 0 if tag.startswith('v') else -1, -idx, rel, tag, ver))
    ranked_fw.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)

    selected_fw = None
    for _, _, _, rel, tag, ver in ranked_fw:
        tar_name = f'one-person-lab-framework-{ver}.tar.gz'
        sha_name = f'{tar_name}.sha256'
        assets = {a.get('name'): a for a in (rel.get('assets') or [])}
        if tar_name in assets and sha_name in assets:
            digest = str(assets[tar_name].get('digest') or '').removeprefix('sha256:')
            if len(digest) != 64:
                with tempfile.TemporaryDirectory(prefix='opl-fw-sha-') as td:
                    subprocess.run(
                        ['gh', 'release', 'download', tag, '--repo', framework_repo, '--pattern', sha_name, '--dir', td, '--clobber'],
                        check=True,
                        capture_output=True,
                    )
                    digest = (Path(td) / sha_name).read_text(encoding='utf-8').strip().split()[0]
            if len(digest) == 64:
                selected_fw = {
                    'tag': tag,
                    'version': ver,
                    'sha256': digest,
                    'commit': _resolve_tag_commit(framework_repo, tag),
                }
                break
    if not selected_fw:
        raise ReleaseError(f'No verified published v* or framework-v* release found in {framework_repo}')

    dsh_index = _gh_release_asset_json(shell_repo, 'dsh-plugins-latest', 'dsh-plugin-index.json')
    raw_plugins = dsh_index.get('plugins')
    plugin_entries: list[tuple[str, dict[str, Any]]] = []
    if isinstance(raw_plugins, dict):
        for pkg_name, val in sorted(raw_plugins.items()):
            if isinstance(val, list) and val:
                stable_entry = next(
                    (e for e in val if isinstance(e, dict) and '-' not in str(e.get('version') or '')),
                    val[0] if isinstance(val[0], dict) else None,
                )
                if stable_entry is not None:
                    plugin_entries.append((str(pkg_name), stable_entry))
            elif isinstance(val, dict):
                plugin_entries.append((str(pkg_name), val))
    elif isinstance(raw_plugins, list):
        for item in raw_plugins:
            if isinstance(item, dict):
                pkg_name = str(item.get('name') or item.get('packageName') or item.get('id') or '')
                plugin_entries.append((pkg_name, item))
        plugin_entries.sort(key=lambda pair: pair[0])

    parts = []
    for pkg_name, entry in plugin_entries:
        short_id = pkg_name.split('/', 1)[-1] if pkg_name.startswith('@') else pkg_name
        pver = str(entry.get('version') or '')
        if short_id and pver:
            parts.append(f'{short_id}-{pver}')
    composition_id = '+'.join(parts) if parts else 'dsh-plugins-empty'

    latest_carrier = _gh_json(f'repos/{carrier_repo}/releases/latest')
    carrier_tag = str(latest_carrier['tag_name'])
    carrier_cm = _gh_release_asset_json(carrier_repo, carrier_tag, carrier_manifest_asset)

    carrier_releases = _gh_json(f'repos/{carrier_repo}/releases?per_page=20')
    android_carrier, android_runtime = discover_android_release_pointers(
        carrier_releases if isinstance(carrier_releases, list) else [],
        checksum_fetcher=lambda r_tag, a_name: _gh_release_asset_text(carrier_repo, r_tag, a_name),
    )

    cat_head = _gh_json(f'repos/{catalog_repo}/commits/main')
    cat_sha = str(cat_head['sha'])
    cat_tree = _gh_json(f'repos/{catalog_repo}/contents/catalog-index.json?ref={cat_sha}')
    if cat_tree.get('content'):
        cat_bytes = base64.b64decode(cat_tree['content'])
    else:
        raw = subprocess.run(['curl', '-fsSL', cat_tree['download_url']], capture_output=True, check=True)
        cat_bytes = raw.stdout
    cat_doc = json.loads(cat_bytes.decode('utf-8'))
    profile_digest = compute_official_profile_digest(cat_doc)

    result: dict[str, Any] = {
        'framework': selected_fw,
        'dsh_composition_id': composition_id,
        'app_tag': carrier_tag,
        'app_manifest': carrier_cm,
        'catalog_commit': cat_sha,
        'official_profile_digest': profile_digest,
    }
    if android_carrier is not None:
        result['android_carrier'] = android_carrier
    if android_runtime is not None:
        result['android_runtime'] = android_runtime
    return result


def assemble_canary_snapshot(
    channels_dir: Path | str,
    *,
    framework_repo: str = '',
    shell_repo: str = '',
    carrier_repo: str = '',
    catalog_repo: str = '',
    carrier_manifest_asset: str = '',
    snapshot_id: str | None = None,
    published_at: str | None = None,
    force: bool = False,
    promote_initial_stable: bool = False,
    source_fetcher: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    root = Path(channels_dir)
    canary_path = root / 'canary' / 'manifest.json'
    base_template = validate_channel_manifest(
        read_json(canary_path), expected_channel='canary',
    ) if canary_path.exists() else {}
    if source_fetcher is not None:
        live = source_fetcher()
    else:
        if not all((framework_repo, shell_repo, carrier_repo, catalog_repo, carrier_manifest_asset)):
            raise ReleaseError(
                'assemble-canary-snapshot requires --framework-repo, --shell-repo, --carrier-repo, --catalog-repo, and --carrier-manifest-asset'
            )
        live = default_live_sources(
            framework_repo=framework_repo,
            shell_repo=shell_repo,
            carrier_repo=carrier_repo,
            catalog_repo=catalog_repo,
            carrier_manifest_asset=carrier_manifest_asset,
        )
    fw = live['framework']
    app_cm = live['app_manifest']
    app_tag = live['app_tag']
    app_ver = str(app_cm.get('release_version') or app_cm.get('version') or app_tag.lstrip('v'))
    updater_ver = str(app_cm.get('updater_version') or app_ver)
    shell_fp = str(
        app_cm.get('shell_fingerprint')
        or (base_template.get('desktop_carrier') or {}).get('shell_fingerprint')
        or ''
    )

    now_dt = datetime.now(timezone.utc)
    pub_iso = published_at or now_dt.strftime('%Y-%m-%dT%H:%M:%SZ')
    snap_id = snapshot_id or f"{now_dt.strftime('%Y-%m-%dT%H-%M-%SZ')}-fw{fw['version']}-{live['catalog_commit'][:7]}"

    candidate: dict[str, Any] = {
        'schema': 'opl_channel_manifest.v1',
        'channel': 'snapshot',
        'snapshot_id': snap_id,
        'published_at': pub_iso,
        'min_shell_abi': int(base_template.get('min_shell_abi') or 1),
        'desktop_carrier': {
            'display_version': app_ver,
            'updater_version': updater_ver,
            'shell_fingerprint': shell_fp,
            'standard_release_tag': app_tag,
            'full_baseline_tag': app_tag,
            'mirror_base_path': f'/app-releases/{app_tag}',
        },
        'opl_base': {
            'version': fw['version'],
            'commit': fw['commit'],
            'archive_path': f"/framework-releases/{fw['tag']}/one-person-lab-framework-{fw['version']}.tar.gz",
            'sha256': fw['sha256'],
            'min_shell_abi': int((base_template.get('opl_base') or {}).get('min_shell_abi') or 1),
        },
        'dsh_plugins': {
            'composition_id': live['dsh_composition_id'],
            'manifest_path': '/dsh-plugins/dsh-plugin-index.json',
            'reload_mode': str((base_template.get('dsh_plugins') or {}).get('reload_mode') or 'renderer_reload'),
        },
        'runtime_engines': base_template.get('runtime_engines')
        or {
            'codex_cli': {'version': '0.174.0'},
            'agy_cli': {'version': '1.5.24', 'fallback_harness': 'embedded_gemini_l2'},
        },
        'catalog_snapshot': {
            'index_path': '/catalog/catalog-index.json',
            'catalog_commit': live['catalog_commit'],
            'official_profile_digest': live['official_profile_digest'],
        },
    }
    if live.get('android_carrier') is not None:
        candidate['android_carrier'] = live['android_carrier']
    if live.get('android_runtime') is not None:
        candidate['android_runtime'] = live['android_runtime']
    validate_channel_manifest(candidate, expected_channel='snapshot')

    if canary_path.exists() and not force:
        cur = validate_channel_manifest(read_json(canary_path), expected_channel='canary')
        same = (
            (cur.get('opl_base') or {}).get('version') == candidate['opl_base']['version']
            and (cur.get('opl_base') or {}).get('commit') == candidate['opl_base']['commit']
            and (cur.get('dsh_plugins') or {}).get('composition_id') == candidate['dsh_plugins']['composition_id']
            and (cur.get('desktop_carrier') or {}).get('standard_release_tag') == candidate['desktop_carrier']['standard_release_tag']
            and (cur.get('desktop_carrier') or {}).get('shell_fingerprint') == candidate['desktop_carrier']['shell_fingerprint']
            and (cur.get('android_carrier') or None) == candidate.get('android_carrier')
            and (cur.get('android_runtime') or None) == candidate.get('android_runtime')
            and (cur.get('runtime_engines') or {}) == candidate['runtime_engines']
            and (cur.get('catalog_snapshot') or {}).get('official_profile_digest')
            == candidate['catalog_snapshot']['official_profile_digest']
        )
        if same:
            if promote_initial_stable:
                promote_channel(root, snapshot_id=cur['snapshot_id'], expected_previous_snapshot_id='')
            return {
                'status': 'unchanged',
                'snapshot_id': cur['snapshot_id'],
                'opl_base_version': fw['version'],
                'dsh_composition_id': live['dsh_composition_id'],
            }

    pub = publish_channel_snapshot(
        root, candidate, update_canary=True,
        expected_previous_snapshot_id=base_template.get('snapshot_id', ''),
        expected_previous_epoch=base_template.get('channel_epoch', 0),
    )
    if promote_initial_stable:
        promote_channel(root, snapshot_id=snap_id, target_channel='stable', published_at=pub_iso,
                        expected_previous_snapshot_id='')
        pub['initial_stable_synced'] = True
    return pub
