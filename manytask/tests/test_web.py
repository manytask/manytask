import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from typing import Any
from unittest.mock import patch

import gitlab
import pytest
from authlib.integrations.base_client import OAuthError
from bs4 import BeautifulSoup
from flask import Flask, render_template, url_for
from flask.testing import FlaskClient
from flask_wtf import CSRFProtect
from sqlalchemy.exc import NoResultFound
from werkzeug.test import TestResponse

from manytask.abstract import (
    AuthenticatedUser,
    CourseAccessUser,
    CourseListEntry,
    RmsApiException,
    StoredUser,
    StudentCourseScores,
    TaskScore,
)
from manytask.api import bp as api_bp
from manytask.api import namespace_bp
from manytask.config import ManytaskGroupConfig, ManytaskTaskConfig
from manytask.course import CourseStatus, ProtectedBranchSettings
from manytask.database import CourseNotEmptyError, UserIdentityConflictError
from manytask.local_config import LocalConfig
from manytask.mock_auth import MockAuthApi
from manytask.mock_rms import MockRmsApi
from manytask.web import _private_repo_form_error, course_bp, instance_admin_bp, root_bp
from tests.constants import (
    GITLAB_BASE_URL,
    TEST_CLIENT_PROFILE_SESSION_VERSION,
    TEST_COURSE_NAME,
    TEST_EMAIL,
    TEST_FIRST_NAME,
    TEST_FIRST_NAME_1,
    TEST_GITLAB_SESSION_VERSION,
    TEST_GROUP_NAME,
    TEST_LAST_NAME,
    TEST_LAST_NAME_1,
    TEST_PASSWORD,
    TEST_PUBLIC_REPO,
    TEST_RMS_ID,
    TEST_SECRET,
    TEST_SECRET_KEY,
    TEST_STUDENTS_GROUP,
    TEST_TOKEN,
    TEST_USER_ID,
    TEST_USERNAME,
    TEST_USERNAME_1,
)
from tests.helpers import (
    MockCourseBase,
    MockStorageApiBase,
    build_test_session,
    make_created_course_mock,
    raise_for_invalid_task,
    set_session,
)


@pytest.mark.parametrize(
    ("path", "use_template", "language", "expected"),
    [
        ("new-course/private", False, "", None),
        ("new-course/nested/private", False, "", None),
        ("other-course/private", False, "", "inside the course group"),
        ("new-course/..", False, "", "Private repository path"),
        ("new-course/public", False, "", "different paths"),
        ("new-course/private", True, "", "Select a supported"),
        ("new-course/private", True, "python", None),
    ],
)
def test_private_repo_form_validation(path, use_template, language, expected):
    error = _private_repo_form_error("gitlab", path, "new-course", "new-course/public", use_template, language)
    assert (error is None) if expected is None else expected in error


def test_create_course_provisions_selected_private_template(app, mock_gitlab_oauth):
    app.storage_api.stored_user.instance_admin = True
    app.oauth = mock_gitlab_oauth
    app.app_config.gitlab_oauth_url = GITLAB_BASE_URL
    with (
        app.test_client() as client,
        patch("manytask.web.validate_csrf"),
        patch("manytask.web.check_course_creation_namespace_permission", return_value=(None, None, None, None)),
        patch.object(app.storage_api, "get_course_id_by_name", return_value=None, create=True),
        patch.object(app.storage_api, "create_course", return_value=True, create=True) as create_course,
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.post(
            "/instance_admin/courses/new",
            data={
                "csrf_token": "test",
                "namespace_id": "0",
                "unique_course_name": "new-course",
                "course_group": "new-course",
                "course_public_repo": "new-course/public",
                "course_students_group": "new-course/students",
                "default_branch": "main",
                "registration_secret": "secret",
                "token": "token",
                "create_private_repo": "on",
                "private_repo_path": "new-course/materials/private",
                "use_course_template": "on",
                "template_language": "python",
            },
        )

    assert response.status_code == HTTPStatus.FOUND
    assert app.rms_api.projects["new-course/materials/private"].visibility == "private"
    assert app.rms_api.projects["new-course/materials/private"].ci_variables["MANYTASK_TOKEN"] == "token"
    assert app.rms_api.projects["new-course/public"].ci_variables["MANYTASK_TOKEN"] == "token"
    assert app.rms_api.groups["new-course/students"].ci_variables["MANYTASK_TOKEN"] == "token"
    settings = create_course.call_args.args[0]
    assert settings.links["Private repository"] == f"{GITLAB_BASE_URL}/new-course/materials/private"


def test_create_course_configures_manytask_token(app: Any, mock_gitlab_oauth: Any) -> None:
    app.storage_api.stored_user.instance_admin = True
    app.oauth = mock_gitlab_oauth
    with (
        app.test_client() as client,
        patch("manytask.web.validate_csrf"),
        patch("manytask.web.check_course_creation_namespace_permission", return_value=(None, None, None, None)),
        patch.object(app.storage_api, "get_course_id_by_name", return_value=None, create=True),
        patch.object(app.storage_api, "create_course", return_value=True, create=True) as create_course,
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.post(
            "/instance_admin/courses/new",
            data={
                "csrf_token": "test",
                "namespace_id": "0",
                "unique_course_name": "new-course",
                "course_group": "new-course",
                "course_public_repo": "new-course/public",
                "course_students_group": "new-course/students",
                "default_branch": "main",
                "registration_secret": "secret",
                "token": "token",
            },
        )

    assert response.status_code == HTTPStatus.FOUND
    assert app.rms_api.projects["new-course/public"].ci_variables["MANYTASK_TOKEN"] == "token"
    assert app.rms_api.groups["new-course/students"].ci_variables["MANYTASK_TOKEN"] == "token"
    settings = create_course.call_args.args[0]
    assert settings.token == "token"


@pytest.fixture
def app(mock_storage_api):
    app = Flask(
        __name__, template_folder=os.path.join(os.path.dirname(os.path.dirname(__file__)), "manytask/templates")
    )
    app.config["DEBUG"] = False
    app.config["TESTING"] = True
    app.secret_key = "test_key"
    app.register_blueprint(root_bp)
    app.register_blueprint(course_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(namespace_bp)
    app.register_blueprint(instance_admin_bp)
    app.rms_api = MockRmsApi(GITLAB_BASE_URL)
    rms_user = app.rms_api.register_new_user(TEST_USERNAME, TEST_FIRST_NAME, TEST_LAST_NAME, TEST_EMAIL, TEST_PASSWORD)
    app.rms_api.create_project(
        rms_user,
        TEST_STUDENTS_GROUP,
        TEST_PUBLIC_REPO,
        f".gitlab-ci.yml@{TEST_PUBLIC_REPO}",
        [
            ProtectedBranchSettings(
                name="main", push_access_level="developer", merge_access_level="developer", allow_force_push=True
            )
        ],
    )
    app.auth_api = MockAuthApi()
    app.auth_api.user = AuthenticatedUser(id=TEST_USER_ID, username=TEST_USERNAME)
    app.storage_api = mock_storage_api
    app.manytask_version = "1.0.0"
    app.favicon = "test_favicon"
    app.signup_template = "signup.html"
    app.signup_finish_template = "signup_finish.html"
    app.create_course_template = "create_course.html"
    app.app_config = LocalConfig.from_env()  # TODO: init with test data instead of env
    return app


@pytest.fixture
def mock_storage_api(mock_course):  # noqa: C901
    class MockStorageApi(MockStorageApiBase):
        @staticmethod
        def get_all_courses_names_with_statuses():
            return [(mock_course.course_name, mock_course.status)]

        def get_visible_courses(self, username: str, *, is_instance_admin: bool) -> list[CourseListEntry]:
            return [CourseListEntry(mock_course.course_name, mock_course.status, None, None, self.course_admin)]

        @staticmethod
        def get_admin_namespaces_with_user_counts(username: str, *, is_instance_admin: bool) -> list[tuple[Any, int]]:
            return []

        @staticmethod
        def get_scores(_course_name, _username):
            return {"task1": 100, "task2": 90}

        @staticmethod
        def get_all_scores_with_names(_course_name):
            return {
                TEST_USERNAME: StudentCourseScores(
                    username=TEST_USERNAME,
                    first_name=TEST_FIRST_NAME,
                    last_name=TEST_LAST_NAME,
                    task_scores={
                        "task1": TaskScore(100, False),
                        "task2": TaskScore(90, False),
                    },
                )
            }

        @staticmethod
        def get_stats(_course_name):
            return {"task1": {"mean": 95}, "task2": {"mean": 85}}

        @staticmethod
        def get_bonus_score(_course_name, _username):
            return 10

        def sync_user_on_course(
            self,
            course_name: str,
            username: str,
            course_admin: bool,
        ) -> None:
            self.stored_user.username = username
            self.course_admin = self.course_admin or course_admin

        @staticmethod
        def get_groups(*_args, **_kwargs):
            return []

        @staticmethod
        def get_course(_name):
            return mock_course

        @staticmethod
        def find_task(_course_name, task_name):
            raise_for_invalid_task(task_name)
            return None, None, None

        def check_if_instance_admin(self, _username):
            return self.stored_user.instance_admin

        def check_if_course_admin(self, _course_name, _username):
            return self.course_admin or self.stored_user.instance_admin

        def get_course_access_users(self, _course_name):
            levels = []
            if self.stored_user.instance_admin:
                levels.append("instance_admin")
            if self.course_admin:
                levels.append("course_admin")
            if not levels:
                return []
            return [
                CourseAccessUser(
                    username=self.stored_user.username,
                    first_name=self.stored_user.first_name,
                    last_name=self.stored_user.last_name,
                    access_levels=levels,
                )
            ]

        def sync_and_get_admin_status(self, course_name: str, username: str, course_admin: bool) -> bool:
            self.course_admin = self.course_admin or course_admin
            return self.course_admin

        def max_score_started(self, _course_name):
            return 100

        def update_or_create_user(self, username: str, first_name: str, last_name: str, rms_id: int, auth_id: int):
            pass

    return MockStorageApi()


@pytest.fixture
def mock_course():
    class MockCourse(MockCourseBase):
        def __init__(self):
            super().__init__()
            self.registration_secret = TEST_SECRET
            self.gitlab_course_group = TEST_GROUP_NAME
            self.gitlab_course_public_repo = TEST_PUBLIC_REPO
            self.gitlab_course_students_group = TEST_STUDENTS_GROUP
            self.task_url_template = "https://gitlab.example.com/$GROUP_NAME/$USER_NAME/$TASK_NAME"
            self.links = {}

    return MockCourse()


@pytest.fixture(autouse=True)
def setup_environment(monkeypatch):
    monkeypatch.setenv("MANYTASK_COURSE_TOKEN", TEST_TOKEN)
    monkeypatch.setenv("REGISTRATION_SECRET", TEST_SECRET)
    monkeypatch.setenv("FLASK_SECRET_KEY", TEST_SECRET_KEY)
    monkeypatch.setenv("TESTING", "true")
    yield


def test_healthcheck(app):
    with app.test_request_context():
        response = app.test_client().get("/healthcheck")
        assert response.status_code == HTTPStatus.OK
        assert response.data == b"OK"


def test_course_page_not_ready(app, mock_gitlab_oauth):
    with (
        app.test_request_context(),
        patch.object(app.storage_api, "get_course") as mock_get_course,
    ):
        mock_get_course.return_value = make_created_course_mock()
        app.oauth = mock_gitlab_oauth
        response = app.test_client().get(f"/{TEST_COURSE_NAME}/")
        assert response.status_code == HTTPStatus.FOUND
        assert response.headers["Location"] == f"/{TEST_COURSE_NAME}/not_ready"


def test_course_page_invalid_session(app, mock_gitlab_oauth):
    with app.test_request_context():
        app.oauth = mock_gitlab_oauth
        response = app.test_client().get(f"/{TEST_COURSE_NAME}/")
        assert response.status_code == HTTPStatus.FOUND
        assert response.location == url_for("root.signup")


def test_course_page_only_with_valid_session(app, mock_gitlab_oauth):
    with app.test_request_context():
        with (
            app.test_client() as client,
            patch.object(app.storage_api, "check_user_on_course") as mock_check_user_on_course,
        ):
            with client.session_transaction() as sess:
                sess.update(build_test_session())
            app.oauth = mock_gitlab_oauth
            mock_check_user_on_course.return_value = False
            response = client.get(f"/{TEST_COURSE_NAME}/")
            assert response.status_code == HTTPStatus.FOUND
            assert response.location == f"/{TEST_COURSE_NAME}/create_project"


def test_course_scores_reads_current_user_without_syncing(app: Any, mock_gitlab_oauth: Any) -> None:
    app.oauth = mock_gitlab_oauth
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "get_scores", side_effect=[{"task1": 25}, {"task1": 100}]) as get_scores,
        patch.object(app.storage_api, "get_bonus_score", return_value=10),
        patch.object(app.storage_api, "max_score_started", return_value=200),
        patch.object(app.storage_api, "sync_user_on_course") as sync,
        patch.object(app.rms_api, "check_project_exists") as check_project,
        patch.object(app.auth_api, "check_user_is_authenticated") as check_auth,
    ):
        set_session(client, build_test_session(include_manytask=True))
        for score in (25, 100):
            response = client.get(f"/{TEST_COURSE_NAME}/scores?username=someone-else")
            assert response.status_code == HTTPStatus.OK
            assert response.json == {"scores": {"task1": score}, "bonus_score": 10, "max_score": 200}
            assert response.headers["Cache-Control"] == "no-store"
        assert get_scores.call_args.args == (TEST_COURSE_NAME, TEST_USERNAME)
        sync.assert_not_called()
        check_project.assert_not_called()
        check_auth.assert_not_called()


def test_course_scores_requires_session(app: Any) -> None:
    with app.test_client() as client, patch.object(app.storage_api, "get_scores") as get_scores:
        response = client.get(f"/{TEST_COURSE_NAME}/scores")
        assert response.status_code == HTTPStatus.UNAUTHORIZED
        get_scores.assert_not_called()


@pytest.mark.parametrize("invalid_part", ["auth", "rms", "manytask", "deleted_user", "replaced_user"])
def test_course_scores_rejects_invalid_identity(app: Any, invalid_part: str) -> None:
    user_session = build_test_session(include_manytask=True)
    if invalid_part in {"auth", "rms", "manytask"}:
        user_session[invalid_part]["version"] = 0
    if invalid_part == "replaced_user":
        user_session["manytask"]["user_id"] = -1
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "get_scores") as get_scores,
    ):
        if invalid_part == "deleted_user":
            app.storage_api.get_stored_user_by_auth_id = lambda _auth_id: None
        set_session(client, user_session)
        response = client.get(f"/{TEST_COURSE_NAME}/scores")
        assert response.status_code == HTTPStatus.UNAUTHORIZED
        get_scores.assert_not_called()


