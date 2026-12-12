from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from opl_release.channels import (
    build_channel_qualification_receipt,
    match_carrier_qualification_attestation,
    promote_channel,
    publish_channel_snapshot,
    rollback_channel,
    validate_channel_manifest,
)
from opl_release.cli import main as cli_main
from opl_release.common import ReleaseError, read_json, write_json


def _sample_manifest(snapshot_id: str, *, min_shell_abi: int = 1, base_abi: int = 1,
                     published_at: str = '2026-12-05T08:20:00Z') -> dict:
    return {
        'schema': 'opl_channel_manifest.v1',
        'channel': 'snapshot',
        'snapshot_id': snapshot_id,
        'published_at': published_at,
        'min_shell_abi': min_shell_abi,
        'desktop_carrier': {
            'display_version': '1.0.0',
            'updater_version': '1.0.0',
            'standard_release_tag': 'v1.0.0',
            'full_baseline_tag': 'v1.0.0',
            'mirror_base_path': '/app-releases/v1.0.0',
        },
        'opl_base': {
            'version': '0.3.37',
            'commit': '5de2d017f',
            'archive_path': '/framework-releases/framework-v0.3.37/one-person-lab-framework-0.3.37.tar.gz',
            'min_shell_abi': base_abi,
        },
        'dsh_plugins': {
            'composition_id': 'opl-studio-client-0.1.32',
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
    def test_cli_cas_replay_and_explicit_rollback(self):
        with tempfile.TemporaryDirectory() as td, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            root = Path(td)
            old = _sample_manifest('old', published_at='2026-12-05T01:00:00Z')
            new = _sample_manifest('new', published_at='2026-12-05T02:00:00Z')
            for doc in [old, new]:
                write_json(root / 'candidate.json', doc)
                self.assertEqual(cli_main(['publish-channel-snapshot', '--input', str(root / 'candidate.json'),
                                           '--channels-dir', td]), 0)
            stable = root / 'stable/manifest.json'
            canary = root / 'canary/manifest.json'
            args = ['promote-channel', '--channels-dir', td, '--snapshot-id']
            expected = '--expected-previous-snapshot-id'
            epoch = '--expected-previous-epoch'
            self.assertEqual(cli_main([*args, 'old', expected, '', epoch, '0']), 0)
            self.assertEqual(cli_main([*args, 'new', expected, '', epoch, '0']), 1)
            upgrade = [*args, 'new', expected, 'old', epoch, '1']
            self.assertEqual(cli_main(upgrade), 0)
            self.assertEqual(cli_main(upgrade), 0)
            self.assertEqual(read_json(stable)['channel_epoch'], 2)
            self.assertEqual(cli_main([*args, 'old']), 1)
            write_json(root / 'candidate.json', old)
            self.assertEqual(cli_main(['publish-channel-snapshot', '--input', str(root / 'candidate.json'),
                                       '--channels-dir', td]), 1)
            self.assertEqual([read_json(p)['snapshot_id'] for p in (canary, stable)], ['new', 'new'])
            rollback = ['rollback-channel', '--channels-dir', td, '--to-snapshot-id', 'old', expected, 'new']
            self.assertEqual(cli_main([*rollback, epoch, '1']), 1)
            self.assertEqual(cli_main([*rollback, epoch, '2']), 0)
            self.assertEqual(cli_main([*rollback, epoch, '2']), 0)
            self.assertEqual(cli_main(upgrade), 1)
            self.assertEqual(read_json(stable)['channel_epoch'], 3)
            self.assertEqual(read_json(stable)['snapshot_id'], 'old')

    def test_one_winner_for_two_canary_writers_and_recovery_after_snapshot_write(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            origin = _sample_manifest('initial')
            pointer = root / 'canary/manifest.json'

            def fail_pointer(path, value):
                if path == pointer:
                    raise OSError('interrupted')
                write_json(path, value)

            with patch('opl_release.channels.write_json', side_effect=fail_pointer):
                with self.assertRaisesRegex(OSError, 'interrupted'):
                    publish_channel_snapshot(root, origin, expected_previous_snapshot_id='')
            self.assertTrue((root / 'snapshots/initial.json').exists())
            self.assertFalse(pointer.exists())
            publish_channel_snapshot(root, origin, expected_previous_snapshot_id='')

            def race(hour):
                candidate = _sample_manifest(f'candidate-{hour}', published_at=f'2026-12-05T{hour}:00:00Z')
                try:
                    publish_channel_snapshot(root, candidate, expected_previous_snapshot_id='initial',
                                             expected_previous_epoch=1)
                except ReleaseError as exc:
                    self.assertIn('CAS mismatch', str(exc))
                    return None
                return candidate['snapshot_id']

            with ThreadPoolExecutor(max_workers=2) as pool:
                winners = list(filter(None, pool.map(race, (10, 11))))
            self.assertEqual(winners, [read_json(pointer)['snapshot_id']])
            self.assertEqual(read_json(pointer)['channel_epoch'], 2)

    def test_publish_promote_unchanged_and_rollback_channel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            channels_dir = Path(td) / 'channels'
            s1 = _sample_manifest('2026-12-05T06-00-00Z-s1', published_at='2026-12-05T06:00:00Z')
            pub1 = publish_channel_snapshot(channels_dir, s1, update_canary=True)
            self.assertEqual(pub1['status'], 'snapshot_published')
            self.assertTrue((channels_dir / 'snapshots' / '2026-12-05T06-00-00Z-s1.json').exists())
            self.assertEqual(read_json(channels_dir / 'canary' / 'manifest.json')['channel'], 'canary')

            prom1 = promote_channel(channels_dir, target_channel='stable', published_at='2026-12-05T07:00:00Z')
            self.assertEqual(prom1['status'], 'channel_promoted')
            self.assertEqual(prom1['snapshot_id'], '2026-12-05T06-00-00Z-s1')

            noop = promote_channel(channels_dir, target_channel='stable', published_at='2026-12-05T07:05:00Z')
            self.assertEqual(noop['status'], 'unchanged')

            s2 = _sample_manifest('2026-12-05T08-00-00Z-s2', min_shell_abi=2, base_abi=2, published_at='2026-12-05T08:00:00Z')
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

    def test_qualification_receipt_gates_same_digest_stable_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            channels_dir = Path(td) / 'channels'
            s1 = _sample_manifest('2026-12-05T09-00-00Z-weekly')
            publish_channel_snapshot(channels_dir, s1, update_canary=True)

            with self.assertRaisesRegex(ReleaseError, 'requires a verified --qualification-receipt'):
                promote_channel(channels_dir, target_channel='stable', require_qualification=True)

            failed_receipt = build_channel_qualification_receipt(
                channels_dir,
                snapshot_id='2026-12-05T09-00-00Z-weekly',
                clean_vm_install_login='passed',
                ui_all_pages_walkthrough='failed',
                ux_cognitive_review='passed',
            )
            with self.assertRaisesRegex(ReleaseError, 'ui_all_pages_walkthrough'):
                promote_channel(
                    channels_dir,
                    target_channel='stable',
                    qualification_receipt=failed_receipt,
                    require_qualification=True,
                )

            passed_receipt = build_channel_qualification_receipt(
                channels_dir,
                snapshot_id='2026-12-05T09-00-00Z-weekly',
                clean_vm_install_login='passed',
                ui_all_pages_walkthrough='passed',
                ux_cognitive_review='passed',
            )
            res = promote_channel(
                channels_dir,
                target_channel='stable',
                qualification_receipt=passed_receipt,
                require_qualification=True,
                published_at='2026-12-05T10:00:00Z',
            )
            self.assertEqual(res['status'], 'channel_promoted')
            self.assertTrue(res['qualification_verified'])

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

    def test_cli_channel_and_qualification_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            channels_dir = tmp_path / 'channels'
            src_file = tmp_path / 'candidate.json'
            receipt_file = tmp_path / 'qual-receipt.json'
            write_json(src_file, _sample_manifest('2026-12-05T08-20-00Z-cli'))

            self.assertEqual(
                cli_main(['publish-channel-snapshot', '--channels-dir', str(channels_dir), '--input', str(src_file)]),
                0,
            )
            self.assertEqual(
                cli_main([
                    'emit-channel-qualification',
                    '--channels-dir', str(channels_dir),
                    '--snapshot-id', '2026-12-05T08-20-00Z-cli',
                    '--clean-vm-install-login', 'passed',
                    '--ui-all-pages-walkthrough', 'passed',
                    '--ux-cognitive-review', 'passed',
                    '--output', str(receipt_file),
                ]),
                0,
            )
            self.assertEqual(
                cli_main([
                    'promote-channel',
                    '--channels-dir', str(channels_dir),
                    '--target-channel', 'stable',
                    '--qualification-receipt', str(receipt_file),
                    '--require-qualification',
                    '--published-at', '2026-12-05T08:25:00Z',
                ]),
                0,
            )
            self.assertEqual(read_json(channels_dir / 'stable' / 'manifest.json')['snapshot_id'], '2026-12-05T08-20-00Z-cli')

    def test_optional_ux_cognitive_review_and_assemble_canary_snapshot(self) -> None:
        from opl_release.assemble_snapshot import assemble_canary_snapshot

        with tempfile.TemporaryDirectory() as td:
            channels_dir = Path(td) / 'channels'
            mock_sources = {
                'framework': {
                    'tag': 'framework-v0.3.38',
                    'version': '0.3.38',
                    'commit': 'a6ed45a7b4379cb10116d713b3d06ccdad308ebf',
                    'sha256': '0c4de94131f44c78d51db536f047e22002e0bc0cfce2518c0eaaefc02fa00d3f',
                },
                'dsh_composition_id': 'opl-studio-client-0.1.34+opl-agy-native-0.1.8+1234567890',
                'app_tag': 'v1.0.0',
                'app_manifest': {
                    'version': '1.0.0',
                    'updater_version': '1.0.0',
                    'shell_fingerprint': 'sha256:' + 'a' * 64,
                },
                'catalog_commit': '0b184a0b8bd6f329d2c70acd0864725b2f9fb398',
                'official_profile_digest': 'sha256:' + 'b' * 64,
            }
            res = assemble_canary_snapshot(
                channels_dir,
                snapshot_id='2026-12-06T10-45-00Z-fw0.3.38',
                published_at='2026-12-06T10:45:00Z',
                source_fetcher=lambda: mock_sources,
            )
            self.assertEqual(res['status'], 'snapshot_published')

            noop = assemble_canary_snapshot(channels_dir, source_fetcher=lambda: mock_sources)
            self.assertEqual(noop['status'], 'unchanged')

            # A slow discovery run must not supersede a newer channel decision,
            # even when that decision rolled back to the same snapshot ID.
            def change_while_fetching():
                replacement = _sample_manifest('temporary', published_at='2026-12-06T10:46:00Z')
                publish_channel_snapshot(channels_dir, replacement)
                rollback_channel(channels_dir, target_channel='canary', to_snapshot_id=res['snapshot_id'])
                return mock_sources

            with self.assertRaisesRegex(ReleaseError, 'CAS mismatch'):
                assemble_canary_snapshot(
                    channels_dir, source_fetcher=change_while_fetching, force=True,
                    snapshot_id='delayed', published_at='2026-12-06T10:47:00Z',
                )
            self.assertEqual(read_json(channels_dir / 'canary/manifest.json')['snapshot_id'], res['snapshot_id'])

            opt_receipt = build_channel_qualification_receipt(
                channels_dir,
                snapshot_id='2026-12-06T10-45-00Z-fw0.3.38',
                clean_vm_install_login='passed',
                ui_all_pages_walkthrough='passed',
                ux_cognitive_review='optional',
            )
            self.assertEqual(opt_receipt['status'], 'passed')
            prom = promote_channel(
                channels_dir,
                target_channel='stable',
                qualification_receipt=opt_receipt,
                require_qualification=True,
                published_at='2026-12-06T10:50:00Z',
            )
            self.assertEqual(prom['status'], 'channel_promoted')

            failed_ux = build_channel_qualification_receipt(
                channels_dir,
                snapshot_id='2026-12-06T10-45-00Z-fw0.3.38',
                clean_vm_install_login='passed',
                ui_all_pages_walkthrough='passed',
                ux_cognitive_review='failed',
            )
            self.assertEqual(failed_ux['status'], 'failed')
            with self.assertRaisesRegex(ReleaseError, 'ux_cognitive_review'):
                promote_channel(
                    channels_dir,
                    target_channel='stable',
                    qualification_receipt=failed_ux,
                    require_qualification=True,
                )

    def test_android_carrier_and_runtime_optional_pointers_and_discovery(self) -> None:
        from opl_release.assemble_snapshot import assemble_canary_snapshot, discover_android_release_pointers

        releases = [
            {
                'tag_name': 'android-v1.0.1-beta.4',
                'draft': False,
                'prerelease': True,
                'assets': [
                    {'name': 'OnePersonLab-Android-arm64.apk', 'digest': 'sha256:' + 'c' * 64},
                    {'name': 'Android-SHA256SUMS.txt'},
                    {'name': 'opl-studio-android-0.1.35-linux-arm64.tar.zst', 'digest': 'sha256:' + 'd' * 64},
                    {'name': 'opl-studio-android-0.1.35-linux-arm64.tar.zst.json'},
                    {'name': 'opl-studio-android-0.1.35-linux-arm64.tar.zst.json.sig'},
                ],
            }
        ]
        carrier, runtime = discover_android_release_pointers(releases)
        assert carrier is not None
        assert runtime is not None
        self.assertEqual(carrier['display_version'], '1.0.1-beta.4')
        self.assertEqual(carrier['release_tag'], 'android-v1.0.1-beta.4')
        self.assertEqual(carrier['apk_sha256'], 'sha256:' + 'c' * 64)
        self.assertTrue(carrier['prerelease'])
        self.assertEqual(runtime['studio_version'], '0.1.35')
        self.assertEqual(runtime['signature_namespace'], 'opl-studio-android-runtime-v1')
        self.assertEqual(runtime['archive_sha256'], 'sha256:' + 'd' * 64)

        with tempfile.TemporaryDirectory() as td:
            channels_dir = Path(td) / 'channels'
            mock_sources = {
                'framework': {
                    'tag': 'v0.4.0',
                    'version': '0.4.0',
                    'commit': 'a6ed45a7b4379cb10116d713b3d06ccdad308ebf',
                    'sha256': '0c4de94131f44c78d51db536f047e22002e0bc0cfce2518c0eaaefc02fa00d3f',
                },
                'dsh_composition_id': 'opl-studio-client-0.1.35',
                'app_tag': 'v1.0.1',
                'app_manifest': {
                    'version': '1.0.1',
                    'updater_version': '1.0.1',
                    'shell_fingerprint': 'sha256:' + 'a' * 64,
                },
                'android_carrier': carrier,
                'android_runtime': runtime,
                'catalog_commit': '0b184a0b8bd6f329d2c70acd0864725b2f9fb398',
                'official_profile_digest': 'sha256:' + 'b' * 64,
            }
            res1 = assemble_canary_snapshot(
                channels_dir,
                snapshot_id='2026-12-09T06-00-00Z-android1',
                published_at='2026-12-09T06:00:00Z',
                source_fetcher=lambda: mock_sources,
            )
            self.assertEqual(res1['status'], 'snapshot_published')
            canary_doc = read_json(channels_dir / 'canary' / 'manifest.json')
            self.assertEqual(canary_doc['android_carrier']['display_version'], '1.0.1-beta.4')
            self.assertEqual(canary_doc['android_runtime']['studio_version'], '0.1.35')

            self.assertEqual(
                assemble_canary_snapshot(channels_dir, source_fetcher=lambda: mock_sources)['status'],
                'unchanged',
            )

            updated_sources = json.loads(json.dumps(mock_sources))
            updated_sources['android_runtime']['studio_version'] = '0.1.36'
            updated_sources['android_runtime']['archive_asset'] = 'opl-studio-android-0.1.36-linux-arm64.tar.zst'
            res2 = assemble_canary_snapshot(
                channels_dir,
                snapshot_id='2026-12-09T06-10-00Z-android2',
                published_at='2026-12-09T06:10:00Z',
                source_fetcher=lambda: updated_sources,
            )
            self.assertEqual(res2['status'], 'snapshot_published')

            bad_manifest = _sample_manifest('2026-12-09T06-20-00Z-bad-android')
            bad_manifest['android_carrier'] = {
                'display_version': '1.0.1',
                'release_tag': 'v1.0.1',
                'apk_asset': 'OnePersonLab-Android-arm64.apk',
                'apk_sha256': 'not-a-sha',
                'mirror_base_path': '/app-releases/v1.0.1',
            }
            with self.assertRaisesRegex(ReleaseError, 'android_carrier.apk_sha256'):
                validate_channel_manifest(bad_manifest)

    def test_official_profile_digest_reads_nested_manifest_and_ignores_private_or_retired(self) -> None:
        from opl_release.assemble_snapshot import compute_official_profile_digest

        base_catalog = {
            'packages': [
                {
                    'package_id': 'pkg-a',
                    'visibility': 'public',
                    'payload_sha256': 'sha256:' + '1' * 64,
                    'manifest': {'v2_release': {'version': '1.0.0', 'payload_sha256': 'sha256:' + '1' * 64}},
                },
                {
                    'package_id': 'pkg-priv',
                    'visibility': 'authorized_only',
                    'payload_sha256': 'sha256:' + '2' * 64,
                    'manifest': {'v2_release': {'version': '2.0.0'}},
                },
                {
                    'package_id': 'pkg-retired',
                    'visibility': 'public',
                    'payload_sha256': 'sha256:' + '3' * 64,
                    'manifest': {'publication_channel_admission': 'retired', 'v2_release': {'version': '0.1.0'}},
                },
            ]
        }
        d1 = compute_official_profile_digest(base_catalog)
        mutated_private = json.loads(json.dumps(base_catalog))
        mutated_private['packages'][1]['payload_sha256'] = 'sha256:' + '9' * 64
        self.assertEqual(d1, compute_official_profile_digest(mutated_private))

        mutated_public = json.loads(json.dumps(base_catalog))
        mutated_public['packages'][0]['payload_sha256'] = 'sha256:' + '8' * 64
        self.assertNotEqual(d1, compute_official_profile_digest(mutated_public))

    def test_parse_framework_release_tag_accepts_standard_and_legacy_semver(self) -> None:
        from opl_release.assemble_snapshot import opl_semver_rank_key, parse_framework_release_tag

        self.assertEqual(parse_framework_release_tag('v0.4.0'), '0.4.0')
        self.assertEqual(parse_framework_release_tag('v1.0.0'), '1.0.0')
        self.assertEqual(parse_framework_release_tag('framework-v0.3.39'), '0.3.39')
        self.assertIsNone(parse_framework_release_tag('v1-final'))
        self.assertIsNone(parse_framework_release_tag('v01.2.3'))
        self.assertIsNone(parse_framework_release_tag('other-v1.0.0'))

        r_102 = opl_semver_rank_key('v1.0.2')
        r_beta10 = opl_semver_rank_key('android-v1.0.1-beta.10')
        r_beta2 = opl_semver_rank_key('android-v1.0.1-beta.2')
        r_cal = opl_semver_rank_key('v26.12.5')
        r_050 = opl_semver_rank_key('0.5.0')
        assert r_102 and r_beta10 and r_beta2 and r_cal and r_050
        self.assertGreater(r_102, r_beta10)
        self.assertGreater(r_beta10, r_beta2)
        self.assertGreater(r_beta2, r_cal)
        self.assertGreater(r_102, r_050)

    def test_discover_android_pointers_ranks_epoch1_unified_above_out_of_order_betas_and_isolates_stable_promotion(self) -> None:
        from opl_release.assemble_snapshot import discover_android_release_pointers

        releases = [
            {
                'tag_name': 'v26.12.5',
                'draft': False,
                'prerelease': False,
                'assets': [
                    {'name': 'OnePersonLab-Android-arm64.apk', 'digest': 'sha256:' + '1' * 64},
                ],
            },
            {
                'tag_name': 'android-v1.0.1-beta.2',
                'draft': False,
                'prerelease': True,
                'assets': [
                    {'name': 'OnePersonLab-Android-arm64.apk', 'digest': 'sha256:' + '2' * 64},
                    {'name': 'opl-studio-android-0.1.22-linux-arm64.tar.zst', 'digest': 'sha256:' + '3' * 64},
                    {'name': 'opl-studio-android-0.1.22-linux-arm64.tar.zst.json'},
                    {'name': 'opl-studio-android-0.1.22-linux-arm64.tar.zst.json.sig'},
                ],
            },
            {
                'tag_name': 'v1.0.2',
                'draft': False,
                'prerelease': False,
                'assets': [
                    {'name': 'OnePersonLab-Android-arm64.apk', 'digest': 'sha256:' + 'a' * 64},
                    {'name': 'opl-studio-android-1.0.2-linux-arm64.tar.zst', 'digest': 'sha256:' + 'b' * 64},
                    {'name': 'opl-studio-android-1.0.2-linux-arm64.tar.zst.json'},
                    {'name': 'opl-studio-android-1.0.2-linux-arm64.tar.zst.json.sig'},
                ],
            },
        ]
        carrier, runtime = discover_android_release_pointers(releases)
        assert carrier is not None and runtime is not None
        self.assertEqual(carrier['release_tag'], 'v1.0.2')
        self.assertEqual(carrier['display_version'], '1.0.2')
        self.assertFalse(carrier['prerelease'])
        self.assertEqual(runtime['release_tag'], 'v1.0.2')
        self.assertEqual(runtime['studio_version'], '1.0.2')
        self.assertFalse(runtime['prerelease'])

        with tempfile.TemporaryDirectory() as td:
            channels_dir = Path(td) / 'channels'
            s_beta = _sample_manifest('2026-12-09T07-00-00Z-beta', published_at='2026-12-09T07:00:00Z')
            s_beta['android_carrier'] = {
                'display_version': '1.0.1-beta.6',
                'release_tag': 'android-v1.0.1-beta.6',
                'apk_asset': 'OnePersonLab-Android-arm64.apk',
                'apk_sha256': 'sha256:' + 'c' * 64,
                'mirror_base_path': '/app-releases/android-v1.0.1-beta.6',
                'prerelease': True,
            }
            s_beta['android_runtime'] = {
                'studio_version': '0.1.22-beta.1',
                'release_tag': 'android-v1.0.1-beta.6',
                'archive_asset': 'opl-studio-android-0.1.22-beta.1-linux-arm64.tar.zst',
                'archive_sha256': 'sha256:' + 'd' * 64,
                'manifest_asset': 'opl-studio-android-0.1.22-beta.1-linux-arm64.tar.zst.json',
                'signature_asset': 'opl-studio-android-0.1.22-beta.1-linux-arm64.tar.zst.json.sig',
                'signature_namespace': 'opl-studio-android-runtime-v1',
                'mirror_base_path': '/app-releases/android-v1.0.1-beta.6',
                'prerelease': True,
            }
            publish_channel_snapshot(channels_dir, s_beta, update_canary=True)
            self.assertIn('android_carrier', read_json(channels_dir / 'canary' / 'manifest.json'))
            promote_channel(channels_dir, target_channel='stable', published_at='2026-12-09T07:05:00Z')
            stable_after_beta = read_json(channels_dir / 'stable' / 'manifest.json')
            self.assertNotIn('android_carrier', stable_after_beta)
            self.assertNotIn('android_runtime', stable_after_beta)

            s_ga = _sample_manifest('2026-12-09T08-00-00Z-ga102', published_at='2026-12-09T08:00:00Z')
            s_ga['android_carrier'] = carrier
            s_ga['android_runtime'] = runtime
            publish_channel_snapshot(channels_dir, s_ga, update_canary=True)
            promote_channel(channels_dir, target_channel='stable', published_at='2026-12-09T08:05:00Z')
            stable_ga = read_json(channels_dir / 'stable' / 'manifest.json')
            self.assertEqual(stable_ga['android_carrier']['display_version'], '1.0.2')
            self.assertEqual(stable_ga['android_runtime']['studio_version'], '1.0.2')

            s_next_beta = _sample_manifest('2026-12-09T09-00-00Z-beta103', published_at='2026-12-09T09:00:00Z')
            s_next_beta['android_carrier'] = {
                **s_beta['android_carrier'],
                'display_version': '1.0.3-beta.1',
                'release_tag': 'android-v1.0.3-beta.1',
            }
            s_next_beta['android_runtime'] = {
                **s_beta['android_runtime'],
                'studio_version': '1.0.3-beta.1',
                'release_tag': 'android-v1.0.3-beta.1',
            }
            publish_channel_snapshot(channels_dir, s_next_beta, update_canary=True)
            receipt_next = build_channel_qualification_receipt(
                channels_dir,
                snapshot_id='2026-12-09T09-00-00Z-beta103',
                clean_vm_install_login='passed',
                ui_all_pages_walkthrough='passed',
                ux_cognitive_review='optional',
            )
            promote_channel(
                channels_dir,
                target_channel='stable',
                qualification_receipt=receipt_next,
                require_qualification=True,
                published_at='2026-12-09T09:05:00Z',
            )
            canary_after = read_json(channels_dir / 'canary' / 'manifest.json')
            stable_after = read_json(channels_dir / 'stable' / 'manifest.json')
            self.assertEqual(canary_after['android_carrier']['display_version'], '1.0.3-beta.1')
            self.assertEqual(stable_after['android_carrier']['display_version'], '1.0.2')
            self.assertEqual(stable_after['android_runtime']['studio_version'], '1.0.2')

    def test_match_carrier_qualification_attestation_requires_exact_four_fingerprint_cohort(self):
        snap = _sample_manifest('2026-12-10T04-00-00Z-s1')
        snap['desktop_carrier']['shell_fingerprint'] = 'sha256:' + ('a' * 64)
        snap['opl_base']['commit'] = '78494d5b30ac63cbdb645c0556ce89db08fedf2f'
        snap['dsh_plugins']['composition_id'] = 'opl-host-core-0.1.43+opl-studio-client-0.1.53'
        snap['runtime_engines']['codex_cli']['version'] = '0.174.0'

        base_attestation = {
            'schema': 'opl_app_release_attestation.v1',
            'status': 'passed',
            'clean_vm_ui_qualification': {
                'schema': 'opl_clean_vm_ui_qualification_summary.v1',
                'status': 'passed',
                'clean_vm_install_login': 'passed',
                'ui_all_pages_walkthrough': 'passed',
                'surface_count': 7,
                'violation_count': 0,
                'screenshot_count': 7,
                'shell_fingerprint': 'sha256:' + ('a' * 64),
                'framework_sha': '78494d5b30ac63cbdb645c0556ce89db08fedf2f',
                'codex_version': '0.174.0',
                'dsh_composition_id': 'opl-host-core-0.1.43+opl-studio-client-0.1.53',
                'run_url': 'https://github.com/gaofeng21cn/one-person-lab-app/actions/runs/999',
                'ui_atlas_ref': 'opl-standard-vm-smoke-999',
            },
        }
        self.assertEqual(
            match_carrier_qualification_attestation(base_attestation, snap),
            {
                'run_url': 'https://github.com/gaofeng21cn/one-person-lab-app/actions/runs/999',
                'ui_atlas_ref': 'opl-standard-vm-smoke-999',
            },
        )

        for field, bad_val in (
            ('shell_fingerprint', 'sha256:' + ('b' * 64)),
            ('framework_sha', 'deadbeef'),
            ('codex_version', '0.175.0'),
            ('dsh_composition_id', 'opl-host-core-0.1.44+opl-studio-client-0.1.53'),
            ('violation_count', 1),
            ('surface_count', 6),
        ):
            mutated = json.loads(json.dumps(base_attestation))
            mutated['clean_vm_ui_qualification'][field] = bad_val
            self.assertIsNone(match_carrier_qualification_attestation(mutated, snap), f'Expected mismatch for {field}')

    def test_promote_and_rollback_cas_preconditions_and_atomic_locked_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            channels_dir = Path(tmp) / 'channels'
            s1 = _sample_manifest('2026-12-11T00-00-00Z-s1', published_at='2026-12-11T00:00:00Z')
            s2 = _sample_manifest('2026-12-11T01-00-00Z-s2', published_at='2026-12-11T01:00:00Z')
            s2['opl_base']['version'] = '0.6.1'
            publish_channel_snapshot(channels_dir, s1, update_canary=True)
            publish_channel_snapshot(channels_dir, s2, update_canary=True)

            # Initial promote expects empty previous snapshot ""
            with self.assertRaisesRegex(ReleaseError, 'CAS mismatch'):
                promote_channel(
                    channels_dir,
                    snapshot_id=s1['snapshot_id'],
                    target_channel='stable',
                    expected_previous_snapshot_id='nonexistent-prev',
                )
            res1 = promote_channel(
                channels_dir,
                snapshot_id=s1['snapshot_id'],
                target_channel='stable',
                expected_previous_snapshot_id='',
            )
            self.assertEqual(res1['status'], 'channel_promoted')

            # Concurrent drift detected by expected_previous_snapshot_id fails closed without overwriting stable
            with self.assertRaisesRegex(ReleaseError, 'CAS mismatch'):
                promote_channel(
                    channels_dir,
                    snapshot_id=s2['snapshot_id'],
                    target_channel='stable',
                    expected_previous_snapshot_id='',
                )
            self.assertEqual(read_json(channels_dir / 'stable' / 'manifest.json')['snapshot_id'], s1['snapshot_id'])

            res2 = promote_channel(
                channels_dir,
                snapshot_id=s2['snapshot_id'],
                target_channel='stable',
                expected_previous_snapshot_id=s1['snapshot_id'],
            )
            self.assertEqual(res2['status'], 'channel_promoted')

            with self.assertRaisesRegex(ReleaseError, 'rollback CAS mismatch'):
                rollback_channel(
                    channels_dir,
                    to_snapshot_id=s1['snapshot_id'],
                    target_channel='stable',
                    expected_previous_snapshot_id='stale-snap',
                )
            rb = rollback_channel(
                channels_dir,
                to_snapshot_id=s1['snapshot_id'],
                target_channel='stable',
                expected_previous_snapshot_id=s2['snapshot_id'],
            )
            self.assertEqual(rb['status'], 'channel_rolled_back')
            self.assertEqual(rb['rolled_back_from'], s2['snapshot_id'])
            leftover_tmps = list(channels_dir.rglob('*.tmp'))
            self.assertEqual(leftover_tmps, [])


if __name__ == '__main__':
    unittest.main()
