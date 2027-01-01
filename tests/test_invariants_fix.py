from __future__ import annotations

from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from opl_release.assemble_snapshot import opl_semver_rank_key as assemble_rank_key
from opl_release.channels import rollback_channel, validate_channel_manifest
from opl_release.common import ReleaseError, opl_semver_rank_key, write_json
from opl_release.prepare import plan_candidate

ROOT = Path(__file__).resolve().parents[1]


def _make_manifest(channel: str, snapshot_id: str, epoch: int, *, android_pre: bool = False) -> dict:
    doc = {
        'schema': 'opl_channel_manifest.v1',
        'channel': channel,
        'snapshot_id': snapshot_id,
        'channel_epoch': epoch,
        'published_at': '2027-01-01T00:00:00Z',
        'min_shell_abi': 1,
        'desktop_carrier': {
            'display_version': '1.0.0',
            'standard_release_tag': 'v1.0.0',
            'mirror_base_path': '/app-releases/v1.0.0',
        },
        'opl_base': {'version': '1.0.0', 'min_shell_abi': 1},
        'dsh_plugins': {'composition_id': 'comp-1', 'manifest_path': '/dsh-plugins/dsh-plugin-index.json'},
        'runtime_engines': {'codex_cli': {'version': '0.174.0'}, 'agy_cli': {'version': '1.5.24'}},
        'catalog_snapshot': {'schema_track': 'v2_release', 'index_path': '/catalog/catalog-index.json'},
    }
    if android_pre:
        doc['android_runtime'] = {
            'release_tag': 'android-runtime-1.0.1-beta.2',
            'studio_version': '1.0.1-beta.2',
            'archive_asset': 'Runtime-1.0.1-beta.2-linux-arm64.tar.zst',
            'manifest_asset': 'Runtime-1.0.1-beta.2-linux-arm64.tar.zst.json',
            'signature_asset': 'Runtime-1.0.1-beta.2-linux-arm64.tar.zst.sig',
            'signature_namespace': 'opl-studio-android-runtime-v1',
            'mirror_base_path': '/android/1.0.1-beta.2',
            'archive_sha256': 'sha256:' + 'a' * 64,
            'prerelease': True,
        }
    return doc