@pytest.mark.parametrize("enrolled,hidden,admin", [(False, False, False), (True, True, False), (True, True, True)])
def test_course_scores_checks_course_access(
    app: Any, mock_gitlab_oauth: Any, mock_course: Any, enrolled: bool, hidden: bool, admin: bool
) -> None:
    app.oauth = mock_gitlab_oauth
    mock_course.status = CourseStatus.HIDDEN if hidden else CourseStatus.IN_PROGRESS
    app.storage_api.course_admin = admin
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "check_user_on_course", return_value=enrolled),
        patch.object(app.storage_api, "get_scores", return_value={}) as get_scores,
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/scores")
        if admin:
            assert response.status_code == HTTPStatus.OK
            assert response.json["scores"] == {}
        else:
            assert response.status_code == HTTPStatus.FORBIDDEN
            get_scores.assert_not_called()


@pytest.mark.parametrize("status", [CourseStatus.CREATED, None])
def test_course_scores_requires_ready_course(app: Any, mock_gitlab_oauth: Any, mock_course: Any, status: Any) -> None:
    app.oauth = mock_gitlab_oauth
    mock_course.status = status
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "get_course", return_value=mock_course if status else None),
        patch.object(app.storage_api, "get_scores") as get_scores,
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/scores")
        assert response.status_code == HTTPStatus.FOUND
        get_scores.assert_not_called()


@pytest.mark.parametrize(
    "page", ["/", f"/{TEST_COURSE_NAME}/", f"/{TEST_COURSE_NAME}/database", "/instance_admin/panel"]
)
def test_profile_form_returns_to_its_page(app: Any, mock_gitlab_oauth: Any, page: str) -> None:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    app.storage_api.stored_user.instance_admin = True

    with (
        app.test_client() as client,
        patch.object(app.storage_api, "get_all_users", return_value=[app.storage_api.stored_user], create=True),
        patch.object(app.storage_api, "update_user_profile", create=True) as update_profile,
    ):
        set_session(client, build_test_session(include_manytask=True))
        profile_page = client.get(page)
        assert profile_page.status_code == HTTPStatus.OK
        form = BeautifulSoup(profile_page.data, "html.parser").select_one("#changeUserInfoForm")
        assert form is not None
        form_data = {field["name"]: field["value"] for field in form.select('input[type="hidden"]')}
        form_data.update(username=TEST_USERNAME, first_name=TEST_FIRST_NAME, last_name=TEST_LAST_NAME)

        response = client.post(form["action"], data=form_data, headers={"Referer": "https://example.invalid/"})

    assert response.status_code == HTTPStatus.FOUND
    assert response.location == page
    update_profile.assert_called_once_with(TEST_USERNAME, TEST_FIRST_NAME, TEST_LAST_NAME)


