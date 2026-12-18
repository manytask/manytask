from typing import Any
from unittest.mock import MagicMock, call

import pytest
from flask import Flask, session

from manytask.abstract import CourseAccessUser, CourseListEntry
from manytask.course import CourseStatus
from manytask.utils.flask import can_edit_course, check_if_current_user_is_instance_admin, get_courses, has_role
from tests.constants import TEST_COURSE_NAME, TEST_USERNAME


@pytest.fixture
def app():
    """Minimal Flask app with a storage_api mock sufficient for has_role."""
    app = Flask(__name__)
    app.config["DEBUG"] = False
    app.secret_key = "test_key"

    storage_api = MagicMock()
    storage_api.check_if_instance_admin.return_value = False
    storage_api.check_if_course_admin.return_value = False
    storage_api.get_course_access_users.return_value = []
    app.storage_api = storage_api

    return app


def test_check_if_current_user_is_instance_admin_anonymous(app):
    """An anonymous request (no 'manytask' key in session) must not raise and must be denied."""
    with app.test_request_context():
        assert check_if_current_user_is_instance_admin(app) is False

    app.storage_api.check_if_instance_admin.assert_not_called()


@pytest.mark.parametrize(
    "is_instance_admin,course_name,expected",
    [
        # Regression: instance admin on a route without course_name (e.g.
        # /instance_admin/panel) must still receive the instance_admin role.
        (True, None, True),
        # Instance admin on a course-scoped route keeps all applicable roles.
        (True, TEST_COURSE_NAME, True),
        # Non-admin without course context has no roles (unchanged behavior).
        (False, None, False),
    ],
    ids=[
        "instance_admin_without_course",
        "instance_admin_with_course",
        "non_admin_without_course",
    ],
)
def test_has_role_instance_admin_visibility(app, is_instance_admin, course_name, expected):
    app.storage_api.check_if_instance_admin.return_value = is_instance_admin
    if is_instance_admin:
        app.storage_api.get_course_access_users.return_value = [
            CourseAccessUser(TEST_USERNAME, "Test", "User", ["instance_admin"])
        ]

    with app.test_request_context():
        assert has_role(TEST_USERNAME, "instance_admin", app, course_name=course_name) is expected


def test_has_role_student_with_course(app):
    assert has_role(TEST_USERNAME, "student", app, course_name=TEST_COURSE_NAME)


def test_has_role_uses_requested_user_access(app):
    app.storage_api.get_course_access_users.return_value = [
        CourseAccessUser("other", "Other", "User", ["namespace_admin"]),
        CourseAccessUser(TEST_USERNAME, "Test", "User", ["course_admin"]),
    ]

    with app.test_request_context():
        assert has_role(TEST_USERNAME, ["instance_admin", "course_admin"], app, course_name=TEST_COURSE_NAME)
        assert not has_role(TEST_USERNAME, "namespace_admin", app, course_name=TEST_COURSE_NAME)


def test_has_role_checks_namespace_admin_for_requested_namespace(app):
    app.storage_api.get_namespace_by_id.side_effect = [
        (object(), "namespace_admin"),
        (object(), "program_manager"),
    ]

    assert has_role(TEST_USERNAME, "namespace_admin", app, namespace_id=1)
    assert not has_role(TEST_USERNAME, "namespace_admin", app, namespace_id=2)


@pytest.mark.parametrize(
    "debug,is_instance_admin,is_course_admin,namespace_id,namespace_role,expected",
    [
        # Debug mode always grants edit access.
        (True, False, False, None, None, True),
        # Instance admin can edit any course.
        (False, True, False, None, None, True),
        (False, True, False, 5, None, True),
        # Direct course admins need no namespace membership.
        (False, False, True, None, None, True),
        (False, False, True, 5, None, True),
        # Namespace admin of the course's namespace can edit.
        (False, False, False, 5, "namespace_admin", True),
        # A non-admin role in the namespace (e.g. program manager) cannot edit.
        (False, False, False, 5, "program_manager", False),
        # No role resolved in the namespace cannot edit.
        (False, False, False, 5, None, False),
        # Namespace admin access only applies to courses in a namespace.
        (False, False, False, None, "namespace_admin", False),
    ],
    ids=[
        "debug_always_true",
        "instance_admin_no_namespace",
        "instance_admin_with_namespace",
        "course_admin_no_namespace",
        "course_admin_without_namespace_access",
        "namespace_admin",
        "non_admin_namespace_role",
        "no_namespace_role",
        "no_namespace_id",
    ],
)
def test_can_edit_course(
    debug: bool,
    is_instance_admin: bool,
    is_course_admin: bool,
    namespace_id: int | None,
    namespace_role: str | None,
    expected: bool,
) -> None:
    app = MagicMock()
    app.debug = debug

    assert (
        can_edit_course(
            app,
            is_instance_admin=is_instance_admin,
            is_course_admin=is_course_admin,
            namespace_id=namespace_id,
            namespace_role=namespace_role,
        )
        is expected
    )


@pytest.mark.parametrize("instance_admin", [False, True])
def test_get_courses_uses_only_list_entries(app: Any, monkeypatch: pytest.MonkeyPatch, instance_admin: bool) -> None:
    monkeypatch.setattr("manytask.utils.flask.url_for", lambda endpoint, **kw: f"/{endpoint}")
    app.storage_api.check_if_instance_admin.return_value = instance_admin
    app.storage_api.get_visible_courses.return_value = [
        CourseListEntry("editable", CourseStatus.IN_PROGRESS, 5, "ns-5", namespace_role="namespace_admin"),
        CourseListEntry("readonly", CourseStatus.IN_PROGRESS, 7, "ns-7", namespace_role="program_manager"),
        CourseListEntry("no_namespace", CourseStatus.IN_PROGRESS, None, None),
        CourseListEntry("managed", CourseStatus.IN_PROGRESS, 7, "ns-7", True, "program_manager"),
        CourseListEntry("hidden", CourseStatus.HIDDEN, None, None, True),
    ]

    with app.test_request_context():
        session["manytask"] = {"username": TEST_USERNAME}
        result = get_courses(app)

    assert app.storage_api.method_calls == [
        call.check_if_instance_admin(TEST_USERNAME),
        call.get_visible_courses(TEST_USERNAME, is_instance_admin=instance_admin),
    ]
    by_name = {c["name"]: c for c in result}
    assert by_name["managed"]["can_edit"] is True
    assert by_name["hidden"]["can_edit"] is True
    assert by_name["editable"]["can_edit"] is True
    assert by_name["editable"]["namespace_slug"] == "ns-5"
    assert by_name["editable"]["namespace_url"] == "/instance_admin.namespace_panel"
    assert by_name["editable"]["edit_url"] == "/instance_admin.edit_course"
    assert by_name["readonly"]["can_edit"] is instance_admin
    assert by_name["readonly"]["namespace_slug"] == "ns-7"
    expected_url = "/instance_admin.namespace_panel" if instance_admin else ""
    assert by_name["readonly"]["namespace_url"] == by_name["managed"]["namespace_url"] == expected_url
    assert by_name["no_namespace"]["can_edit"] is instance_admin
    assert by_name["no_namespace"]["namespace_slug"] == ""
    assert by_name["no_namespace"]["namespace_url"] == ""