class ReleaseInvariantTests(unittest.TestCase):
    def test_prepare_and_assemble_share_epoch_aware_semver_rank(self):
        """INV-S04-26: Epoch-1 (1..19) outranks Epoch-0 (20+ CalVer) consistently in prepare & assemble."""
        self.assertIs(assemble_rank_key, opl_semver_rank_key)
        self.assertGreater(opl_semver_rank_key('1.0.0'), opl_semver_rank_key('26.12.5'))
        self.assertLess(opl_semver_rank_key('19.0.0'), opl_semver_rank_key('19.0.1'))
        self.assertGreater(opl_semver_rank_key('19.0.0'), opl_semver_rank_key('20.0.0'))

        # Regression: 26.12.5 (Epoch 0) declared while 1.0.0 (Epoch 1) is published must fail.
        cfg = {'tag_prefix': 'v', 'tag_suffix': '', 'delivery_paths': ['app']}
        published = {'version': '1.0.0', 'source_commit': 'abc123', 'kind': 'github_release'}
        with (
            patch('opl_release.prepare.git', return_value='def456'),
            patch('opl_release.prepare.read_declared_version', return_value='26.12.5'),
            patch('opl_release.prepare.delivery_changed', return_value=True),
            patch('opl_release.prepare.run', return_value=subprocess.CompletedProcess([], 0)),
        ):
            with self.assertRaisesRegex(ReleaseError, 'regresses'):
                plan_candidate(Path.cwd(), cfg, published)

        # Forward migration: 1.0.0 (Epoch 1) over published 26.12.5 (Epoch 0) is allowed.
        published_calver = {'version': '26.12.5', 'source_commit': 'abc123', 'kind': 'github_release'}
        with (
            patch('opl_release.prepare.git', return_value='def456'),
            patch('opl_release.prepare.read_declared_version', return_value='1.0.0'),
            patch('opl_release.prepare.delivery_changed', return_value=True),
            patch('opl_release.prepare.run', side_effect=[subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 1)]),
        ):
            plan = plan_candidate(Path.cwd(), cfg, published_calver)
        self.assertEqual(plan['status'], 'needs_release')
        self.assertEqual(plan['version'], '1.0.0')

    def test_verify_macos_release_pins_expected_github_repo(self):
        """INV-S04-27: verify-macos-release.sh enforces exact expected-repo enclosure URLs."""
        script = (ROOT / 'scripts/macos-sparkle-release/verify-macos-release.sh').read_text(encoding='utf-8')
        self.assertIn('--expected-repo', script)
        m = re.search(r'python3 - "\$APPCAST_PATH".*?<<\'PY\'\n(.*?)\nPY', script, flags=re.S)
        self.assertIsNotNone(m)
        py_snippet = m.group(1)

        with tempfile.TemporaryDirectory() as tmp:
            appcast = Path(tmp) / 'appcast.xml'

            def run_check(url: str, expected_repo: str = '', feed_url: str = '') -> subprocess.CompletedProcess:
                appcast.write_text(
                    f'''<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">
                      <channel><item>
                        <sparkle:shortVersionString>1.2.3</sparkle:shortVersionString>
                        <sparkle:version>123</sparkle:version>
                        <enclosure url="{url}" length="100" sparkle:edSignature="sig=="/>
                      </item></channel>
                    </rss>''',
                    encoding='utf-8',
                )
                return subprocess.run(
                    ['python3', '-c', py_snippet, str(appcast), '1.2.3', '123', '100', 'App.dmg', expected_repo, feed_url],
                    capture_output=True,
                    text=True,
                )

            ok = run_check('https://github.com/acme/app/releases/download/v1.2.3/App.dmg', 'acme/app', 'https://dl.example/appcast.xml')
            self.assertEqual(ok.returncode, 0, ok.stderr)

            evil = run_check('https://github.com/evil/repo/releases/download/v1.2.3/App.dmg', 'acme/app', 'https://dl.example/appcast.xml')
            self.assertNotEqual(evil.returncode, 0)

            empty_seg = run_check('https://github.com/releases/download/v1.2.3/App.dmg', '', 'https://dl.example/appcast.xml')
            self.assertNotEqual(empty_seg.returncode, 0)

    def test_validate_and_rollback_reject_prerelease_android_in_stable(self):
        """INV-S10-12: stable channel rejects Android prerelease blocks during validate & rollback."""
        pre_manifest = _make_manifest('stable', 'snap-pre', 5, android_pre=True)
        with self.assertRaisesRegex(ReleaseError, 'prerelease android_runtime'):
            validate_channel_manifest(pre_manifest, expected_channel='stable')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json(root / 'stable' / 'manifest.json', _make_manifest('stable', 'snap-cur', 4, android_pre=False))
            write_json(root / 'snapshots' / 'snap-pre.json', _make_manifest('snapshot', 'snap-pre', 4, android_pre=True))
            with self.assertRaisesRegex(ReleaseError, 'prerelease android_runtime'):
                rollback_channel(root, to_snapshot_id='snap-pre', target_channel='stable')
            # Clean rollback increments channel_epoch strictly.
            write_json(root / 'snapshots' / 'snap-good.json', _make_manifest('snapshot', 'snap-good', 2, android_pre=False))
            res = rollback_channel(root, to_snapshot_id='snap-good', target_channel='stable')
            self.assertEqual(res['status'], 'channel_rolled_back')
            self.assertEqual(validate_channel_manifest(
                __import__('json').loads((root / 'stable' / 'manifest.json').read_text()), expected_channel='stable'
            )['channel_epoch'], 5)


if __name__ == '__main__':
    unittest.main()