@pytest.mark.parametrize(
    ("return_to", "return_course"),
    [("", ""), ("unsupported", TEST_COURSE_NAME), ("course.course_page", "group/course")],
)
def test_profile_update_falls_back_to_course_list(
    app: Any, mock_gitlab_oauth: Any, return_to: str, return_course: str
) -> None:
    app.oauth = mock_gitlab_oauth
    with (
        app.test_client() as client,
        patch("manytask.web.validate_csrf"),
        patch.object(app.storage_api, "update_user_profile", create=True),
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.post(
            "/update_profile",
            data={"username": TEST_USERNAME, "return_to": return_to, "return_course": return_course},
            headers={"Referer": f"http://localhost/{TEST_COURSE_NAME}/"},
        )

    assert response.status_code == HTTPStatus.FOUND
    assert response.location == "/"


@pytest.mark.parametrize("page", ["", "database"])
@pytest.mark.parametrize("instance_admin", [False, True])
@pytest.mark.parametrize("course_admin", [False, True])
def test_visiting_course_preserves_only_explicit_course_admin_rights(
    app: Any, mock_gitlab_oauth: Any, page: str, instance_admin: bool, course_admin: bool
) -> None:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    app.storage_api.stored_user.instance_admin = instance_admin
    app.storage_api.course_admin = course_admin

    with app.test_client() as client:
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/{page}")
        assert response.status_code == HTTPStatus.OK
        assert app.storage_api.course_admin is course_admin

        app.storage_api.stored_user.instance_admin = False
        response = client.get(f"/{TEST_COURSE_NAME}/{page}")

    assert response.status_code == HTTPStatus.OK
    assert app.storage_api.check_if_course_admin(TEST_COURSE_NAME, TEST_USERNAME) is course_admin


@pytest.mark.parametrize("page", ["", "database"])
def test_personal_task_order_is_only_offered_on_assignments(app, mock_gitlab_oauth, page):
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    with app.test_client() as client:
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/{page}")
    assert response.status_code == HTTPStatus.OK
    soup = BeautifulSoup(response.data, "html.parser")
    control = soup.find("button", id="task-group-order")
    if page == "database":
        assert control is None
        return
    assert control is not None
    assert control["type"] == "button"
    assert control.get_text(strip=True) == "Show oldest first"
    assert control["data-username"] == TEST_USERNAME
    assert control["data-course-name"] == TEST_COURSE_NAME


@pytest.mark.parametrize("max_scores", [[100, 100], [0], []])
def test_course_page_defers_scores_to_endpoint(app: Any, mock_gitlab_oauth: Any, max_scores: list[int]) -> None:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    group = ManytaskGroupConfig(
        group="Homework",
        start=start,
        end=start + timedelta(days=7),
        tasks=[
            ManytaskTaskConfig(task=f"task{index}", score=score, is_bonus=index > 1)
            for index, score in enumerate(max_scores, start=1)
        ],
    )
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "get_groups", return_value=[group]),
        patch.object(app.storage_api, "get_scores") as get_scores,
        patch.object(app.storage_api, "get_bonus_score") as get_bonus_score,
        patch.object(app.storage_api, "max_score_started") as max_score_started,
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/")

    assert response.status_code == HTTPStatus.OK
    get_scores.assert_not_called()
    get_bonus_score.assert_not_called()
    max_score_started.assert_not_called()
    soup = BeautifulSoup(response.data, "html.parser")
    control = soup.find("button", id="solved-last")
    assert control is not None
    assert control.get_text(strip=True) == "Hide solved"
    assert control["aria-pressed"] == "false"
    rendered_group = soup.select_one("#task-groups > [data-group-solved]")
    assert rendered_group is not None
    assert rendered_group["data-group-solved"] == "false"
    assert not rendered_group.has_attr("hidden")
    assert soup.find("script", src="/static/js/solved-last.js?v=2") is not None
    assert soup.find("script", src="/static/js/course-scores.js?v=1") is not None
    assert soup.select_one("#task-groups")["data-scores-url"] == f"/{TEST_COURSE_NAME}/scores"
    assert soup.select_one("#task-groups")["aria-busy"] == "true"
    assert soup.select_one("#scores-status").get_text(strip=True) == "Loading scores…"
    assert soup.select_one("[data-score-total]").get_text(strip=True) == "…"
    for index, card in enumerate(soup.select("[data-task-name]"), start=1):
        assert card["data-task-name"] == f"task{index}"
        assert card["data-max-score"] == str(max_scores[index - 1])
        assert card.select_one(".score").get_text(strip=True) == f"…/{max_scores[index - 1]}"


def test_course_page_uses_rms_username_for_project_existence_check(app, mock_gitlab_oauth):
    """Regression for the SourceCraft ``SlugIsNotAvailable`` 500 on enrollment.

    ``check_project_exists`` must be called with the RMS-native username (as stored in
    ``session['rms']['username']``), not the auth-provider login (``session['auth']['username']``).
    Otherwise, for users whose SC username differs from their Yandex login (e.g. Yandex ``Ps5``
    -> SC ``ps5-1``), the existence check produces a false negative and sends them to recovery
    even though their repository exists.
    """
    CSRFProtect(app)
    with app.test_request_context():
        with (
            app.test_client() as client,
            patch.object(app.rms_api, "check_project_exists", return_value=False) as mock_check,
        ):
            # Simulate divergent identities: auth session has Yandex login, RMS session has SC username.
            session_data = build_test_session()
            session_data["rms"]["username"] = "ps5-1"
            session_data["auth"]["username"] = "Ps5"
            session_data["manytask"] = {
                "version": 1.0,
                "user_id": TEST_USER_ID,
                "username": "Ps5",  # stored username is auth login
            }
            with client.session_transaction() as sess:
                sess.update(session_data)
            app.oauth = mock_gitlab_oauth

            client.get(f"/{TEST_COURSE_NAME}/")

            mock_check.assert_called_once()
            call_kwargs = mock_check.call_args.kwargs
            assert call_kwargs["project_name"] == "ps5-1", (
                "Existence check must use the RMS-native username so the slug matches what "
                "create_project builds; got the auth login instead, which is the reported bug."
            )


@pytest.mark.parametrize("page", ["", "database", "create_project"])
def test_enrolled_user_with_missing_repository_sees_recovery(app, mock_gitlab_oauth, page):
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    app.rms_api.projects.pop(f"{TEST_STUDENTS_GROUP}/{TEST_USERNAME}")

    with app.test_client() as client:
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/{page}")
        assert response.status_code == HTTPStatus.FOUND
        assert response.location == f"/{TEST_COURSE_NAME}/recover_project"

        recovery = client.get(response.location)
        assert recovery.status_code == HTTPStatus.OK
        assert b"Your course repository has been lost or deleted" in recovery.data
        soup = BeautifulSoup(recovery.data, "html.parser")
        form = soup.find("form", action=f"/{TEST_COURSE_NAME}/recover_project")
        assert form.find("button", type="submit").get_text(strip=True) == "Re-create repository"
        assert form.find("input", {"name": "csrf_token"}) is not None


def test_recovery_recreates_repository_from_current_public_repo(app, mock_course, mock_gitlab_oauth):
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    app.rms_api.projects.pop(f"{TEST_STUDENTS_GROUP}/{TEST_USERNAME}")
    mock_course.gitlab_course_public_repo = "course/current-public"

    with app.test_client() as client:
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/recover_project")
        csrf_token = BeautifulSoup(response.data, "html.parser").find("input", {"name": "csrf_token"})["value"]

        with (
            patch.object(app.rms_api, "create_project", wraps=app.rms_api.create_project) as create_repo,
            patch.object(app.storage_api, "sync_user_on_course") as sync_membership,
        ):
            response = client.post(f"/{TEST_COURSE_NAME}/recover_project", data={"csrf_token": csrf_token})

        assert response.status_code == HTTPStatus.FOUND
        assert response.location == f"/{TEST_COURSE_NAME}/"
        create_repo.assert_called_once()
        rms_user, students_group, public_repo, ci_config_path, protected_branches = create_repo.call_args.args
        assert rms_user.username == TEST_USERNAME
        assert students_group == TEST_STUDENTS_GROUP
        assert public_repo == "course/current-public"
        assert ci_config_path == mock_course.ci_config_path
        assert protected_branches == mock_course.protected_branches
        sync_membership.assert_not_called()
        assert app.rms_api.check_project_exists(TEST_USERNAME, TEST_STUDENTS_GROUP)
        assert client.get(f"/{TEST_COURSE_NAME}/").status_code == HTTPStatus.OK


def test_recovery_requires_existing_enrollment(app, mock_gitlab_oauth):
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "check_user_on_course", return_value=False),
        patch.object(app.rms_api, "create_project") as create_repo,
    ):
        set_session(client, build_test_session(include_manytask=True))
        enrollment = client.get(f"/{TEST_COURSE_NAME}/create_project")
        csrf_token = BeautifulSoup(enrollment.data, "html.parser").find("input", {"name": "csrf_token"})["value"]
        response = client.post(f"/{TEST_COURSE_NAME}/recover_project", data={"csrf_token": csrf_token})
        assert response.status_code == HTTPStatus.FORBIDDEN
        create_repo.assert_not_called()


def test_recovery_skips_creation_when_repository_has_returned(app, mock_gitlab_oauth):
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    with app.test_client() as client:
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/recover_project")
        assert response.status_code == HTTPStatus.FOUND
        assert response.location == f"/{TEST_COURSE_NAME}/"


def test_recovery_shows_rms_error_without_leaking_backend_details(app, mock_gitlab_oauth):
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    app.rms_api.projects.pop(f"{TEST_STUDENTS_GROUP}/{TEST_USERNAME}")

    with (
        app.test_client() as client,
        patch.object(app.rms_api, "create_project", side_effect=RmsApiException("ResourceExhausted")),
    ):
        set_session(client, build_test_session(include_manytask=True))
        recovery = client.get(f"/{TEST_COURSE_NAME}/recover_project")
        csrf_token = BeautifulSoup(recovery.data, "html.parser").find("input", {"name": "csrf_token"})["value"]

        response = client.post(f"/{TEST_COURSE_NAME}/recover_project", data={"csrf_token": csrf_token})
        assert response.status_code == HTTPStatus.OK
        assert b"course staff" in response.data
        assert b"ResourceExhausted" not in response.data
        assert not app.rms_api.check_project_exists(TEST_USERNAME, TEST_STUDENTS_GROUP)


