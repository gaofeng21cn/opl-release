"""Authenticated verification helper for centrally dispatched owner workflows."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import re
from urllib.parse import quote, urlencode

from .common import ReleaseError, family_owner, gh, read_json

CONTROLLER_WORKFLOW = '.github/workflows/control-daily-releases.yml'
ACTIVE_RUN_STATUSES = {'queued', 'in_progress', 'waiting', 'pending', 'requested'}
_POSITIVE_INT_RE = re.compile(r'[1-9][0-9]*')


def _parse_iso_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _gh_optional(endpoint: str):
    try:
        return gh(endpoint)
    except ReleaseError as exc:
        if 'HTTP 404' in str(exc):
            return None
        raise


def _validate_target_tag(target_tag: str) -> None:
    if (
        not target_tag
        or any(ch.isspace() for ch in target_tag)
        or '..' in target_tag
        or target_tag.startswith(('-', '/'))
        or target_tag.endswith('/')
    ):
        raise ReleaseError(f'Invalid target_tag for dispatch verification: {target_tag!r}')


def _ensure_target_absent(repository: str, target_tag: str) -> None:
    _validate_target_tag(target_tag)
    encoded = quote(target_tag, safe='')
    tag_ref = _gh_optional(f'repos/{repository}/git/ref/tags/{encoded}')
    expected_ref = f'refs/tags/{target_tag}'
    if isinstance(tag_ref, dict) and tag_ref.get('ref') == expected_ref:
        raise ReleaseError(f'Target tag {target_tag} already exists in {repository}')
    if isinstance(tag_ref, list) and any(
        isinstance(item, dict) and item.get('ref') == expected_ref for item in tag_ref
    ):
        raise ReleaseError(f'Target tag {target_tag} already exists in {repository}')

    release = _gh_optional(f'repos/{repository}/releases/tags/{encoded}')
    if isinstance(release, dict) and not release.get('draft'):
        raise ReleaseError(f'Target GitHub release {target_tag} already exists in {repository}')


def _is_earlier(candidate: dict, *, current_num: int | None, current_id: int | None) -> bool:
    if current_num is not None and isinstance(candidate.get('run_number'), int):
        return candidate['run_number'] < current_num
    if current_id is not None and isinstance(candidate.get('id'), int):
        return candidate['id'] < current_id
    return False


def verify_central_dispatch(
    *,
    control_run_id: str,
    repository: str,
    workflow: str,
    expected_title: str,
    event_name: str,
    ref: str,
    run_attempt: str | int,
    actor_id: str | int,
    run_id: str | int | None = None,
    run_number: str | int | None = None,
    event_path: Path | None = None,
    controller_repository: str | None = None,
    target_tag: str | None = None,
    expected_actor_id: str | int | None = None,
) -> dict:
    """Verify via authenticated GitHub API that this workflow was cleanly dispatched by the central schedule."""
    if not _POSITIVE_INT_RE.fullmatch(str(control_run_id or '')):
        raise ReleaseError('control_run_id must be a positive decimal Actions run ID')
    if event_name != 'workflow_dispatch':
        raise ReleaseError('Central dispatch requires workflow_dispatch event')
    if ref != 'refs/heads/main':
        raise ReleaseError('Central dispatch requires refs/heads/main')
    if str(run_attempt) != '1':
        raise ReleaseError('Central dispatch requires the first workflow run attempt')
    if not _POSITIVE_INT_RE.fullmatch(str(actor_id or '')):
        raise ReleaseError('Central dispatch requires a valid triggering actor ID')
    if expected_actor_id is not None and str(expected_actor_id) != '':
        if not _POSITIVE_INT_RE.fullmatch(str(expected_actor_id)):
            raise ReleaseError('expected_actor_id must be a positive decimal actor ID')
        if str(actor_id) != str(expected_actor_id):
            raise ReleaseError('Central dispatch actor does not match the configured dispatch actor')
    if not repository or repository.count('/') != 1 or any(not part for part in repository.split('/')):
        raise ReleaseError('Expected owner/repo repository identity for dispatch verification')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+\.ya?ml', workflow or ''):
        raise ReleaseError('Invalid workflow filename for dispatch verification')
    marker = f'[opl-release:{control_run_id}]'
    if not expected_title or marker not in expected_title:
        raise ReleaseError(f'expected_title must include {marker} for dispatch identity verification')

    if event_path and event_path.is_file():
        event_payload = read_json(event_path)
        sender_id = (event_payload.get('sender') or {}).get('id')
        if sender_id is not None and str(sender_id) != str(actor_id):
            raise ReleaseError('Central dispatch event sender must match the triggering workflow actor')
        inputs = event_payload.get('inputs')
        if isinstance(inputs, dict) and 'opl_release_control_run_id' in inputs:
            if str(inputs.get('opl_release_control_run_id') or '') != str(control_run_id):
                raise ReleaseError('Central dispatch input opl_release_control_run_id does not match control_run_id')

    if controller_repository is None:
        controller_repository = f'{family_owner(os.environ)}/opl-release'
    source = gh(f'repos/{controller_repository}/actions/runs/{control_run_id}')
    if (
        not isinstance(source, dict)
        or str(source.get('id')) != str(control_run_id)
        or (source.get('repository') or {}).get('full_name') != controller_repository
        or (source.get('head_repository') or {}).get('full_name') != controller_repository
        or source.get('path') != CONTROLLER_WORKFLOW
        or source.get('event') != 'schedule'
        or source.get('head_branch') != 'main'
        or source.get('run_attempt') != 1
        or not source.get('created_at')
    ):
        raise ReleaseError('Central dispatch source must be the first attempt of the central main schedule')

    created_at = source['created_at']
    current_num = int(run_number) if run_number is not None and str(run_number).isdecimal() else None
    current_id = int(run_id) if run_id is not None and str(run_id).isdecimal() else None

    if current_id is not None:
        current_run = gh(f'repos/{repository}/actions/runs/{current_id}')
        if not isinstance(current_run, dict):
            raise ReleaseError('Current workflow run payload must be a JSON object')
        if 'id' in current_run and str(current_run.get('id')) != str(current_id):
            raise ReleaseError('Current workflow run ID mismatch')
        if 'path' in current_run and current_run.get('path') != f'.github/workflows/{workflow}':
            raise ReleaseError('Current workflow run path does not match expected workflow')
        if 'event' in current_run and current_run.get('event') != 'workflow_dispatch':
            raise ReleaseError('Current workflow run event must be workflow_dispatch')
        if 'head_branch' in current_run and current_run.get('head_branch') != 'main':
            raise ReleaseError('Current workflow run head_branch must be main')
        if 'run_attempt' in current_run and current_run.get('run_attempt') != 1:
            raise ReleaseError('Current workflow run attempt must be 1')
        run_actor_id = (current_run.get('actor') or {}).get('id')
        if run_actor_id is not None and str(run_actor_id) != str(actor_id):
            raise ReleaseError('Current workflow run actor must match triggering actor')
        run_title = current_run.get('display_title')
        if run_title is not None and (run_title != expected_title or marker not in run_title):
            raise ReleaseError('Current workflow run display_title does not match expected dispatch marker')
        run_created_at = current_run.get('created_at')
        if run_created_at and _parse_iso_utc(run_created_at) < _parse_iso_utc(created_at):
            raise ReleaseError('Current workflow run predates the central schedule controller run')

    if target_tag:
        _ensure_target_absent(repository, target_tag)

    query = urlencode({
        'branch': 'main',
        'event': 'workflow_dispatch',
        'created': f'>={created_at}',
        'per_page': 20,
    })
    resp = gh(f'repos/{repository}/actions/workflows/{workflow}/runs?{query}')
    runs = resp.get('workflow_runs') if isinstance(resp, dict) else None
    if not isinstance(runs, list):
        raise ReleaseError('GitHub workflow runs response has no workflow_runs array')

    for candidate in runs:
        if not isinstance(candidate, dict):
            continue
        if current_id is not None and candidate.get('id') == current_id:
            continue
        if not _is_earlier(candidate, current_num=current_num, current_id=current_id):
            continue
        if candidate.get('status') in ACTIVE_RUN_STATUSES:
            raise ReleaseError('An earlier workflow_dispatch run is still active for this workflow')
        if marker in (candidate.get('display_title') or '') and candidate.get('conclusion') not in {'cancelled', 'skipped'}:
            raise ReleaseError('This central schedule run ID has already dispatched this workflow')

    return {
        'status': 'verified',
        'control_run_id': str(control_run_id),
        'control_created_at': created_at,
        'repository': repository,
        'workflow': workflow,
        'actor_id': str(actor_id),
        **({'run_id': str(current_id)} if current_id is not None else {}),
        **({'target_tag': target_tag} if target_tag else {}),
    }


def verify_dispatch_from_env(
    environ: dict[str, str] | None = None,
    *,
    control_run_id: str,
    workflow: str,
    expected_title: str,
    repository: str | None = None,
    event_name: str | None = None,
    ref: str | None = None,
    run_attempt: str | None = None,
    actor_id: str | None = None,
    run_id: str | None = None,
    run_number: str | None = None,
    event_path: Path | None = None,
    target_tag: str | None = None,
    expected_actor_id: str | None = None,
) -> dict:
    env = os.environ if environ is None else environ
    raw_event_path = event_path or (Path(env['GITHUB_EVENT_PATH']) if env.get('GITHUB_EVENT_PATH') else None)
    return verify_central_dispatch(
        control_run_id=control_run_id,
        repository=repository or env.get('GITHUB_REPOSITORY', ''),
        workflow=workflow,
        expected_title=expected_title,
        event_name=event_name or env.get('GITHUB_EVENT_NAME', ''),
        ref=ref or env.get('GITHUB_REF', ''),
        run_attempt=run_attempt or env.get('GITHUB_RUN_ATTEMPT', ''),
        actor_id=actor_id or env.get('GITHUB_ACTOR_ID', ''),
        run_id=run_id if run_id is not None else env.get('GITHUB_RUN_ID'),
        run_number=run_number if run_number is not None else env.get('GITHUB_RUN_NUMBER'),
        event_path=raw_event_path,
        controller_repository=f'{family_owner(env)}/opl-release',
        target_tag=target_tag if target_tag is not None else (env.get('OPL_DISPATCH_TARGET_TAG') or None),
        expected_actor_id=expected_actor_id if expected_actor_id is not None else (env.get('OPL_DISPATCH_ACTOR_ID') or None),
    )
