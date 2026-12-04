"""Course-creation form conflicts must not modify existing RMS resources."""

from http import HTTPStatus
from unittest.mock import patch

import pytest
from flask_wtf import CSRFProtect

from tests import test_web
from tests.constants import TEST_COURSE_NAME
from tests.helpers import build_test_session, set_session

app = test_web.app
mock_course = test_web.mock_course
mock_storage_api = test_web.mock_storage_api


@pytest.mark.parametrize("duplicate_name", [True, False])
def test_course_creation_form_rejects_registered_resources_before_rms_setup(
    app, mock_course, mock_gitlab_oauth, duplicate_name: bool
) -> None:
    app.oauth = mock_gitlab_oauth
    CSRFProtect(app)
    app.config["WTF_CSRF_ENABLED"] = False
    app.create_course_labels = {}
    app.storage_api.stored_user.instance_admin = True
    with (
        app.test_client() as client,
        patch("manytask.web.validate_csrf"),
        patch("manytask.web.check_course_creation_namespace_permission", return_value=(None, None, None, None)),
        patch.object(app.storage_api, "get_course_id_by_name", create=True, return_value=1 if duplicate_name else None),
        patch.object(app.rms_api, "create_course_group") as create_group,
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.post(
            "/instance_admin/courses/new",
            data={
                "namespace_id": "0",
                "unique_course_name": TEST_COURSE_NAME,
                "course_group": mock_course.gitlab_course_group,
                "course_public_repo": f"{mock_course.gitlab_course_group}/public",
                "course_students_group": f"{mock_course.gitlab_course_group}/students",
            },
        )
    assert response.status_code == HTTPStatus.OK
    assert b"already exists" in response.data if duplicate_name else b"already used" in response.data
    create_group.assert_not_called()


@pytest.mark.parametrize("authorized", [True, False])
def test_course_creation_binds_only_an_authorized_existing_private_repository(
    app, mock_gitlab_oauth, authorized
) -> None:
    app.storage_api.stored_user.instance_admin = True
    app.oauth = mock_gitlab_oauth
    CSRFProtect(app)
    app.config["WTF_CSRF_ENABLED"] = False
    app.create_course_labels = {}
    rms = app.rms_api
    rms.create_private_repo("new-course", "existing-private", "new-course/public", "new-course/students", "new-course")
    existing = rms.projects["new-course/existing-private"]
    if authorized:
        existing.members.append("1")
    with (
        app.test_client() as client,
        patch("manytask.web.validate_csrf"),
        patch.object(app.storage_api, "get_course_id_by_name", create=True, return_value=None),
        patch.object(app.storage_api, "create_course", wraps=app.storage_api.create_course) as create_course,
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.post(
            "/instance_admin/courses/new",
            data={
                "namespace_id": "0",
                "unique_course_name": "new-course",
                "course_group": "new-course",
                "course_public_repo": "new-course/public",
                "course_students_group": "new-course/students",
                "default_branch": "main",
                "registration_secret": "secret",
                "token": "token",
                "existing_private_repo": "new-course/existing-private",
            },
        )

    assert existing.ci_variables == {}
    if authorized:
        assert response.status_code == HTTPStatus.FOUND
        assert create_course.call_args.args[0].private_repo.path == "new-course/existing-private"
    else:
        assert response.status_code == HTTPStatus.OK
        assert b"membership could not be verified" in response.data
        assert "new-course/public" not in rms.projects
        create_course.assert_not_called()


def test_course_creation_resumes_from_last_verified_resource(app, mock_gitlab_oauth) -> None:
    app.storage_api.stored_user.instance_admin = True
    app.oauth = mock_gitlab_oauth
    app.create_course_labels = {}
    CSRFProtect(app)
    app.config["WTF_CSRF_ENABLED"] = False
    rms = app.rms_api
    create_students = rms.create_students_group

    with (
        app.test_client() as client,
        patch("manytask.web.validate_csrf"),
        patch.object(app.storage_api, "get_course_id_by_name", create=True, return_value=None),
        patch.object(rms, "create_public_repo", wraps=rms.create_public_repo) as create_public,
        patch.object(
            rms, "create_students_group", side_effect=[RuntimeError("temporary RMS failure"), None]
        ) as students,
    ):
        set_session(client, build_test_session(include_manytask=True))
        form = {
            "namespace_id": "0",
            "unique_course_name": "new-course",
            "course_group": "new-course",
            "course_public_repo": "new-course/public",
            "course_students_group": "new-course/students",
            "default_branch": "main",
            "registration_secret": "secret",
            "token": "token",
            "create_private_repo": "on",
            "private_repo_path": "new-course/private",
        }
        response = client.post("/instance_admin/courses/new", data=form)
        assert response.status_code == HTTPStatus.FOUND
        assert response.location == "/instance_admin/courses/new-course/resume?paused=1"
        assert b"Remaining operation: students group" in client.get(response.location).data
        assert "new-course/private" not in rms.projects

        students.side_effect = create_students
        response = client.post("/instance_admin/courses/new-course/resume")

    assert response.status_code == HTTPStatus.FOUND
    assert response.location == "/new-course/"
    create_public.assert_called_once()
    assert rms.projects["new-course/private"].visibility == "private"
    assert rms.projects["new-course/private"].ci_variables["MANYTASK_TOKEN"] == "token"
    assert app.storage_api.get_course("new-course").provisioning is None
