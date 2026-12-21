"""Course-creation form conflicts must not modify existing RMS resources."""

from http import HTTPStatus
from typing import Any

import pytest
from bs4 import BeautifulSoup
from flask.testing import FlaskClient
from flask_wtf import CSRFProtect
from pytest_mock import MockerFixture

from manytask.abstract import RmsApi
from tests import test_web
from tests.constants import TEST_COURSE_NAME, TEST_SECRET, TEST_TOKEN
from tests.helpers import build_test_session, set_session

app = test_web.app
mock_course = test_web.mock_course
mock_storage_api = test_web.mock_storage_api


@pytest.fixture
def course_client(app: Any, mock_gitlab_oauth: Any, mocker: MockerFixture) -> FlaskClient:
    app.oauth = mock_gitlab_oauth
    CSRFProtect(app)
    app.config["WTF_CSRF_ENABLED"] = False
    app.create_course_labels = {}
    app.storage_api.stored_user.instance_admin = True
    app.rms_api = mocker.create_autospec(RmsApi, instance=True)
    mocker.patch("manytask.web.validate_csrf")
    mocker.patch.object(app.storage_api, "get_course_id_by_name", create=True, return_value=None)
    mocker.patch.object(app.storage_api, "create_course", create=True, return_value=True)
    client = app.test_client()
    set_session(client, build_test_session(include_manytask=True))
    return client


@pytest.mark.parametrize("duplicate_name", [True, False])
def test_course_creation_form_rejects_registered_resources_before_rms_setup(
    app: Any, mock_course: Any, course_client: FlaskClient, duplicate_name: bool
) -> None:
    app.app_config.rms = "gitlab"
    app.storage_api.get_course_id_by_name.return_value = 1 if duplicate_name else None
    response = course_client.post(
        "/instance_admin/courses/new",
        data={
            "namespace_id": "0",
            "unique_course_name": TEST_COURSE_NAME,
            "course_group": mock_course.gitlab_course_group.rsplit("/", 1)[-1],
            "course_public_repo": f"{mock_course.gitlab_course_group}/public",
            "course_students_group": f"{mock_course.gitlab_course_group}/students",
        },
    )
    assert response.status_code == HTTPStatus.OK
    assert b"already exists" in response.data if duplicate_name else b"already used" in response.data
    app.rms_api.create_course_group.assert_not_called()


@pytest.fixture
def sourcecraft_form(app: Any, mock_course: Any) -> dict[str, str]:
    app.app_config.rms = "sourcecraft"
    mock_course.gitlab_course_group = ""
    return {
        "namespace_id": "0",
        "unique_course_name": "os-fall",
        "course_group": "os",
        "course_public_repo": "os-public-26f",
        "course_students_group": "os-st-26f",
        "default_branch": "main",
        "registration_secret": TEST_SECRET,
        "token": TEST_TOKEN,
    }


def test_sourcecraft_course_uses_prefix_alongside_legacy_empty_group(
    app: Any, course_client: FlaskClient, sourcecraft_form: dict[str, str]
) -> None:
    response = course_client.post("/instance_admin/courses/new", data=sourcecraft_form)

    assert response.status_code == HTTPStatus.FOUND
    app.rms_api.create_public_repo.assert_called_once_with("os", "os-public-26f")
    settings = app.storage_api.create_course.call_args.args[0]
    assert settings.gitlab_course_group == "os"
    assert settings.gitlab_course_public_repo == "os-public-26f"
    assert settings.gitlab_course_students_group == "os-st-26f"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("gitlab_course_group", "os"),
        ("gitlab_course_public_repo", "os-public-26f"),
        ("gitlab_course_students_group", "os-st-26f"),
    ],
)
def test_sourcecraft_course_rejects_registered_resources_before_setup(
    app: Any, mock_course: Any, course_client: FlaskClient, sourcecraft_form: dict[str, str], field: str, value: str
) -> None:
    setattr(mock_course, field, value)
    response = course_client.post("/instance_admin/courses/new", data=sourcecraft_form)

    assert response.status_code == HTTPStatus.OK
    alert = BeautifulSoup(response.data, "html.parser").select_one('[role="alert"]')
    assert alert is not None
    assert f"'{value}' is already used by another course" in alert.get_text()
    app.rms_api.create_course_group.assert_not_called()
    app.storage_api.create_course.assert_not_called()


def test_sourcecraft_course_rejects_blank_prefix_before_setup(
    app: Any, course_client: FlaskClient, sourcecraft_form: dict[str, str]
) -> None:
    sourcecraft_form["course_group"] = "   "
    response = course_client.post("/instance_admin/courses/new", data=sourcecraft_form)

    assert response.status_code == HTTPStatus.OK
    assert b"SourceCraft course prefix is required" in response.data
    app.rms_api.create_course_group.assert_not_called()
    app.storage_api.create_course.assert_not_called()