def test_signup_get(app):
    CSRFProtect(app)
    with app.test_request_context():
        response = app.test_client().get("/signup")
        assert response.status_code == HTTPStatus.OK


def test_signup_get_disabled_redirects_to_login(app):
    CSRFProtect(app)
    app.app_config.disable_signup = True
    with app.test_request_context():
        response = app.test_client().get("/signup")
        assert response.status_code == HTTPStatus.FOUND
        assert response.location == url_for("root.login")


def test_signup_post_password_mismatch(app, mock_course):
    CSRFProtect(app)
    with app.test_client() as client:
        response = client.get("/signup")
        soup = BeautifulSoup(response.data, "html.parser")
        csrf_token = soup.find("input", {"name": "csrf_token"})["value"]

        response = client.post(
            "/signup",
            data={
                "csrf_token": csrf_token,
                "username": TEST_USERNAME,
                "firstname": "Test",
                "lastname": "User",
                "email": "test@example.com",
                "password": "password123",
                "password2": "password456",
                "secret": mock_course.registration_secret,
            },
        )
        assert response.status_code == HTTPStatus.OK
        assert b"Passwords don&#39;t match" in response.data


def test_logout(app):
    with app.test_request_context():
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess["auth"] = {"version": TEST_GITLAB_SESSION_VERSION, "username": TEST_USERNAME}
            response = client.get("/logout")
            assert response.status_code == HTTPStatus.FOUND
            assert response.headers["Location"] == "/"
            with client.session_transaction() as sess:
                assert "auth" not in sess


def test_index_shows_profile_menu(app, mock_gitlab_oauth):
    """
    The course list page should show the user menu
    """
    CSRFProtect(app)
    with app.test_request_context():
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess["auth"] = {
                    "version": TEST_GITLAB_SESSION_VERSION,
                    "username": TEST_USERNAME,
                    "user_auth_id": TEST_USER_ID,
                    "access_token": TEST_TOKEN,
                    "refresh_token": TEST_TOKEN,
                }
                sess["rms"] = {
                    "version": TEST_CLIENT_PROFILE_SESSION_VERSION,
                    "rms_id": TEST_RMS_ID,
                    "username": TEST_USERNAME,
                }
                sess["manytask"] = {
                    "version": 1.5,
                    "user_id": TEST_USER_ID,
                    "username": TEST_USERNAME,
                }
            app.oauth = mock_gitlab_oauth
            response = client.get("/")
            assert response.status_code == HTTPStatus.OK
            body = response.data.decode()
            assert "nav-user-menu" in body
            assert "changeUserInfoModal" in body
            assert TEST_USERNAME in body


