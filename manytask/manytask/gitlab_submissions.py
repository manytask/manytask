"""Receive a trusted GitLab push and archive its exact student revision."""

import base64
import os
import re
import secrets
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from flask import abort, request
from sqlalchemy.exc import NoResultFound

from .abstract import RmsApiException
from .glab import GitLabApi
from .main import CustomFlask
from .revision_snapshot import RevisionUnavailable
from .submission_archive import archive_submission
from .submission_contract import ArchiveState, ProviderPush, SubmissionConflict, SubmissionScopeError

_FETCH_TIMEOUT = 30
_PROJECT_ID = re.compile(r"[1-9][0-9]{0,18}")
_SHA = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")


@contextmanager
def gitlab_snapshot_repository(
    base_url: str,
    project_path: str,
    revision: str,
    read_token: str,
    *,
    verify_ssl: bool = True,
) -> Iterator[Path]:
    """Fetch one verified revision into a temporary bare repository."""
    credential = base64.b64encode(f"oauth2:{read_token}".encode()).decode()
    url = f"{base_url.rstrip('/')}/{quote(project_path, safe='/')}.git"
    config = {
        "http.extraHeader": f"Authorization: Basic {credential}",
        "http.followRedirects": "false",
        "http.sslVerify": str(verify_ssl).lower(),
        "credential.helper": "",
    }
    git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    git_env.update(GIT_CONFIG_COUNT=str(len(config)), GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1")
    for index, (key, value) in enumerate(config.items()):
        git_env[f"GIT_CONFIG_KEY_{index}"] = key
        git_env[f"GIT_CONFIG_VALUE_{index}"] = value

    with TemporaryDirectory(prefix="manytask-revision-") as directory:
        repository = Path(directory)
        try:
            subprocess.run(
                ["git", "-C", directory, "init", "--bare"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=_FETCH_TIMEOUT,
                env=git_env,
            )
            subprocess.run(
                ["git", "-C", directory, "fetch", "--depth=1", "--no-tags", "--", url, revision],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=_FETCH_TIMEOUT,
                env=git_env,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise RevisionUnavailable("GitLab could not supply the requested revision") from error
        yield repository


def _webhook_token(app: CustomFlask) -> str:
    token = os.environ.get("MANYTASK_GITLAB_SUBMISSION_WEBHOOK_TOKEN", "")
    supplied_token = request.headers.get("X-Gitlab-Token", "")
    if not token or not supplied_token or not secrets.compare_digest(token.encode(), supplied_token.encode()):
        abort(HTTPStatus.FORBIDDEN, "Invalid GitLab webhook secret")
    read_token = os.environ.get("MANYTASK_GITLAB_SUBMISSION_READ_TOKEN", "")
    if app.submission_archive is None or not read_token or not isinstance(app.rms_api, GitLabApi):
        abort(HTTPStatus.SERVICE_UNAVAILABLE, "GitLab submission archiving is disabled")
    return read_token


def receive_gitlab_push(app: CustomFlask, course_name: str) -> tuple[dict[str, str | int], HTTPStatus]:
    read_token = _webhook_token(app)
    if request.headers.get("X-Gitlab-Event") != "Push Hook":
        abort(HTTPStatus.BAD_REQUEST, "Expected a GitLab Push Hook")
    payload = request.get_json()
    if not isinstance(payload, dict) or payload.get("object_kind") != "push":
        abort(HTTPStatus.BAD_REQUEST, "Malformed GitLab push")
    revision = payload.get("after")
    if isinstance(revision, str) and _SHA.fullmatch(revision) and not revision.strip("0"):
        return {}, HTTPStatus.NO_CONTENT

    project_id = str(payload.get("project_id", ""))
    event_id = request.headers.get("Idempotency-Key") or request.headers.get("X-Gitlab-Event-UUID")
    if (
        not _PROJECT_ID.fullmatch(project_id)
        or not event_id
        or not isinstance(revision, str)
        or not _SHA.fullmatch(revision)
    ):
        abort(HTTPStatus.BAD_REQUEST, "A push needs a project ID, an event ID and a full revision SHA")

    course = app.storage_api.get_course(course_name)
    if course is None:
        abort(HTTPStatus.NOT_FOUND, "Course not found")
    assert isinstance(app.rms_api, GitLabApi)
    try:
        project_path, rms_user = app.rms_api.resolve_submission_project(course, project_id)
        push = ProviderPush("gitlab", event_id, project_id, revision, payload.get("before"), course_name, rms_user.id)
        push_id = app.storage_api.register_submission_push(push)
    except SubmissionConflict:
        abort(HTTPStatus.CONFLICT, "The GitLab event ID is already in use for another push")
    except (NoResultFound, RmsApiException, SubmissionScopeError):
        abort(HTTPStatus.FORBIDDEN, "The project is outside the course's enrolled student repositories")
    except (TypeError, ValueError):
        abort(HTTPStatus.BAD_REQUEST, "Invalid GitLab push metadata")

    assert app.submission_archive is not None
    archived = app.storage_api.get_submission_archive(push_id)
    if archived.state is not ArchiveState.READY:
        try:
            with gitlab_snapshot_repository(
                app.rms_api.base_url, project_path, revision, read_token, verify_ssl=app.rms_api.verify_ssl
            ) as repository:
                archived = archive_submission(app.storage_api, app.submission_archive, push_id, repository)
        except RevisionUnavailable:
            archived = app.storage_api.store_submission_archive(push_id, ArchiveState.UNAVAILABLE)

    return {"push_id": push_id, "archive_state": archived.state.value}, HTTPStatus.ACCEPTED
