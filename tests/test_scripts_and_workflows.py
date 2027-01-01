from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest

from opl_release.prepare import wait_for_source_checks

ROOT = Path(__file__).resolve().parents[1]


class ScriptsAndWorkflowsTests(unittest.TestCase):
    def test_sparkle_scripts_pass_bash_syntax_check(self):
        scripts = sorted((ROOT / 'scripts/macos-sparkle-release').glob('*.sh'))
        self.assertEqual(len(scripts), 4)
        for script in scripts:
            res = subprocess.run(['bash', '-n', str(script)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f'{script.name}: {res.stderr}')

    def test_verify_macos_release_enforces_sparkle_localization_and_zsh_syntax(self):
        script = ROOT / 'scripts/macos-sparkle-release/verify-macos-release.sh'
        text = script.read_text(encoding='utf-8')
        for required_key in (
            'CFBundleAllowMixedLocalizations',
            'CFBundleDevelopmentRegion',
            'CFBundleLocalizations',
        ):
            self.assertIn(required_key, text)
        zsh_bin = shutil.which('zsh')
        if zsh_bin:
            res = subprocess.run([zsh_bin, '-n', str(script)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f'{script.name} zsh -n: {res.stderr}')

    def test_workflows_do_not_reference_legacy_framework_pins_or_internal_src(self):
        workflows = sorted((ROOT / '.github/workflows').glob('*.yml'))
        self.assertEqual(
            [wf.name for wf in workflows],
            [
                'assemble-canary-snapshot.yml',
                'ci.yml',
                'control-daily-releases.yml',
                'reusable-cleanup-pr-caches.yml',
                'reusable-dependabot-automerge.yml',
                'reusable-emit-receipt.yml',
                'reusable-macos-sparkle-release.yml',
                'reusable-node-ci.yml',
                'reusable-prepare-release.yml',
                'reusable-python-ci.yml',
                'weekly-promote-stable.yml',
            ],
        )
        for wf in workflows:
            text = wf.read_text(encoding='utf-8')
            self.assertNotIn('e73718a2a', text, f'Legacy pre-v2 pin leaked into {wf.name}')
            self.assertNotIn('src/adapters/', text, f'Framework internal src path leaked into {wf.name}')
            self.assertNotIn('opl-flow', text, f'Circular opl-flow dependency leaked into {wf.name}')

        self.assertFalse(
            (ROOT / '.github/workflows/observe-daily-releases.yml').exists(),
            'The redundant observation wrapper must remain removed',
        )

        control_wf = (ROOT / '.github/workflows/control-daily-releases.yml').read_text(encoding='utf-8')
        self.assertIn('repositories: ${{ matrix.subject.repository_name }}', control_wf)
        self.assertNotIn('repositories: ${{ matrix.subject.repository }}', control_wf)
        for wf in workflows:
            self.assertNotIn('app-id:', wf.read_text(encoding='utf-8'), f'Deprecated app-id input found in {wf.name}')

        sparkle_wf = (ROOT / '.github/workflows/reusable-macos-sparkle-release.yml').read_text(encoding='utf-8')
        self.assertIn('emit_receipt:', sparkle_wf)
        self.assertIn('receipt_stage:', sparkle_wf)
        self.assertIn('overwrite: true', (ROOT / '.github/workflows/reusable-emit-receipt.yml').read_text(encoding='utf-8'))

        for retired in ('reusable-publish-package-v2.yml', 'reusable-publish-oci.yml'):
            self.assertFalse(
                (ROOT / '.github/workflows' / retired).exists(),
                f'Retired zero-caller workflow {retired} must remain removed',
            )

        weekly_wf = (ROOT / '.github/workflows/weekly-promote-stable.yml').read_text(encoding='utf-8')
        self.assertIn('targets=qualify-snapshot', weekly_wf)
        self.assertIn('match_carrier_qualification_attestation', weekly_wf)
        self.assertNotIn('--jq --arg', weekly_wf)
        self.assertNotIn('opl-cert-mac-tart', weekly_wf)
        assemble_wf = (ROOT / '.github/workflows/assemble-canary-snapshot.yml').read_text(encoding='utf-8')
        self.assertIn('assemble-canary-snapshot', assemble_wf)

    def test_verify_dispatch_action_loads_cli_from_receiver_checkout(self):
        action_path = ROOT / '.github/actions/verify-dispatch'
        action = (action_path / 'action.yml').read_text(encoding='utf-8')
        pythonpath = re.search(r'PYTHONPATH: \$\{\{ github\.action_path \}\}/(\S+)', action)
        self.assertIsNotNone(pythonpath)
        self.assertIn('opl_release verify-dispatch', action)

        with tempfile.TemporaryDirectory() as receiver_checkout:
            result = subprocess.run(
                [sys.executable, '-B', '-S', '-m', 'opl_release', 'verify-dispatch', '--help'],
                cwd=receiver_checkout,
                env={**os.environ, 'PYTHONPATH': str(action_path / pythonpath[1])},
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--control-run-id', result.stdout)

    def test_composite_actions_do_not_use_vars_context(self):
        actions = sorted((ROOT / '.github/actions').rglob('action.yml'))
        self.assertGreaterEqual(len(actions), 1)
        for action in actions:
            self.assertNotRegex(
                action.read_text(encoding='utf-8'),
                r'\$\{\{\s*vars(?:\.|\s)',
                f'Composite action must not use vars context: {action.relative_to(ROOT)}',
            )

    def test_wait_for_source_checks_default_timeout_covers_source_workflow(self):
        timeout = wait_for_source_checks.__kwdefaults__['timeout']
        self.assertGreaterEqual(timeout, 1800)

    def test_owner_dispatch_inventory_requires_opt_in_without_changing_prepare_inventory(self):
        control_wf = (ROOT / '.github/workflows/control-daily-releases.yml').read_text(encoding='utf-8')
        inventory = re.search(r"python3 -B - <<'PY'\n(.*?)\n +PY", control_wf, re.DOTALL)
        self.assertIsNotNone(inventory)
        products = [
            {'subject_id': 'absent', 'repository': 'example/absent'},
            {'subject_id': 'disabled', 'repository': 'example/disabled', 'enable_owner_dispatch': False},
            {'subject_id': 'enabled', 'repository': 'example/enabled', 'enable_owner_dispatch': True},
            {
                'subject_id': 'observed', 'repository': 'example/observed',
                'enable_owner_dispatch': True, 'observe_only': True,
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'fleet.json').write_text(json.dumps({
                'schema_version': 'opl.release-fleet.v1', 'owner': 'example', 'products': products,
            }), encoding='utf-8')
            output = root / 'output'
            result = subprocess.run(
                ['python3', '-B', '-c', dedent(inventory[1])],
                cwd=root, env={**os.environ, 'PYTHONPATH': str(ROOT / 'src'), 'GITHUB_OUTPUT': str(output), 'SUBJECT_ID': ''},
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            matrix = dict(line.split('=', 1) for line in output.read_text(encoding='utf-8').splitlines())
        self.assertEqual([row['subject_id'] for row in json.loads(matrix['subjects'])], [
            'absent', 'disabled', 'enabled', 'observed',
        ])
        self.assertEqual([row['subject_id'] for row in json.loads(matrix['dispatch_subjects'])], ['enabled'])

    def test_node_helper_scripts_and_release_note_writer_interfaces(self):
        for retired in (
            'scripts/oci-publication-preflight.mjs',
            'scripts/oci-publication-receipt-readback.mjs',
        ):
            self.assertFalse(
                (ROOT / retired).exists(),
                f'Unreferenced duplicate script {retired} must remain removed',
            )

        rel = 'scripts/release-note-writer/writer.mjs'
        check = subprocess.run(['node', '--check', str(ROOT / rel)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, f'{rel}: {check.stderr}')

        writer_help = subprocess.run(
            ['node', str(ROOT / rel), '--help'],
            capture_output=True,
            text=True,
        )
        self.assertEqual(writer_help.returncode, 0, writer_help.stderr)
        self.assertIn('writeWithReleaseNoteFallback', writer_help.stdout)

        writer_tests = subprocess.run(
            ['node', '--test', str(ROOT / 'tests/release_note_writer.test.mjs')],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(writer_tests.returncode, 0, writer_tests.stdout + writer_tests.stderr)


if __name__ == '__main__':
    unittest.main()