def test_index_renders_list_and_table_views(app, mock_gitlab_oauth):
    """The course list page should offer both the list and the table view."""
    CSRFProtect(app)
    with app.test_request_context():
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess.update(build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth
            response = client.get("/")
            assert response.status_code == HTTPStatus.OK
            body = response.data.decode()

            # Both view containers and the toggle button are present.
            assert 'id="coursesListView"' in body
            assert 'id="coursesTableView"' in body
            assert 'id="toggleViewBtn"' in body
            assert 'id="courses-table"' in body
            # Tabulator assets are loaded.
            assert "tabulator" in body
            assert "tabulator-theme.js" in body


def test_courses_template_without_admin_namespaces(app):
    """An older route without namespace data can still render the course list."""
    with app.test_request_context():
        body = render_template(
            "courses.html", courses=[], status_order=[], can_create_courses=False, is_instance_admin=False
        )

    assert "const adminNamespacesData = [];" in body


def test_index_edit_flag_hidden_for_regular_user(app, mock_gitlab_oauth):
    """A regular user must not receive an editable course in the table data."""
    CSRFProtect(app)
    with app.test_request_context():
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess.update(build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth
            response = client.get("/")
            assert response.status_code == HTTPStatus.OK
            body = response.data.decode()
            assert '"can_edit": true' not in body
            assert "createNamespaceModal" not in body
            assert "create-namespace.js" not in body


@pytest.mark.parametrize("instance_admin", [True, False], ids=["instance_admin", "course_admin"])
def test_index_edit_flag_present_for_admin(app: Any, mock_gitlab_oauth: Any, instance_admin: bool) -> None:
    """Both instance and course admins can edit from the table."""
    CSRFProtect(app)
    app.storage_api.stored_user.instance_admin = instance_admin
    app.storage_api.course_admin = not instance_admin
    with app.test_request_context():
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess.update(build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth
            response = client.get("/")
            assert response.status_code == HTTPStatus.OK
            body = response.data.decode()
            assert '"can_edit": true' in body
            assert f"/instance_admin/courses/{TEST_COURSE_NAME}/edit" in body


def test_index_renders_namespace_table_for_namespace_admin(app, mock_gitlab_oauth):
    CSRFProtect(app)
    namespace = MockCourseBase()
    namespace.id = 1
    namespace.name = "Test namespace"
    namespace.slug = "test-namespace"
    namespace.description = "Namespace description"
    namespace.gitlab_group_id = 1

    app.storage_api.get_visible_courses = lambda *args, **kwargs: [
        CourseListEntry(
            TEST_COURSE_NAME, CourseStatus.HIDDEN, namespace.id, namespace.slug, namespace_role="namespace_admin"
        )
    ]
    app.storage_api.get_admin_namespaces_with_user_counts = lambda *args, **kwargs: [(namespace, 2)]

    with app.test_request_context():
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess.update(build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth

            response = client.get("/")

    assert response.status_code == HTTPStatus.OK
    body = response.data.decode()
    assert "Namespaces you administer" in body
    assert 'id="admin-namespaces-table"' in body
    assert "adminNamespacesData" in body
    assert '"courses_count": 1' in body
    assert '"users_count": 2' in body
    assert 'title: "Edit"' in body
    assert "Test namespace" in body
    assert "/instance_admin/namespaces/1" in body
    assert "createNamespaceModal" not in body
    assert "create-namespace.js" not in body


@pytest.mark.parametrize("with_namespace", [True, False], ids=["existing_namespace", "first_namespace"])
def test_index_namespace_creation_for_instance_admin(app: Any, mock_gitlab_oauth: Any, with_namespace: bool) -> None:
    CSRFProtect(app)
    namespace = MockCourseBase()
    namespace.id = 1
    namespace.name = "Test namespace"
    namespace.slug = "test-namespace"
    namespace.description = None
    namespace.gitlab_group_id = 1

    app.storage_api.stored_user.instance_admin = True
    app.storage_api.get_admin_namespaces_with_user_counts = lambda *args, **kwargs: (
        [(namespace, 0)] if with_namespace else []
    )

    with app.test_request_context():
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess.update(build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth

            response = client.get("/")

    assert response.status_code == HTTPStatus.OK
    body = response.data.decode()
    soup = BeautifulSoup(body, "html.parser")
    create_button = soup.find("button", attrs={"data-bs-target": "#createNamespaceModal"})
    assert create_button is not None
    assert create_button.get_text(" ", strip=True) == "Create namespace"
    assert soup.find("div", id="createNamespaceModal") is not None
    assert "create-namespace.js" in body
    if with_namespace:
        assert "Namespaces you administer" in body
        assert '"courses_count": 0' in body
        assert body.index('id="admin-namespaces-table"') < body.index('data-bs-target="#createNamespaceModal"')


@pytest.mark.parametrize("description", [None, "Namespace <description>\nMore details"])
def test_namespace_admin_can_access_namespace_panel(
    app: Flask, mock_gitlab_oauth: Any, description: str | None
) -> None:
    """Namespace admins can open the panel where they manage their namespace."""
    namespace = MockCourseBase()
    namespace.id = 1
    namespace.name = "Test namespace"
    namespace.slug = "test-namespace"
    namespace.description = description
    namespace.gitlab_group_id = 1

    app.storage_api.get_namespace_by_id = lambda _namespace_id, _username: (namespace, "namespace_admin")
    app.storage_api.get_namespace_users = lambda _namespace_id: []
    app.storage_api.get_namespace_courses = lambda _namespace_id: []
    app.storage_api.get_all_users = lambda: []

    with app.test_request_context():
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess.update(build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth

            response = client.get(f"/instance_admin/namespaces/{namespace.id}")

    assert response.status_code == HTTPStatus.OK
    soup = BeautifulSoup(response.data, "html.parser")
    form = soup.find("form", id="namespaceSettingsForm")
    assert form is not None
    assert form["data-update-url"] == f"/api/namespaces/{namespace.id}"
    name_input = form.find("input", id="namespaceName", attrs={"name": "name"})
    assert name_input is not None
    assert name_input["value"] == namespace.name
    assert name_input.has_attr("required")
    description_input = form.find("textarea", id="namespaceDescription", attrs={"name": "description"})
    assert description_input is not None
    assert description_input.get_text() == (description or "")
    submit = form.find("button", attrs={"type": "submit"})
    assert submit is not None
    assert submit.get_text(strip=True) == "Save Changes"
    assert form.find("button", attrs={"data-bs-target": "#deleteNamespaceModal"}) is not None
    delete_form = soup.find("form", id="deleteNamespaceForm")
    assert delete_form is not None
    assert delete_form["data-delete-url"] == f"/api/namespaces/{namespace.id}"
    assert delete_form["data-redirect-url"] == "/"
    assert delete_form.find("input", id="deleteNamespaceName").has_attr("required")
    assert delete_form.find("button", attrs={"type": "submit"}).has_attr("disabled")
    assert soup.find(id="deleteNamespaceExpectedName").get_text() == namespace.name
    assert soup.find(id="deleteNamespaceError")["role"] == "alert"
    assert "namespace-delete.js" in response.text


def test_namespace_admin_cannot_access_another_namespace_panel(app, mock_gitlab_oauth):
    """Namespace admin access is limited to the requested namespace."""
    app.storage_api.get_namespace_by_id = lambda namespace_id, _username: (
        MockCourseBase(),
        "namespace_admin" if namespace_id == 1 else "program_manager",
    )

    with app.test_request_context():
        with app.test_client() as client:
            with client.session_transaction() as sess:
                sess.update(build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth

            response = client.get("/instance_admin/namespaces/2")

    assert response.status_code == HTTPStatus.FORBIDDEN


def test_not_ready(app):
    with app.test_request_context():
        with (
            app.test_client() as client,
            patch.object(app.storage_api, "check_if_instance_admin") as mock_check_if_instance_admin,
        ):
            with client.session_transaction() as sess:
                sess.update(build_test_session(include_manytask=True))
            mock_check_if_instance_admin.return_value = True
            response = client.get(f"/{TEST_COURSE_NAME}/not_ready")
            assert response.status_code == HTTPStatus.FOUND


def test_not_ready_anonymous(app, mock_course):
    """Anonymous users (no session) must see the not_ready page, not a 500."""
    with app.test_request_context():
        with patch.object(mock_course, "status", CourseStatus.CREATED):
            response = app.test_client().get(f"/{TEST_COURSE_NAME}/not_ready")
            assert response.status_code == HTTPStatus.OK
            assert f'href="/instance_admin/courses/{TEST_COURSE_NAME}/edit"' not in response.text


def test_not_ready_links_to_settings_for_course_admin(course_admin_client: FlaskClient, mock_course: Any) -> None:
    mock_course.status = CourseStatus.CREATED
    response = course_admin_client.get(f"/{TEST_COURSE_NAME}/not_ready")
    assert response.status_code == HTTPStatus.OK
    assert f'href="/instance_admin/courses/{TEST_COURSE_NAME}/edit"' in response.text


def check_admin_in_data(response: TestResponse, check_true: bool) -> None:
    assert response.status_code == HTTPStatus.OK
    edit_link = f'href="/instance_admin/courses/{TEST_COURSE_NAME}/edit"'
    assert (edit_link in response.text) == check_true
    if check_true:
        assert b'class="adm-badge' in response.data
    else:
        assert b'class="adm-badge' not in response.data


def check_admin_status_code(response, check_true):
    if check_true:
        assert response.status_code != HTTPStatus.FORBIDDEN
    else:
        assert response.status_code == HTTPStatus.FORBIDDEN


@pytest.mark.parametrize(
    "path_and_func",
    [
        [f"/{TEST_COURSE_NAME}/", check_admin_in_data],
        [f"/{TEST_COURSE_NAME}/database", check_admin_in_data],
    ],
)
@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize("get_param_admin", ["true", "1", "yes", None, "false", "0", "no", "random_value"])
def test_course_page_user_sync(app, mock_gitlab_oauth, mock_course, path_and_func, debug, get_param_admin):
    path, check_func = path_and_func
    CSRFProtect(app)

    if get_param_admin is not None:
        path += f"?admin={get_param_admin}"

    with app.test_request_context():
        with app.test_client() as client:
            set_session(client, build_test_session())

            app.oauth = mock_gitlab_oauth
            app.debug = debug

            # not instance admin, not course admin
            response = client.get(path)

            if app.debug:
                # in debug admin flag is the same as get param
                check_func(response, get_param_admin in ("true", "1", "yes", None))
            else:
                check_func(response, False)

            set_session(client, build_test_session())

            app.storage_api.course_admin = True

            # not instance admin, but course admin
            response = client.get(path)

            if app.debug:
                # in debug admin flag is the same as get param
                check_func(response, get_param_admin in ("true", "1", "yes", None))
            else:
                check_func(response, True)

            set_session(client, build_test_session())

            app.storage_api.course_admin = False
            app.storage_api.stored_user.instance_admin = True

            # instance admin => course admin
            response = client.get(path)

            if app.debug:
                # in debug admin flag is the same as get param
                check_func(response, get_param_admin in ("true", "1", "yes", None))
            else:
                check_func(response, True)


def test_signup_post_success(app, mock_gitlab_oauth, mock_storage_api, mock_course):
    CSRFProtect(app)
    data = {
        "username": TEST_USERNAME_1,
        "firstname": TEST_FIRST_NAME_1,
        "lastname": TEST_LAST_NAME_1,
        "email": "test@example.com",
        "password": "password",
        "password2": "password",
    }

    with (
        patch.object(mock_gitlab_oauth.auth_provider, "authorize_access_token") as mock_authorize_access_token,
        patch.object(mock_storage_api, "update_or_create_user") as mock_register_new_mt_user,
        patch.object(mock_storage_api, "get_stored_user_by_username", side_effect=NoResultFound),
        # app.test_request_context(),
    ):
        app.oauth = mock_gitlab_oauth
        mock_authorize_access_token.return_value = {
            "access_token": "test_token",
            "refresh_token": "test_token",
        }
        with app.test_client() as client:
            response = client.get("/signup")
            soup = BeautifulSoup(response.data, "html.parser")
            csrf_token = soup.find("input", {"name": "csrf_token"})["value"]
            data["csrf_token"] = csrf_token
            response = client.post(url_for("root.signup", course_name=TEST_COURSE_NAME), data=data)
            assert response.status_code == HTTPStatus.FOUND
            assert response.location == url_for("root.login")

            rms_user = app.rms_api.get_rms_user_by_username(TEST_USERNAME_1)

            mock_register_new_mt_user.assert_called_once_with(
                username=TEST_USERNAME_1,
                first_name=TEST_FIRST_NAME_1,
                last_name=TEST_LAST_NAME_1,
                rms_id=rms_user.id,
                auth_id=int(rms_user.id),
            )


def _signup_form_data(client: FlaskClient, username: str) -> dict[str, str]:
    response = client.get("/signup")
    csrf_token = BeautifulSoup(response.data, "html.parser").find("input", {"name": "csrf_token"})["value"]
    return {
        "csrf_token": csrf_token,
        "username": username,
        "firstname": TEST_FIRST_NAME,
        "lastname": TEST_LAST_NAME,
        "email": TEST_EMAIL,
        "password": TEST_PASSWORD,
        "password2": TEST_PASSWORD,
    }


def test_signup_rejects_missing_gitlab_account_for_existing_manytask_username(app):
    CSRFProtect(app)
    with (
        app.test_client() as client,
        patch.object(app.rms_api, "get_rms_user_by_username", side_effect=RmsApiException("User not found")),
        patch.object(app.rms_api, "register_new_user") as register_new_user,
        patch.object(app.storage_api, "update_or_create_user") as update_or_create_user,
    ):
        response = client.post("/signup", data=_signup_form_data(client, TEST_USERNAME))

    assert response.status_code == HTTPStatus.OK
    assert b"The GitLab account for this Manytask username is missing." in response.data
    assert b"Please contact Manytask support." in response.data
    register_new_user.assert_not_called()
    update_or_create_user.assert_not_called()


def test_signup_rejects_existing_username_with_gitlab_account(app):
    CSRFProtect(app)
    with (
        app.test_client() as client,
        patch.object(app.rms_api, "register_new_user") as register_new_user,
    ):
        response = client.post("/signup", data=_signup_form_data(client, TEST_USERNAME))

    assert response.status_code == HTTPStatus.OK
    assert b"This username is already registered. Please log in." in response.data
    register_new_user.assert_not_called()


def test_signup_allows_unbound_initial_admin(app):
    CSRFProtect(app)
    admin = app.storage_api.stored_user
    admin.username = TEST_USERNAME_1
    admin.instance_admin = True
    admin.rms_id = "-1"
    admin.auth_id = -1

    with (
        app.test_client() as client,
        patch.object(app.storage_api, "update_or_create_user") as update_or_create_user,
    ):
        response = client.post("/signup", data=_signup_form_data(client, TEST_USERNAME_1))

    assert response.status_code == HTTPStatus.FOUND
    assert response.location == "/login"
    update_or_create_user.assert_called_once()


def test_signup_shows_support_message_if_username_is_claimed_during_registration(app):
    CSRFProtect(app)
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "get_stored_user_by_username", side_effect=NoResultFound),
        patch.object(app.storage_api, "update_or_create_user", side_effect=UserIdentityConflictError("conflict")),
    ):
        response = client.post("/signup", data=_signup_form_data(client, TEST_USERNAME_1))

    assert response.status_code == HTTPStatus.OK
    assert b"The GitLab account for this Manytask username is missing." in response.data
    assert b"Please contact Manytask support." in response.data


def test_login_get_redirect_to_gitlab(app, mock_gitlab_oauth):
    with app.test_request_context():
        app.oauth = mock_gitlab_oauth

        with (
            patch.object(mock_gitlab_oauth.auth_provider, "authorize_redirect") as mock_authorize_redirect,
            app.test_request_context(),
        ):
            app.test_client().get(url_for("root.login"))
            mock_authorize_redirect.assert_called_once()
            args, _ = mock_authorize_redirect.call_args
            assert args[0] == url_for("root.login_finish", _external=True)


def test_login_finish_get_with_code(app, mock_gitlab_oauth):
    with (
        patch.object(app.auth_api, "get_authenticated_user") as mock_get_authenticated_user,
        patch.object(mock_gitlab_oauth.auth_provider, "authorize_access_token") as mock_authorize_access_token,
        app.test_request_context(),
    ):
        app.oauth = mock_gitlab_oauth

        mock_get_authenticated_user.return_value = AuthenticatedUser(id=TEST_USER_ID, username=TEST_USERNAME)
        mock_authorize_access_token.return_value = {
            "access_token": "test_token",
            "refresh_token": "test_token",
        }

        response = app.test_client().get(url_for("root.login_finish"), query_string={"code": "test_code"})

        assert response.status_code == HTTPStatus.FOUND
        assert response.location == url_for("root.signup_finish")

        mock_authorize_access_token.assert_called_once()

        mock_get_authenticated_user.assert_called_once()
        args, _ = mock_get_authenticated_user.call_args
        assert args[0] == "test_token"


def test_login_oauth_error(app, mock_gitlab_oauth):
    with (
        patch.object(mock_gitlab_oauth.auth_provider, "authorize_access_token", side_effect=OAuthError("OAuth error")),
        app.test_request_context(),
    ):
        app.oauth = mock_gitlab_oauth
        response = app.test_client().get(url_for("root.login"), query_string={"code": "test_code"})
        assert response.status_code == HTTPStatus.FOUND
        assert response.location == url_for("root.index")


def test_signup_finish_with_valid_session(app, mock_gitlab_oauth):
    with app.test_request_context():
        with (
            app.test_client() as client,
            patch.object(app.storage_api, "get_stored_user_by_auth_id") as mock_get_stored_user_by_auth_id,
        ):
            with client.session_transaction() as sess:
                sess.update(build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth
            response = client.post(url_for("root.signup_finish"))
            assert response.status_code == HTTPStatus.FOUND
            assert response.location == url_for("root.index")
            mock_get_stored_user_by_auth_id.assert_not_called()


def test_signup_finish_with_existing_user_in_db(app, mock_gitlab_oauth):
    with app.test_request_context():
        with (
            app.test_client() as client,
        ):
            set_session(client, build_test_session(include_rms=False))
            app.oauth = mock_gitlab_oauth
            response = client.post(url_for("root.signup_finish"))
            assert response.status_code == HTTPStatus.FOUND
            assert response.location == url_for("root.index")

            with client.session_transaction() as sess:
                assert "version" in sess["rms"]
                assert sess["rms"]["username"] == TEST_USERNAME


def test_signup_finish_existing_user_uses_rms_username_not_auth_login(app, mock_gitlab_oauth):
    """Regression: on stale-session restoration, ``session['rms']['username']`` must be the
    RMS-native username (fetched from the RMS API by ``rms_id``), not the auth-provider login.

    On SourceCraft the two can differ (e.g. Yandex login ``Ps5`` vs SC username ``ps5-1`` when
    the natural slug is taken). Aliasing the auth login here poisons downstream slug lookups
    such as ``check_project_exists`` and eventually surfaces as a 500 ``SlugIsNotAvailable``
    from ``create_project``.
    """
    from manytask.abstract import RmsUser as _RmsUser
    from tests.constants import TEST_RMS_ID as _TEST_RMS_ID

    # Simulate SourceCraft assigning a fallback slug: auth login differs from RMS username.
    app.rms_api.users[_TEST_RMS_ID] = _RmsUser(id=_TEST_RMS_ID, username="ps5-1", name="Test User")

    with app.test_request_context():
        with app.test_client() as client:
            set_session(client, build_test_session(include_rms=False))
            app.oauth = mock_gitlab_oauth
            response = client.post(url_for("root.signup_finish"))
            assert response.status_code == HTTPStatus.FOUND

            with client.session_transaction() as sess:
                # RMS-native username was fetched from the API, not aliased from auth session.
                assert sess["rms"]["username"] == "ps5-1"
                assert sess["auth"]["username"] == TEST_USERNAME  # sanity: auth login unchanged


def test_signup_finish_rejects_different_gitlab_account_for_existing_username(app, mock_gitlab_oauth):
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "get_stored_user_by_auth_id", return_value=None),
        patch.object(app.storage_api, "update_or_create_user") as update_or_create_user,
    ):
        set_session(client, build_test_session(include_rms=False))
        response = client.get("/signup_finish")

    assert response.status_code == HTTPStatus.OK
    assert b"The GitLab account for this Manytask username is missing." in response.data
    assert b"Please contact Manytask support." in response.data
    update_or_create_user.assert_not_called()


def test_signup_finish_allows_unbound_initial_admin(app, mock_gitlab_oauth):
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    admin = app.storage_api.stored_user
    admin.instance_admin = True
    admin.rms_id = "-1"
    admin.auth_id = -1

    with (
        app.test_client() as client,
        patch.object(app.storage_api, "get_stored_user_by_auth_id", side_effect=[None, None, admin]),
        patch.object(app.storage_api, "update_or_create_user") as update_or_create_user,
    ):
        set_session(client, build_test_session(include_rms=False))
        response = client.get("/signup_finish")
        assert response.status_code == HTTPStatus.OK
        assert b"The GitLab account for this Manytask username is missing." not in response.data

        csrf_token = BeautifulSoup(response.data, "html.parser").find("input", {"name": "csrf_token"})["value"]
        response = client.post(
            "/signup_finish", data={"firstname": "Test", "lastname": "User", "csrf_token": csrf_token}
        )

    assert response.status_code == HTTPStatus.FOUND
    assert response.location == "/"
    update_or_create_user.assert_called_once_with(
        username=TEST_USERNAME,
        first_name="Test",
        last_name="User",
        rms_id=TEST_RMS_ID,
        auth_id=TEST_USER_ID,
    )


def test_signup_finish_with_new_user_in_db(app, mock_gitlab_oauth):
    CSRFProtect(app)
    data = {
        "firstname": "Test",
        "lastname": "User",
    }

    with app.test_request_context():
        with (
            app.test_client() as client,
            patch.object(app.storage_api, "get_stored_user_by_auth_id") as mock_get_stored_user_by_auth_id,
            patch.object(app.storage_api, "get_stored_user_by_username", side_effect=NoResultFound),
            patch.object(app.storage_api, "update_or_create_user") as mock_update_or_create_user,
        ):
            set_session(client, build_test_session(include_rms=False))
            app.oauth = mock_gitlab_oauth
            mock_get_stored_user_by_auth_id.side_effect = [None, None, app.storage_api.stored_user]

            response = client.get(url_for("root.signup_finish"))
            soup = BeautifulSoup(response.data, "html.parser")
            csrf_token = soup.find("input", {"name": "csrf_token"})["value"]
            data["csrf_token"] = csrf_token
            response = client.post(url_for("root.signup_finish"), data=data)
            assert response.status_code == HTTPStatus.FOUND
            assert response.location == url_for("root.index")

            with client.session_transaction() as sess:
                assert "version" in sess["rms"]
                assert sess["rms"]["username"] == TEST_USERNAME
                rms_id = sess["rms"]["rms_id"]

            mock_update_or_create_user.assert_called_once_with(
                username=TEST_USERNAME,
                first_name="Test",
                last_name="User",
                rms_id=rms_id,
                auth_id=TEST_USER_ID,
            )


# ----- Course access table on the edit page -----


def _get_edit_course_page(
    app: Any, mock_gitlab_oauth: Any, course_users: list[tuple[StoredUser, bool]] | None = None
) -> BeautifulSoup:
    """Open the course edit page as an instance admin and return the parsed HTML."""
    CSRFProtect(app)  # the settings form renders a csrf_token
    app.storage_api.stored_user.instance_admin = True
    app.storage_api.course_admin = True  # required by the requires_course_admin guard
    app.storage_api.get_course_users_with_admin_status = lambda _course_name: course_users or []

    with app.test_request_context(), app.test_client() as client:
        app.oauth = mock_gitlab_oauth
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(url_for("instance_admin.edit_course", course_name=TEST_COURSE_NAME))
        assert response.status_code == HTTPStatus.OK
        return BeautifulSoup(response.data, "html.parser")


def test_edit_course_renders_access_table(app, mock_gitlab_oauth):
    soup = _get_edit_course_page(app, mock_gitlab_oauth)

    assert soup.find(id="course-access-table") is not None
    assert soup.find(id="access-filter-value") is not None
    assert soup.find(id="access-filter-clear") is not None


@pytest.mark.parametrize("status", [CourseStatus.CREATED, CourseStatus.HIDDEN, CourseStatus.FINISHED])
def test_edit_course_explains_closed_registration(
    app: Flask, mock_course: Any, mock_gitlab_oauth: Any, status: CourseStatus
) -> None:
    mock_course.status = status
    soup = _get_edit_course_page(app, mock_gitlab_oauth)

    assert f'Registration is closed because the course status is "{status.value}".' in soup.get_text(" ", strip=True)
    assert soup.find("a", href=f"/{TEST_COURSE_NAME}/create_project") is None


@pytest.mark.parametrize("members", ["empty", "already_admin", "eligible"])
def test_edit_course_grants_admin_only_to_eligible_members(app: Any, mock_gitlab_oauth: Any, members: str) -> None:
    enrolled_user = replace(app.storage_api.stored_user, username="enrolled-student")
    existing_admin = replace(app.storage_api.stored_user, username="existing-admin")
    non_member = replace(app.storage_api.stored_user, username="not-enrolled")
    app.storage_api.get_all_users = lambda: [enrolled_user, existing_admin, non_member]
    course_users = [] if members == "empty" else [(existing_admin, True)]
    if members == "eligible":
        course_users.append((enrolled_user, False))

    soup = _get_edit_course_page(app, mock_gitlab_oauth, course_users)
    modal = soup.find(id="grantCourseAdminModal")
    assert modal is not None
    assert [option["value"] for option in modal.select("#userToGrant option")] == (
        [enrolled_user.username] if members == "eligible" else []
    )
    assert modal.find(id="grantCourseAdminSubmit").has_attr("disabled") == (members != "eligible")
    if members == "eligible":
        assert "Only users enrolled on this course" in modal.get_text()
        assert modal.find(id="grantCourseAdminEmpty") is None
    else:
        empty_state = modal.find(id="grantCourseAdminEmpty")
        assert empty_state["role"] == "status"
        assert "Users must be enrolled" in empty_state.get_text()
        assert empty_state.find("a")["href"] == f"/{TEST_COURSE_NAME}/create_project"


def test_edit_course_has_no_program_manager_control(app, mock_gitlab_oauth):
    """Program managers are managed on the namespace panel, not from the course page."""
    soup = _get_edit_course_page(app, mock_gitlab_oauth)

    assert soup.find(id="assignProgramManagerModal") is None
    assert soup.find("button", {"data-bs-target": "#assignProgramManagerModal"}) is None


@pytest.fixture
def course_admin_client(app: Flask, mock_gitlab_oauth: Any) -> Any:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    app.storage_api.course_admin = True
    app.storage_api.get_course_users_with_admin_status = lambda _course_name: []
    with app.test_client() as client:
        set_session(client, build_test_session(include_manytask=True))
        yield client


def _course_delete_form(client: FlaskClient) -> Any:
    response = client.get(f"/instance_admin/courses/{TEST_COURSE_NAME}/edit")
    assert response.status_code == HTTPStatus.OK
    return BeautifulSoup(response.data, "html.parser").find(id="deleteCourseModal").find("form")


def test_course_admin_can_delete_empty_course(app: Flask, course_admin_client: FlaskClient) -> None:
    form = _course_delete_form(course_admin_client)
    assert form.find("input", {"name": "confirmation_name"})["required"] == ""
    assert form.find("button", {"type": "submit"}).has_attr("disabled")
    assert form.find(id="deleteCourseError")["role"] == "alert"
    with patch.object(app.storage_api, "delete_course", create=True, return_value=True) as delete:
        response = course_admin_client.post(
            form["action"],
            data={
                "csrf_token": form.find("input", {"name": "csrf_token"})["value"],
                "confirmation_name": TEST_COURSE_NAME,
            },
        )
    delete.assert_called_once_with(TEST_COURSE_NAME)
    assert response.status_code == HTTPStatus.OK
    assert response.json == {"redirect_url": "/"}
    with course_admin_client.session_transaction() as session:
        assert ("success", f"Course '{TEST_COURSE_NAME}' deleted successfully.") in session["_flashes"]


@pytest.mark.parametrize("confirmation", [None, "", "wrong", TEST_COURSE_NAME.upper(), f" {TEST_COURSE_NAME}"])
def test_delete_course_requires_exact_name(
    app: Flask, course_admin_client: FlaskClient, confirmation: str | None
) -> None:
    form = _course_delete_form(course_admin_client)
    data = {"csrf_token": form.find("input", {"name": "csrf_token"})["value"]}
    if confirmation is not None:
        data["confirmation_name"] = confirmation
    with patch.object(app.storage_api, "delete_course", create=True) as delete:
        response = course_admin_client.post(form["action"], data=data)
    delete.assert_not_called()
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert "Course name does not match" in response.json["error"]


def test_delete_populated_course_shows_error(app: Flask, course_admin_client: FlaskClient) -> None:
    form = _course_delete_form(course_admin_client)
    message = "Cannot delete this course because users are already registered."
    with patch.object(
        app.storage_api, "delete_course", create=True, side_effect=CourseNotEmptyError(message)
    ) as delete:
        response = course_admin_client.post(
            form["action"],
            data={
                "csrf_token": form.find("input", {"name": "csrf_token"})["value"],
                "confirmation_name": TEST_COURSE_NAME,
            },
        )
    delete.assert_called_once_with(TEST_COURSE_NAME)
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json == {"error": message}
    with course_admin_client.session_transaction() as session:
        assert not session.get("_flashes")


def test_delete_course_requires_admin(app: Flask, course_admin_client: FlaskClient) -> None:
    form = _course_delete_form(course_admin_client)
    app.storage_api.course_admin = False
    with patch.object(app.storage_api, "delete_course", create=True) as delete:
        response = course_admin_client.post(
            form["action"],
            data={
                "csrf_token": form.find("input", {"name": "csrf_token"})["value"],
                "confirmation_name": TEST_COURSE_NAME,
            },
        )
    delete.assert_not_called()
    assert response.status_code == HTTPStatus.FORBIDDEN
    assert (
        course_admin_client.get(f"/instance_admin/courses/{TEST_COURSE_NAME}/edit").status_code == HTTPStatus.FORBIDDEN
    )


@pytest.mark.parametrize("csrf_token", [None, "invalid"])
def test_delete_course_requires_csrf(app: Flask, course_admin_client: FlaskClient, csrf_token: str | None) -> None:
    with patch.object(app.storage_api, "delete_course", create=True) as delete:
        response = course_admin_client.post(
            f"/instance_admin/courses/{TEST_COURSE_NAME}/delete",
            data={"confirmation_name": TEST_COURSE_NAME, "csrf_token": csrf_token},
        )
    delete.assert_not_called()
    assert response.status_code == HTTPStatus.BAD_REQUEST


def test_delete_course_is_post_only(app: Flask, course_admin_client: FlaskClient) -> None:
    with patch.object(app.storage_api, "delete_course", create=True) as delete:
        response = course_admin_client.get(f"/instance_admin/courses/{TEST_COURSE_NAME}/delete")
    delete.assert_not_called()
    assert response.status_code == HTTPStatus.METHOD_NOT_ALLOWED


@pytest.mark.parametrize("can_edit", [True, False])
@pytest.mark.parametrize("invalid_secret", [True, False])
def test_enrollment_edit_link_permissions(
    app: Flask, mock_gitlab_oauth: object, can_edit: bool, invalid_secret: bool
) -> None:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    app.storage_api.course_admin = can_edit
    app.storage_api.get_course(TEST_COURSE_NAME).token = TEST_TOKEN
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "check_user_on_course", return_value=False),
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/create_project")
        if invalid_secret:
            csrf_token = BeautifulSoup(response.data, "html.parser").find("input", {"name": "csrf_token"})["value"]
            response = client.post(
                f"/{TEST_COURSE_NAME}/create_project",
                data={"csrf_token": csrf_token, "secret": "invalid-secret"},
            )
            assert b"Invalid secret" in response.data

        assert response.status_code == HTTPStatus.OK
        soup = BeautifulSoup(response.data, "html.parser")
        edit_link = soup.find("a", href=f"/instance_admin/courses/{TEST_COURSE_NAME}/edit")
        assert (edit_link is not None) == can_edit
        if can_edit:
            assert edit_link.get_text(strip=True) == "Back to editing course"


@pytest.mark.parametrize("admin_secret", [False, True])
def test_enrollment_grants_course_admin_only_for_the_admin_secret(
    app: Any, mock_course: Any, mock_gitlab_oauth: Any, admin_secret: bool
) -> None:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    mock_course.token = TEST_TOKEN
    with app.test_client() as client, patch.object(app.storage_api, "check_user_on_course", return_value=False):
        set_session(client, build_test_session(include_manytask=True))
        enrollment = client.get(f"/{TEST_COURSE_NAME}/create_project")
        csrf_token = BeautifulSoup(enrollment.data, "html.parser").find("input", {"name": "csrf_token"})["value"]
        response = client.post(
            f"/{TEST_COURSE_NAME}/create_project",
            data={
                "csrf_token": csrf_token,
                "secret": mock_course.token if admin_secret else mock_course.registration_secret,
            },
        )

    assert response.status_code == HTTPStatus.FOUND
    assert app.storage_api.course_admin is admin_secret


@pytest.mark.parametrize("closed_status", [CourseStatus.FINISHED, CourseStatus.HIDDEN])
def test_course_registration_closes_for_new_members(
    app: Flask, mock_course: Any, mock_gitlab_oauth: object, closed_status: CourseStatus
) -> None:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    mock_course.token = TEST_TOKEN
    registration_url = f"/{TEST_COURSE_NAME}/create_project"
    with (
        app.test_client() as client,
        patch.object(app.storage_api, "check_user_on_course", return_value=False),
        patch.object(app.storage_api, "sync_user_on_course") as sync_membership,
        patch.object(app.rms_api, "create_project") as create_repo,
    ):
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(registration_url)
        assert response.status_code == HTTPStatus.OK
        csrf_token = BeautifulSoup(response.data, "html.parser").find("input", {"name": "csrf_token"})["value"]
        mock_course.status = closed_status

        closed_page = client.get(registration_url, follow_redirects=True)
        assert b"Registration is closed for this course." in closed_page.data
        assert b"Join course" not in closed_page.data

        for secret in (mock_course.registration_secret, mock_course.token):
            response = client.post(registration_url, data={"csrf_token": csrf_token, "secret": secret})
            assert response.status_code == HTTPStatus.FOUND
            assert response.location == "/"

    create_repo.assert_not_called()
    sync_membership.assert_not_called()


def test_create_project_renders_error_instead_of_500_when_rms_fails(app, mock_course, mock_gitlab_oauth):
    """Regression: a failing RMS must not blow up the enrollment form with a 500.

    ``create_project`` used to catch only ``gitlab.GitlabError``. Every RMS backend raises
    ``RmsApiException`` instead, so on SourceCraft any backend failure (exhausted cloud quota,
    taken slug, API outage) escaped the handler and Flask returned a bare 500. Students saw a
    broken page with no idea whether it was their fault.
    """
    CSRFProtect(app)
    mock_course.token = TEST_TOKEN
    with app.test_request_context():
        with (
            app.test_client() as client,
            patch.object(app.storage_api, "check_user_on_course", return_value=False),
            patch.object(
                app.rms_api,
                "create_project",
                side_effect=RmsApiException("Failed to create repo: {'error_code': 'ResourceExhausted'}"),
            ),
        ):
            set_session(client, build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth

            response = client.get(f"/{TEST_COURSE_NAME}/create_project")
            soup = BeautifulSoup(response.data, "html.parser")
            csrf_token = soup.find("input", {"name": "csrf_token"})["value"]

            response = client.post(
                f"/{TEST_COURSE_NAME}/create_project",
                data={"csrf_token": csrf_token, "secret": mock_course.registration_secret},
            )

            assert response.status_code == HTTPStatus.OK
            body = response.data.decode()
            # The user stays on the enrollment form, not on the signup page.
            assert "Secret Code" in body
            # Backend-internal detail is logged, not shown.
            assert "ResourceExhausted" not in body
            assert "course staff" in body


def test_create_project_still_reports_gitlab_errors(app, mock_course, mock_gitlab_oauth):
    """The GitLab path keeps surfacing its own message, now on the create_project page."""
    CSRFProtect(app)
    mock_course.token = TEST_TOKEN
    with app.test_request_context():
        with (
            app.test_client() as client,
            patch.object(app.storage_api, "check_user_on_course", return_value=False),
            patch.object(
                app.rms_api,
                "create_project",
                side_effect=gitlab.GitlabError("boom", response_code=403),
            ),
        ):
            set_session(client, build_test_session(include_manytask=True))
            app.oauth = mock_gitlab_oauth

            response = client.get(f"/{TEST_COURSE_NAME}/create_project")
            soup = BeautifulSoup(response.data, "html.parser")
            csrf_token = soup.find("input", {"name": "csrf_token"})["value"]

            response = client.post(
                f"/{TEST_COURSE_NAME}/create_project",
                data={"csrf_token": csrf_token, "secret": mock_course.registration_secret},
            )

            assert response.status_code == HTTPStatus.OK
            body = response.data.decode()
            assert "boom" in body
            assert "Secret Code" in body


@pytest.mark.parametrize("page", ["", "database", "create_project"])
def test_enrolled_user_without_repo_access_is_sent_to_recovery(app, mock_gitlab_oauth, page: str) -> None:
    app.oauth = mock_gitlab_oauth
    with app.test_client() as client, patch.object(app.rms_api, "check_user_has_repo_access", return_value=False):
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/{page}")
    assert response.status_code == HTTPStatus.FOUND
    assert response.location == f"/{TEST_COURSE_NAME}/recover_project"


def test_recovery_repairs_access_to_an_existing_repository(app, mock_gitlab_oauth) -> None:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    project_path = f"{TEST_STUDENTS_GROUP}/{TEST_USERNAME}"
    original_project = app.rms_api.projects[project_path]
    with (
        app.test_client() as client,
        patch.object(app.rms_api, "check_user_has_repo_access", return_value=False),
        patch.object(app.rms_api, "create_project", wraps=app.rms_api.create_project) as create_repo,
        patch.object(app.storage_api, "sync_user_on_course") as sync_membership,
    ):
        set_session(client, build_test_session(include_manytask=True))
        recovery = client.get(f"/{TEST_COURSE_NAME}/recover_project")
        assert b"Restore repository access" in recovery.data
        assert b"lost or deleted" not in recovery.data
        assert create_repo.call_count == 0
        csrf_token = BeautifulSoup(recovery.data, "html.parser").find("input", {"name": "csrf_token"})["value"]
        response = client.post(f"/{TEST_COURSE_NAME}/recover_project", data={"csrf_token": csrf_token})
    assert response.status_code == HTTPStatus.FOUND
    create_repo.assert_called_once()
    sync_membership.assert_not_called()
    assert app.rms_api.projects[project_path] is original_project


def test_failed_enrollment_can_retry_existing_repository_before_membership_is_saved(
    app, mock_course, mock_gitlab_oauth
) -> None:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    mock_course.token = TEST_TOKEN
    project_path = f"{TEST_STUDENTS_GROUP}/{TEST_USERNAME}"
    original_project = app.rms_api.projects[project_path]
    enrolled = False

    def save_membership(*args: Any) -> None:
        nonlocal enrolled
        enrolled = True

    with (
        app.test_client() as client,
        patch.object(app.storage_api, "check_user_on_course", side_effect=lambda *args: enrolled),
        patch.object(app.storage_api, "sync_user_on_course", side_effect=save_membership) as sync_membership,
    ):
        set_session(client, build_test_session(include_manytask=True))
        enrollment = client.get(f"/{TEST_COURSE_NAME}/create_project")
        csrf_token = BeautifulSoup(enrollment.data, "html.parser").find("input", {"name": "csrf_token"})["value"]
        payload = {"csrf_token": csrf_token, "secret": mock_course.registration_secret}
        with patch.object(app.rms_api, "create_project", side_effect=RmsApiException("role grant failed")):
            first = client.post(f"/{TEST_COURSE_NAME}/create_project", data=payload)
        assert first.status_code == HTTPStatus.OK
        assert b"course staff" in first.data
        assert not enrolled
        sync_membership.assert_not_called()
        second = client.post(f"/{TEST_COURSE_NAME}/create_project", data=payload)
    assert second.status_code == HTTPStatus.FOUND
    sync_membership.assert_called_once_with(TEST_COURSE_NAME, TEST_USERNAME, False)
    assert enrolled
    assert app.rms_api.projects[project_path] is original_project


def test_sourcecraft_pending_invitation_still_shows_course_instructions(app, mock_gitlab_oauth) -> None:
    CSRFProtect(app)
    app.oauth = mock_gitlab_oauth
    app.app_config.rms = "sourcecraft"
    with app.test_client() as client, patch.object(app.rms_api, "check_user_has_repo_access", return_value=False):
        set_session(client, build_test_session(include_manytask=True))
        response = client.get(f"/{TEST_COURSE_NAME}/")
    assert response.status_code == HTTPStatus.OK
    assert b"SourceCraft" in response.data
    assert b"invitation" in response.data


def test_course_ci_settings_show_course_values_and_secret_locations(app, mock_gitlab_oauth) -> None:
    course = app.storage_api.get_course(TEST_COURSE_NAME)
    course.token = "sample-secret-course-token"
    soup = _get_edit_course_page(app, mock_gitlab_oauth)
    settings = soup.find(id="course-ci-settings")
    assert settings is not None
    content = settings.get_text()
    assert course.gitlab_course_public_repo in content
    assert course.gitlab_course_students_group in content
    assert f"/api/{TEST_COURSE_NAME}/update_config" in content
    assert f"/api/{TEST_COURSE_NAME}/report" in content
    assert "MANYTASK_TOKEN" in content
    assert course.token not in content
    assert settings.find("dt", string="Runner") is None
    registry = settings.find("dt", string="Container registry").find_next_sibling("dd")
    registry_terms = {code.get_text() for code in registry.find_all("code")}
    assert {"$CI_REGISTRY_IMAGE", "<gitlab-host>:5050", course.gitlab_course_group} <= registry_terms
    assert {"read_registry", "write_registry", "DOCKER_AUTH_CONFIG"} <= registry_terms
    assert {"REGISTRY", "REGISTRY_USERNAME", "REGISTRY_PASSWORD", "TESTENV_IMAGE"} <= registry_terms


def test_course_ci_settings_include_sourcecraft_organization(app, mock_gitlab_oauth) -> None:
    app.app_config.rms = "sourcecraft"
    app.app_config.sourcecraft_url = "https://sourcecraft.example"
    app.app_config.sourcecraft_org_slug = "teaching-org"
    course = app.storage_api.get_course(TEST_COURSE_NAME)
    soup = _get_edit_course_page(app, mock_gitlab_oauth)
    settings = soup.find(id="course-ci-settings")
    assert settings is not None
    assert f"https://sourcecraft.example/teaching-org/{course.gitlab_course_public_repo}" in settings.get_text()
