from http import HTTPStatus
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from manytask.abstract import RmsUser
from manytask.api import bp
from manytask.glab import GitLabApi
from manytask.revision_snapshot import package_revision
from manytask.submission_contract import ArchiveState, SubmissionArchive
from tests.helpers import make_flask_app
from tests.test_revision_snapshot import build_student_repo


def test_gitlab_push_rejects_bad_secret_before_provider_access(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANYTASK_GITLAB_SUBMISSION_WEBHOOK_TOKEN", "test-webhook")
    app = make_flask_app(bp)
    app.storage_api = MagicMock()
    app.rms_api = MagicMock(spec=GitLabApi)

    response = app.test_client().post("/api/example/submissions/gitlab/push", headers={"X-Gitlab-Token": "bad"})

    assert response.status_code == HTTPStatus.FORBIDDEN
    app.storage_api.get_course.assert_not_called()
    app.rms_api.resolve_submission_project.assert_not_called()


def test_gitlab_push_archives_verified_project_revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANYTASK_GITLAB_SUBMISSION_WEBHOOK_TOKEN", "test-webhook")
    monkeypatch.setenv("MANYTASK_GITLAB_SUBMISSION_READ_TOKEN", "test-read-token")
    repository, revision = build_student_repo(tmp_path)
    repository.rename(tmp_path / "student.git")
    app = make_flask_app(bp)
    app.rms_api = MagicMock(spec=GitLabApi)
    app.rms_api.base_url = tmp_path.as_uri()
    app.rms_api.resolve_submission_project.return_value = ("student", RmsUser("123", "student", "Test Student"))
    app.storage_api = MagicMock()
    app.storage_api.register_submission_push.return_value = 1
    app.submission_archive = MagicMock()
    app.submission_archive.get.side_effect = lambda *_: app.submission_archive.put.call_args.args[1]

    app.storage_api.get_submission_archive.return_value = SubmissionArchive(1, revision, ArchiveState.PENDING)
    app.storage_api.store_submission_archive.side_effect = lambda push_id, state, data=None: SubmissionArchive(
        push_id, revision, state, data
    )
    response = app.test_client().post(
        "/api/example/submissions/gitlab/push",
        json={"object_kind": "push", "project_id": 321, "before": "0" * 40, "after": revision},
        headers={
            "X-Gitlab-Token": "test-webhook",
            "X-Gitlab-Event": "Push Hook",
            "Idempotency-Key": "push-1",
        },
    )

    assert response.status_code == HTTPStatus.ACCEPTED
    assert response.json == {"push_id": 1, "archive_state": "ready"}
    push = app.storage_api.register_submission_push.call_args.args[0]
    assert (push.event_id, push.rms_user_id, push.revision_sha) == ("push-1", "123", revision)
    expected_snapshot = package_revision(tmp_path / "student.git", revision)
    assert app.submission_archive.put.call_args.args[1] == expected_snapshot.content
