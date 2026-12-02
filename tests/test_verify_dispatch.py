from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from opl_release import cli
from opl_release.common import ReleaseError
from opl_release.verify_dispatch import verify_central_dispatch, verify_dispatch_from_env


class VerifyDispatchTests(unittest.TestCase):
    def setUp(self):
        self.actor_id = 778899
        self.base_kwargs = {
            'control_run_id': '4200',
            'repository': 'example/widget',
            'workflow': 'nightly.yml',
            'expected_title': 'Widget Nightly [opl-release:4200]',
            'event_name': 'workflow_dispatch',
            'ref': 'refs/heads/main',
            'run_attempt': '1',
            'actor_id': str(self.actor_id),
            'run_id': '9001',
            'run_number': '15',
        }
        self.control_run = {
            'id': 4200,
            'repository': {'full_name': 'gaofeng21cn/opl-release'},
            'head_repository': {'full_name': 'gaofeng21cn/opl-release'},
            'path': '.github/workflows/control-daily-releases.yml',
            'event': 'schedule',
            'head_branch': 'main',
            'run_attempt': 1,
            'created_at': '2026-11-28T01:39:31Z',
        }
        self.current_run = {
            'id': 9001,
            'run_number': 15,
            'path': '.github/workflows/nightly.yml',
            'event': 'workflow_dispatch',
            'head_branch': 'main',
            'run_attempt': 1,
            'actor': {'id': self.actor_id},
            'display_title': 'Widget Nightly [opl-release:4200]',
            'created_at': '2026-11-28T01:40:00Z',
            'status': 'in_progress',
        }

    def test_accepts_unique_valid_central_dispatch_without_hardcoded_bot_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = Path(tmp) / 'event.json'
            ev.write_text(
                json.dumps({
                    'sender': {'id': self.actor_id},
                    'inputs': {'opl_release_control_run_id': '4200'},
                }),
                encoding='utf-8',
            )
            calls: list[str] = []

            def fake_gh(endpoint, **kwargs):
                calls.append(endpoint)
                if endpoint == 'repos/gaofeng21cn/opl-release/actions/runs/4200':
                    return self.control_run
                if endpoint == 'repos/example/widget/actions/runs/9001':
                    return self.current_run
                if endpoint.startswith('repos/example/widget/actions/workflows/nightly.yml/runs?'):
                    self.assertIn('per_page=20', endpoint)
                    self.assertNotIn('&page=', endpoint)
                    return {
                        'total_count': 4,
                        'workflow_runs': [
                            self.current_run,
                            # Cancelled older attempt for same dispatch must not block recovery.
                            {'id': 8995, 'run_number': 14, 'status': 'completed', 'conclusion': 'cancelled', 'display_title': 'Widget Nightly [opl-release:4200]'},
                            # Unrelated completed dispatch from earlier schedule must not block.
                            {'id': 8990, 'run_number': 13, 'status': 'completed', 'conclusion': 'success', 'display_title': 'Widget Nightly [opl-release:4199]'},
                            # Queued run behind current run must not cause current run to fail.
                            {'id': 9002, 'run_number': 16, 'status': 'queued', 'display_title': 'Widget Nightly [opl-release:4201]'},
                        ],
                    }
                raise AssertionError(endpoint)

            with patch('opl_release.verify_dispatch.gh', side_effect=fake_gh):
                res = verify_central_dispatch(**self.base_kwargs, event_path=ev)
        self.assertEqual(res['status'], 'verified')
        self.assertEqual(res['control_run_id'], '4200')
        self.assertEqual(res['actor_id'], str(self.actor_id))
        self.assertEqual(res['run_id'], '9001')
        self.assertEqual(len(calls), 3)

    def test_rejects_actor_mismatch_input_mismatch_and_bad_current_run(self):
        with self.assertRaisesRegex(ReleaseError, 'triggering actor ID'):
            verify_central_dispatch(**{**self.base_kwargs, 'actor_id': 'not-an-id'})

        with self.assertRaisesRegex(ReleaseError, 'configured dispatch actor'):
            verify_central_dispatch(**self.base_kwargs, expected_actor_id='999999')

        with tempfile.TemporaryDirectory() as tmp:
            ev = Path(tmp) / 'event.json'
            ev.write_text(json.dumps({'sender': {'id': 777}}), encoding='utf-8')
            with self.assertRaisesRegex(ReleaseError, 'event sender'):
                verify_central_dispatch(**self.base_kwargs, event_path=ev)

            ev.write_text(
                json.dumps({
                    'sender': {'id': self.actor_id},
                    'inputs': {'opl_release_control_run_id': '9999'},
                }),
                encoding='utf-8',
            )
            with self.assertRaisesRegex(ReleaseError, 'opl_release_control_run_id'):
                verify_central_dispatch(**self.base_kwargs, event_path=ev)

        with patch('opl_release.verify_dispatch.gh', side_effect=[
            self.control_run,
            {**self.current_run, 'created_at': '2026-11-28T01:00:00Z'},
        ]):
            with self.assertRaisesRegex(ReleaseError, 'predates'):
                verify_central_dispatch(**self.base_kwargs)

        with patch('opl_release.verify_dispatch.gh', side_effect=[
            self.control_run,
            {**self.current_run, 'display_title': 'Spoofed Title'},
        ]):
            with self.assertRaisesRegex(ReleaseError, 'display_title'):
                verify_central_dispatch(**self.base_kwargs)

    def test_rejects_existing_target_tag_or_release_and_ignores_404_or_draft_or_prefix_ref(self):
        def ok_absent_gh(endpoint, **kwargs):
            if endpoint == 'repos/gaofeng21cn/opl-release/actions/runs/4200':
                return self.control_run
            if endpoint == 'repos/example/widget/actions/runs/9001':
                return self.current_run
            # GitHub returns prefix array if tag v1.2 is a prefix of v1.2.3
            if endpoint == 'repos/example/widget/git/ref/tags/v1.2':
                return [{'ref': 'refs/tags/v1.2.3'}]
            if endpoint == 'repos/example/widget/releases/tags/v1.2':
                return {'tag_name': 'v1.2', 'draft': True}
            if endpoint.startswith('repos/example/widget/actions/workflows/nightly.yml/runs?'):
                return {'total_count': 1, 'workflow_runs': [self.current_run]}
            raise AssertionError(endpoint)

        with patch('opl_release.verify_dispatch.gh', side_effect=ok_absent_gh):
            res = verify_central_dispatch(**self.base_kwargs, target_tag='v1.2')
        self.assertEqual(res['target_tag'], 'v1.2')

        def existing_tag_gh(endpoint, **kwargs):
            if endpoint == 'repos/gaofeng21cn/opl-release/actions/runs/4200':
                return self.control_run
            if endpoint == 'repos/example/widget/actions/runs/9001':
                return self.current_run
            if endpoint == 'repos/example/widget/git/ref/tags/v1.2.3':
                return {'ref': 'refs/tags/v1.2.3'}
            raise AssertionError(endpoint)

        with patch('opl_release.verify_dispatch.gh', side_effect=existing_tag_gh):
            with self.assertRaisesRegex(ReleaseError, 'Target tag v1.2.3 already exists'):
                verify_central_dispatch(**self.base_kwargs, target_tag='v1.2.3')

        def existing_release_gh(endpoint, **kwargs):
            if endpoint == 'repos/gaofeng21cn/opl-release/actions/runs/4200':
                return self.control_run
            if endpoint == 'repos/example/widget/actions/runs/9001':
                return self.current_run
            if endpoint == 'repos/example/widget/git/ref/tags/v1.2.3':
                raise ReleaseError('GitHub GET ...: gh: Not Found (HTTP 404)')
            if endpoint == 'repos/example/widget/releases/tags/v1.2.3':
                return {'tag_name': 'v1.2.3', 'draft': False}
            raise AssertionError(endpoint)

        with patch('opl_release.verify_dispatch.gh', side_effect=existing_release_gh):
            with self.assertRaisesRegex(ReleaseError, 'Target GitHub release v1.2.3 already exists'):
                verify_central_dispatch(**self.base_kwargs, target_tag='v1.2.3')

    def test_rejects_earlier_active_concurrency_clash_and_duplicate_dispatch(self):
        def active_clash_gh(endpoint, **kwargs):
            if endpoint.endswith('/runs/4200'):
                return self.control_run
            if endpoint.endswith('/runs/9001'):
                return self.current_run
            return {
                'total_count': 2,
                'workflow_runs': [
                    {'id': 9000, 'run_number': 14, 'status': 'in_progress', 'display_title': 'Widget Nightly [opl-release:4199]'},
                    self.current_run,
                ],
            }

        with patch('opl_release.verify_dispatch.gh', side_effect=active_clash_gh):
            with self.assertRaisesRegex(ReleaseError, 'still active'):
                verify_central_dispatch(**self.base_kwargs)

        def duplicate_gh(endpoint, **kwargs):
            if endpoint.endswith('/runs/4200'):
                return self.control_run
            if endpoint.endswith('/runs/9001'):
                return self.current_run
            return {
                'total_count': 2,
                'workflow_runs': [
                    {'id': 9000, 'run_number': 14, 'status': 'completed', 'conclusion': 'success', 'display_title': 'Custom Run Title [opl-release:4200]'},
                    self.current_run,
                ],
            }

        with patch('opl_release.verify_dispatch.gh', side_effect=duplicate_gh):
            with self.assertRaisesRegex(ReleaseError, 'already dispatched'):
                verify_central_dispatch(**self.base_kwargs)

    def test_cli_verify_dispatch_reads_github_env_and_supports_target_tag_and_actor_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = Path(tmp) / 'event.json'
            ev.write_text(
                json.dumps({
                    'sender': {'id': self.actor_id},
                    'inputs': {'opl_release_control_run_id': '4200'},
                }),
                encoding='utf-8',
            )
            env = {
                'GITHUB_REPOSITORY': 'example/widget',
                'GITHUB_EVENT_NAME': 'workflow_dispatch',
                'GITHUB_REF': 'refs/heads/main',
                'GITHUB_RUN_ATTEMPT': '1',
                'GITHUB_ACTOR_ID': str(self.actor_id),
                'GITHUB_RUN_ID': '9001',
                'GITHUB_RUN_NUMBER': '15',
                'GITHUB_EVENT_PATH': str(ev),
            }
            with patch.dict('os.environ', env, clear=False), \
                 patch('opl_release.verify_dispatch.gh', side_effect=[
                     self.control_run,
                     self.current_run,
                     ReleaseError('gh: Not Found (HTTP 404)'),
                     ReleaseError('gh: Not Found (HTTP 404)'),
                     {'total_count': 1, 'workflow_runs': [self.current_run]},
                 ]):
                code = cli.main([
                    'verify-dispatch',
                    '--control-run-id', '4200',
                    '--workflow', 'nightly.yml',
                    '--expected-title', 'Widget Nightly [opl-release:4200]',
                    '--target-tag', 'v26.12.2-nightly',
                    '--expected-actor-id', str(self.actor_id),
                ])
            self.assertEqual(code, 0)

            bad_source = {**self.control_run, 'event': 'workflow_dispatch'}
            with patch.dict('os.environ', env, clear=False), \
                 patch('opl_release.verify_dispatch.gh', return_value=bad_source):
                code = cli.main([
                    'verify-dispatch',
                    '--control-run-id', '4200',
                    '--workflow', 'nightly.yml',
                    '--expected-title', 'Widget Nightly [opl-release:4200]',
                ])
            self.assertEqual(code, 1)


if __name__ == '__main__':
    unittest.main()
