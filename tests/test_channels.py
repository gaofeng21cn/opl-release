from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from opl_release.channels import (
    promote_channel,
    publish_channel_snapshot,
    rollback_channel,
    validate_channel_manifest,
)
from opl_release.cli import main as cli_main
from opl_release.common import ReleaseError, read_json, write_json


def _sample_manifest(snapshot_id: str, *, min_shell_abi: int = 1, base_abi: int = 1) -> dict:
    return {
        'schema': 'opl_channel_manifest.v1',
        'channel': 'snapshot',
        'snapshot_id': snapshot_id,
        'published_at': '2026-12-05T08:20:00Z',
        'min_shell_abi': min_shell_abi,
        'desktop_carrier': {
            'display_version': '26.12.5',
            'updater_version': '26.12.590',
            'standard_release_tag': 'v26.12.5',
            'full_baseline_tag': 'v26.12.5',
            'mirror_base_path': '/app-releases/v26.12.5',
        },
        'opl_base': {
            'version': '0.3.36',
            'commit': '2289087fe',
            'archive_path': '/framework-releases/v0.3.36/opl-framework-0.3.36.tar.zst',
            'min_shell_abi': base_abi,
        },
        'dsh_plugins': {
            'composition_id': 'dsh-plugins-26.12.5-1',
            'manifest_path': '/dsh-plugins/dsh-plugin-index.json',
            'reload_mode': 'renderer_reload',
        },
        'runtime_engines': {
            'codex_cli': {'version': '0.174.0'},
            'agy_cli': {'version': '1.5.24', 'fallback_harness': 'embedded_gemini_l2'},
        },
        'catalog_snapshot': {
            'index_path': '/catalog/catalog-index.json',
        },
    }


class ChannelManifestTests(unittest.TestCase):
    def test_publish_promote_and_rollback_channel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            channels_dir = Path(td) / 'channels'
            s1 = _sample_manifest('2026-12-05T06-00-00Z-s1')
            pub1 = publish_channel_snapshot(channels_dir, s1, update_canary=True)
            self.assertEqual(pub1['status'], 'snapshot_published')
            self.assertTrue((channels_dir / 'snapshots' / '2026-12-05T06-00-00Z-s1.json').exists())
            self.assertEqual(read_json(channels_dir / 'canary' / 'manifest.json')['channel'], 'canary')

            prom1 = promote_channel(channels_dir, target_channel='stable', published_at='2026-12-05T07:00:00Z')
            self.assertEqual(prom1['snapshot_id'], '2026-12-05T06-00-00Z-s1')
            stable_doc = read_json(channels_dir / 'stable' / 'manifest.json')
            self.assertEqual(stable_doc['channel'], 'stable')
            self.assertEqual(stable_doc['promoted_from'], 'canary:2026-12-05T06-00-00Z-s1')

            s2 = _sample_manifest('2026-12-05T08-00-00Z-s2', min_shell_abi=2, base_abi=2)
            publish_channel_snapshot(channels_dir, s2, update_canary=True)
            promote_channel(channels_dir, target_channel='stable', published_at='2026-12-05T08:10:00Z')
            self.assertEqual(read_json(channels_dir / 'stable' / 'manifest.json')['snapshot_id'], '2026-12-05T08-00-00Z-s2')

            rb = rollback_channel(
                channels_dir,
                to_snapshot_id='2026-12-05T06-00-00Z-s1',
                target_channel='stable',
                published_at='2026-12-05T08:15:00Z',
            )
            self.assertEqual(rb['status'], 'channel_rolled_back')
            self.assertEqual(rb['rolled_back_from'], '2026-12-05T08-00-00Z-s2')
            rolled = read_json(channels_dir / 'stable' / 'manifest.json')
            self.assertEqual(rolled['snapshot_id'], '2026-12-05T06-00-00Z-s1')
            self.assertEqual(rolled['rolled_back_from'], '2026-12-05T08-00-00Z-s2')

    def test_immutable_snapshot_conflict_and_shell_abi_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            channels_dir = Path(td) / 'channels'
            s1 = _sample_manifest('2026-12-05T06-00-00Z-imm')
            publish_channel_snapshot(channels_dir, s1, update_canary=False)

            tampered = dict(s1)
            tampered['min_shell_abi'] = 3
            with self.assertRaisesRegex(ReleaseError, 'already exists with different content'):
                publish_channel_snapshot(channels_dir, tampered, update_canary=False)

            bad_abi = _sample_manifest('2026-12-05T06-00-00Z-badabi', min_shell_abi=1, base_abi=2)
            with self.assertRaisesRegex(ReleaseError, 'min_shell_abi'):
                validate_channel_manifest(bad_abi)

    def test_cli_channel_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            channels_dir = tmp_path / 'channels'
            src_file = tmp_path / 'candidate.json'
            write_json(src_file, _sample_manifest('2026-12-05T08-20-00Z-cli'))

            rc1 = cli_main([
                'publish-channel-snapshot',
                '--channels-dir', str(channels_dir),
                '--input', str(src_file),
            ])
            self.assertEqual(rc1, 0)

            rc2 = cli_main([
                'promote-channel',
                '--channels-dir', str(channels_dir),
                '--target-channel', 'stable',
                '--published-at', '2026-12-05T08:25:00Z',
            ])
            self.assertEqual(rc2, 0)
            self.assertEqual(read_json(channels_dir / 'stable' / 'manifest.json')['snapshot_id'], '2026-12-05T08-20-00Z-cli')


if __name__ == '__main__':
    unittest.main()
