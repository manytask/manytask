import json
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
import yaml
from alembic import command
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from flask import Response
from flask import session as flask_session
from psycopg2.errors import DuplicateColumn, DuplicateTable, UndefinedTable, UniqueViolation
from sqlalchemy import Engine, event, inspect
from sqlalchemy.exc import DataError, IntegrityError, NoResultFound, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from manytask.abstract import StudentCourseScores, SubmissionReport, TaskScore
from manytask.api import bp as api_bp
from manytask.config import (
    ManytaskConfig,
    ManytaskDeadlinesConfig,
    ManytaskFinalGradeConfig,
    ManytaskGroupConfig,
    ManytaskRmsConfig,
    ManytaskUiConfig,
    ProtectedBranchConfig,
)
from manytask.course import Course as ManytaskCourse
from manytask.course import CourseConfig, CourseStatus, ManytaskDeadlinesType, ProtectedBranchSettings
from manytask.database import (
    CourseNotEmptyError,
    DataBaseApi,
    DatabaseConfig,
    TaskDisabledError,
    UserIdentityConflictError,
)
from manytask.mock_rms import MockRmsApi
from manytask.models import (
    ComplexFormula,
    Course,
    Deadline,
    Grade,
    Namespace,
    PrimaryFormula,
    Submission,
    Task,
    TaskGroup,
    User,
    UserOnCourse,
    UserOnNamespace,
    UserOnNamespaceRole,
)
from manytask.submission_contract import ProviderPush, RunRegistration, SubmissionConflict
from manytask.utils.flask import get_courses
from manytask.verdict import SubmissionVerdict
from manytask.web import course_bp, instance_admin_bp
from tests.constants import (
    BONUS_GROUP,
    BONUS_SCORE,
    DEADLINES_CONFIG_FILES,
    FIRST_COURSE_EXPECTED_MAX_SCORE_STARTED,
    FIRST_COURSE_EXPECTED_STATS_KEYS,
    FIRST_COURSE_NAME,
    FIXED_CURRENT_TIME,
    GRADE_AFTER_DOWNGRADE_IN_PROGRESS,
    GRADE_BEFORE_DOWNGRADE,
    GRADE_CONFIG_FILES,
    GRADE_FROZEN_VALUE,
    SECOND_COURSE_EXPECTED_MAX_SCORE_STARTED,
    SECOND_COURSE_EXPECTED_STATS_KEYS,
    SECOND_COURSE_NAME,
    TEST_AUTH_ID,
    TEST_AUTH_ID_1,
    TEST_AUTH_ID_2,
    TEST_FIRST_NAME,
    TEST_FIRST_NAME_1,
    TEST_FIRST_NAME_2,
    TEST_LAST_NAME,
    TEST_LAST_NAME_1,
    TEST_LAST_NAME_2,
    TEST_RMS_ID,
    TEST_RMS_ID_1,
    TEST_RMS_ID_2,
    TEST_USERNAME,
    TEST_USERNAME_1,
    TEST_USERNAME_2,
    USER_EXPECTED,
)
from tests.helpers import make_flask_app, register_rms_user


class TestException(Exception):
    pass


def _make_full_name(first_name: str, last_name: str) -> str:
    return f"{first_name} {last_name}"


def _load_yaml(path: str) -> dict:
    with open(path, "r") as f:
        return yaml.load(f, Loader=yaml.SafeLoader)


@pytest.fixture(autouse=True)
def mock_current_time():
    with patch("manytask.database.DataBaseApi.get_now_with_timezone") as mock:
        mock.return_value = FIXED_CURRENT_TIME
        yield mock


def db_config(db_url):
    return DatabaseConfig(
        database_url=db_url,
        instance_admin_username="instance_admin",
        apply_migrations=True,
    )


@pytest.fixture
def db_api(tables, postgres_container, session):
    config = db_config(postgres_container.get_connection_url())
    config.session_factory = lambda: session
    return DataBaseApi(config)


@pytest.fixture
def first_course_grade_config():
    grade_config_data = _load_yaml(GRADE_CONFIG_FILES[0])

    return ManytaskFinalGradeConfig(**grade_config_data["grades"])


@pytest.fixture
def first_course_grade_config_with_changed_numbers():
    grade_config_data = _load_yaml(GRADE_CONFIG_FILES[0])

    grade_config_data_changed_numbers = dict()
    grade_config_data_changed_numbers["grades"] = dict()
    for key, value in grade_config_data["grades"]["grades"].items():
        grade_config_data_changed_numbers["grades"][key + 2] = value.copy()

    return ManytaskFinalGradeConfig(**grade_config_data_changed_numbers)


@pytest.fixture
def second_course_grade_config():
    grade_config_data = _load_yaml(GRADE_CONFIG_FILES[1])

    return ManytaskFinalGradeConfig(**grade_config_data["grades"])


@pytest.fixture
def second_course_grade_config_with_additional_grade():
    grade_config_data = _load_yaml(GRADE_CONFIG_FILES[1])

    grade_config_data["grades"]["grades"][3] = [
        {
            "percent": 50,
            "large_count": 1,
        },
    ]

    return ManytaskFinalGradeConfig(**grade_config_data["grades"])


@pytest.fixture
def first_course_config():
    return CourseConfig(
        course_name=FIRST_COURSE_NAME,
        namespace_id=None,
        gitlab_course_group="test_course_group",
        gitlab_course_public_repo="test_course_public_repo",
        gitlab_course_students_group="test_course_students_group",
        gitlab_default_branch="test_default_branch",
        registration_secret="secret",
        token="test_token",
        show_allscores=True,
        status=CourseStatus.CREATED,
        task_url_template="https://gitlab.test.com/test/$GROUP_NAME/$TASK_NAME",
        links={"TG Channel": "https://t.me/joinchat/", "TG Chat": "https://t.me/joinchat/"},
        deadlines_type=ManytaskDeadlinesType.HARD,
    )


@pytest.fixture
def edited_first_course_config(first_course_config):
    edited_config = first_course_config
    edited_config.gitlab_course_group = "test_course_group2"
    edited_config.gitlab_course_public_repo = "test_course_public_repo2"
    edited_config.gitlab_course_students_group = "test_course_students_group2"
    edited_config.gitlab_default_branch = "test_default_branch2"
    edited_config.registration_secret = "secret2"
    edited_config.token = "test_token"
    edited_config.show_allscores = False
    edited_config.status = CourseStatus.IN_PROGRESS

    return edited_config


@pytest.fixture
def first_course_updated_ui_config():
    return ManytaskUiConfig(
        task_url_template=UPDATED_TASK_URL_TEMPLATE,
        links=UPDATED_LINKS,
    )


@pytest.fixture
def second_course_config():
    return CourseConfig(
        course_name=SECOND_COURSE_NAME,
        namespace_id=None,
        gitlab_course_group="test_course_group",
        gitlab_course_public_repo="test_course_public_repo",
        gitlab_course_students_group="test_course_students_group",
        gitlab_default_branch="test_default_branch",
        registration_secret="secret",
        token="another_test_token",
        show_allscores=True,
        status=CourseStatus.CREATED,
        task_url_template="https://gitlab.test.com/another_test/$GROUP_NAME/$TASK_NAME",
        links={"TG Chat": "https://t.me/joinchat2/"},
        deadlines_type=ManytaskDeadlinesType.HARD,
    )


@pytest.fixture
def edited_second_course_config(second_course_config):
    edited_config = second_course_config
    edited_config.status = CourseStatus.IN_PROGRESS

    return edited_config


@pytest.fixture
def first_course_deadlines_config():
    deadlines_config_data = _load_yaml(DEADLINES_CONFIG_FILES[0])
    return ManytaskDeadlinesConfig(**deadlines_config_data["deadlines"])


@pytest.fixture
def second_course_deadlines_config():
    deadlines_config_data = _load_yaml(DEADLINES_CONFIG_FILES[1])
    return ManytaskDeadlinesConfig(**deadlines_config_data["deadlines"])


@pytest.fixture
def first_course_deadlines_config_with_changed_task_name():
    deadlines_config_data = _load_yaml(DEADLINES_CONFIG_FILES[0])

    # change task name: task_0_0 -> task_0_0_changed
    deadlines_config_data["deadlines"]["schedule"][0]["tasks"][0]["task"] += "_changed"

    return ManytaskDeadlinesConfig(**deadlines_config_data["deadlines"])


@pytest.fixture
def first_course_deadlines_config_with_changed_order_of_groups():
    deadlines_config_data = _load_yaml(DEADLINES_CONFIG_FILES[0])

    # reverse order of the groups
    deadlines_config_data["deadlines"]["schedule"] = list(reversed(deadlines_config_data["deadlines"]["schedule"]))

    return ManytaskDeadlinesConfig(**deadlines_config_data["deadlines"])


@pytest.fixture
def first_course_deadlines_config_with_changed_order_of_tasks():
    deadlines_config_data = _load_yaml(DEADLINES_CONFIG_FILES[0])

    # reverse order of the tasks of the first group
    deadlines_config_data["deadlines"]["schedule"][0]["tasks"] = list(
        reversed(deadlines_config_data["deadlines"]["schedule"][0]["tasks"])
    )

    return ManytaskDeadlinesConfig(**deadlines_config_data["deadlines"])


def update_course(
    db_api: DataBaseApi,
    course_name: str,
    ui_config: ManytaskUiConfig,
    deadlines_config: ManytaskDeadlinesConfig,
    final_grade_config: ManytaskFinalGradeConfig | None = None,
    rms_config: ManytaskRmsConfig | None = None,
) -> None:
    """Update created course"""
    config = ManytaskConfig(
        version=1, ui=ui_config, deadlines=deadlines_config, grades=final_grade_config, rms=rms_config
    )

    db_api.update_course(course_name=course_name, config=config)


def create_course(
    db_api: DataBaseApi,
    course_config: CourseConfig,
    deadlines_config: ManytaskDeadlinesConfig,
    final_grade_config: ManytaskFinalGradeConfig | None = None,
) -> None:
    """Create and update course"""
    db_api.create_course(settings_config=course_config)

    update_course(
        db_api,
        course_config.course_name,
        ManytaskUiConfig(
            task_url_template=course_config.task_url_template,
            links=course_config.links,
        ),
        deadlines_config,
        final_grade_config,
    )


def edit_course(db_api: DataBaseApi, course_config: CourseConfig) -> None:
    db_api.edit_course(settings_config=course_config)


@pytest.fixture
def db_api_with_initialized_first_course(
    db_api, first_course_config, first_course_deadlines_config, first_course_grade_config
):
    create_course(db_api, first_course_config, first_course_deadlines_config, first_course_grade_config)
    return db_api


@pytest.fixture
def db_api_with_two_initialized_courses(
    db_api,
    first_course_config,
    first_course_deadlines_config,
    first_course_grade_config,
    second_course_config,
    second_course_deadlines_config,
    second_course_grade_config,
):
    create_course(db_api, first_course_config, first_course_deadlines_config, first_course_grade_config)
    create_course(db_api, second_course_config, second_course_deadlines_config, second_course_grade_config)
    return db_api


def update_func(add: int):
    def _update_func(_, score):
        return score + add

    return _update_func


@dataclass
class QueryCount:
    value: int = 0


@contextmanager
def query_counter(engine):
    counter = QueryCount()

    def _increment(conn, cursor, statement, parameters, context, executemany):
        counter.value += 1

    event.listen(engine, "before_cursor_execute", _increment)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", _increment)


@dataclass
class TestStudent:
    username: str
    first_name: str
    last_name: str
    rms_id: str | int
    auth_id: int


STUDENT = TestStudent(TEST_USERNAME, TEST_FIRST_NAME, TEST_LAST_NAME, TEST_RMS_ID, TEST_AUTH_ID)
STUDENT_1 = TestStudent(TEST_USERNAME_1, TEST_FIRST_NAME_1, TEST_LAST_NAME_1, TEST_RMS_ID_1, TEST_AUTH_ID_1)
STUDENT_2 = TestStudent(TEST_USERNAME_2, TEST_FIRST_NAME_2, TEST_LAST_NAME_2, TEST_RMS_ID_2, TEST_AUTH_ID_2)

DEFAULT_LINKS = {"TG Channel": "https://t.me/joinchat/", "TG Chat": "https://t.me/joinchat/"}
UPDATED_LINKS = {"TG Channel": "https://t.me/joinchat_updated/", "TG Chat": "https://t.me/joinchat_updated/"}
UPDATED_TASK_URL_TEMPLATE = "https://gitlab.test.com/test_updated/$GROUP_NAME/$TASK_NAME"


def create_user(db_api: DataBaseApi, student: TestStudent = STUDENT):
    return db_api.update_or_create_user(
        student.username, student.first_name, student.last_name, student.rms_id, student.auth_id
    )


def make_user(student: TestStudent = STUDENT, **kwargs) -> User:
    return User(
        username=student.username,
        first_name=student.first_name,
        last_name=student.last_name,
        rms_id=student.rms_id,
        auth_id=student.auth_id,
        **kwargs,
    )


def add_user_on_course(
    session: Session,
    *,
    student: TestStudent = STUDENT,
    user_id: int = 2,
    course_id: int = 1,
    is_course_admin: bool,
) -> tuple[User, UserOnCourse]:
    user = make_user(student, id=user_id)
    user_on_course = UserOnCourse(user_id=user.id, course_id=course_id, is_course_admin=is_course_admin)
    session.add(user)
    session.add(user_on_course)
    session.commit()
    return user, user_on_course


def get_user_results(db_api: DataBaseApi, course_name: str, username: str):
    return (
        db_api.get_stats(course_name),
        db_api.get_all_scores_with_names(course_name),
        db_api.get_bonus_score(course_name, username),
        db_api.get_scores(course_name, username),
    )


def assert_empty_stats(
    db_api: DataBaseApi,
    course_name: str,
    expected_keys: set[str],
    expected_max_score: int,
) -> None:
    stats = db_api.get_stats(course_name)
    assert set(stats.keys()) == expected_keys
    assert all(v == 0 for v in stats.values())
    assert db_api.max_score_started(course_name) == expected_max_score


def assert_stats(stats: dict, expected_keys: set[str], nonzero: dict[str, float]) -> None:
    assert set(stats.keys()) == expected_keys
    for name, ratio in nonzero.items():
        assert stats[name] == ratio
    assert all(v == 0.0 for k, v in stats.items() if k not in nonzero)


def named_scores(scores: dict, student: TestStudent = STUDENT) -> StudentCourseScores:
    """Build the expected StudentCourseScores from a {task_name: (score, is_solved)} dict."""
    return StudentCourseScores(
        username=student.username,
        first_name=student.first_name,
        last_name=student.last_name,
        task_scores={
            task_name: TaskScore(score=score, is_solved=is_solved) for task_name, (score, is_solved) in scores.items()
        },
    )


def assert_counts(  # noqa: PLR0913
    session: Session,
    *,
    users: int | None = None,
    user_on_course: int | None = None,
    grades: int | None = None,
    courses: int | None = None,
) -> None:
    if users is not None:
        assert session.query(User).count() == users
    if user_on_course is not None:
        assert session.query(UserOnCourse).count() == user_on_course
    if grades is not None:
        assert session.query(Grade).count() == grades
    if courses is not None:
        assert session.query(Course).count() == courses


def assert_user_results(  # noqa: PLR0913
    db_api: DataBaseApi,
    course_name: str,
    username: str,
    expected_keys: set[str],
    nonzero_stats: dict[str, float],
    expected_all_scores: dict,
    expected_bonus: float,
    expected_scores: dict,
) -> None:
    stats, all_scores, bonus_score, scores = get_user_results(db_api, course_name, username)
    assert_stats(stats, expected_keys, nonzero_stats)
    assert all_scores == expected_all_scores
    assert bonus_score == expected_bonus
    assert scores == expected_scores


def assert_course(  # noqa: PLR0913
    course: Course,
    *,
    name: str = FIRST_COURSE_NAME,
    registration_secret: str = "secret",
    token: str = "test_token",
    show_allscores: bool = True,
    gitlab_course_group: str = "test_course_group",
    gitlab_course_public_repo: str = "test_course_public_repo",
    gitlab_course_students_group: str = "test_course_students_group",
    gitlab_default_branch: str = "test_default_branch",
    task_url_template: str = "https://gitlab.test.com/test/$GROUP_NAME/$TASK_NAME",
    links: dict | None = None,
    timezone: str,
    max_submissions: int | None,
    submission_penalty: float,
    status: CourseStatus | None = None,
) -> None:
    """
    Assert that a Course row matches the expected attributes.
    """
    expected = {
        "name": name,
        "registration_secret": registration_secret,
        "token": token,
        "show_allscores": show_allscores,
        "gitlab_course_group": gitlab_course_group,
        "gitlab_course_public_repo": gitlab_course_public_repo,
        "gitlab_course_students_group": gitlab_course_students_group,
        "gitlab_default_branch": gitlab_default_branch,
        "task_url_template": task_url_template,
        "links": DEFAULT_LINKS if links is None else links,
        "timezone": timezone,
        "max_submissions": max_submissions,
        "submission_penalty": submission_penalty,
    }
    assert {field: getattr(course, field) for field in expected} == expected
    # ``status=None`` only checks the value is set; otherwise require an exact match.
    assert course.status if status is None else course.status == status


def assert_tasks(
    session: Session,
    *,
    bonus_tasks: tuple[str, ...],
    large_tasks,
    special_tasks: tuple[str, ...],
    disabled_groups: tuple[str, ...],
    disabled_tasks: tuple[str, ...],
) -> None:
    tasks = session.query(Task).all()
    for task in tasks:
        if task.group.name == BONUS_GROUP:
            assert task.name == BONUS_SCORE
            continue

        # for convenience task score relates to its name (exception is group_0, it has multiplier "1")
        # for example for task_1_3 score is 10, task_3_0 score is 30
        score_multiplier = int(task.name.split("_")[1]) or 1

        actual = {
            "name": task.name,
            "group_name": task.group.name,
            "is_bonus": task.is_bonus,
            "is_large": task.is_large,
            "is_special": task.is_special,
            "group_enabled": task.group.enabled,
            "enabled": task.enabled,
            "score": task.score,
        }
        expected = {
            "name": task.name,
            "group_name": "group_" + task.name[len("task_")],
            "is_bonus": task.name in bonus_tasks,
            "is_large": task.name in large_tasks,
            "is_special": task.name in special_tasks,
            "group_enabled": task.group.name not in disabled_groups,
            "enabled": task.name not in disabled_tasks,
            "score": score_multiplier * 10,
        }
        assert actual == expected


def test_not_initialized_course(session, db_api, first_course_config):
    db_api.create_course(settings_config=first_course_config)
    course_name = first_course_config.course_name

    assert session.query(Course).count() == 1
    course = session.query(Course).one()

    assert_course(
        course,
        status=CourseStatus.CREATED,
        timezone="UTC",
        max_submissions=None,
        submission_penalty=0,
    )

    stats, all_scores, bonus_score, scores = get_user_results(db_api, course_name, "unknown_user")
    max_score_started = db_api.max_score_started(course_name)

    assert stats == {}
    assert all_scores == {}
    assert bonus_score == 0
    assert scores == {}
    assert max_score_started == 0


def test_initialized_course(db_api_with_initialized_first_course, session):  # noqa: PLR0915
    expected_task_groups = 7
    expected_tasks = 20
    bonus_tasks = ("task_0_2", "task_1_3")
    large_tasks = "task_5_0"
    special_tasks = ("task_1_1",)
    disabled_groups = ("group_4",)
    disabled_tasks = ("task_2_1",)
    grades_order = [5, 4, 3, 2]
    lowest_grade = 2
    grade_config_list_length = 2
    grade_config_lowest_percent = 50

    assert session.query(Course).count() == 1
    course = session.query(Course).one()

    assert_course(
        course,
        timezone="Europe/Berlin",
        max_submissions=10,
        submission_penalty=0.1,
    )

    assert_empty_stats(
        db_api_with_initialized_first_course,
        FIRST_COURSE_NAME,
        FIRST_COURSE_EXPECTED_STATS_KEYS,
        FIRST_COURSE_EXPECTED_MAX_SCORE_STARTED,
    )

    assert session.query(TaskGroup).count() == expected_task_groups
    assert session.query(Task).count() == expected_tasks

    assert_tasks(
        session,
        bonus_tasks=bonus_tasks,
        large_tasks=large_tasks,
        special_tasks=special_tasks,
        disabled_groups=disabled_groups,
        disabled_tasks=disabled_tasks,
    )

    final_grade_config = db_api_with_initialized_first_course.get_grades(FIRST_COURSE_NAME)
    assert final_grade_config.grades_order == grades_order

    for grade in final_grade_config.grades_order:
        if grade != lowest_grade:
            assert isinstance(final_grade_config.grades[grade], list)
            assert len(final_grade_config.grades[grade]) == grade_config_list_length
            assert isinstance(final_grade_config.grades[grade][0], dict)
            assert final_grade_config.grades[grade][0][Path("percent")] >= grade_config_lowest_percent
            assert final_grade_config.grades[grade][0][Path("large_count")] >= 1
        else:
            assert isinstance(final_grade_config.grades[grade], list)
            assert len(final_grade_config.grades[grade]) == 1
            assert isinstance(final_grade_config.grades[grade][0], dict)
            assert final_grade_config.grades[grade][0][Path("")] == 0


def test_updating_course(
    db_api,
    first_course_config,
    first_course_deadlines_config,
    second_course_deadlines_config,
    first_course_updated_ui_config,
    first_course_grade_config_with_changed_numbers,
    session,
):
    expected_task_groups = 9
    expected_tasks = 29
    bonus_tasks = ("task_0_2", "task_1_3", "task_6_0")
    large_tasks = ("task_5_0", "task_5_1")
    special_tasks = ("task_1_1", "task_6_0")
    disabled_groups = ("group_6",)
    disabled_tasks = ("task_2_2",)

    create_course(
        db_api, first_course_config, first_course_deadlines_config, first_course_grade_config_with_changed_numbers
    )
    update_course(
        db_api,
        FIRST_COURSE_NAME,
        first_course_updated_ui_config,
        second_course_deadlines_config,
        first_course_grade_config_with_changed_numbers,
    )

    assert session.query(Course).count() == 1
    course = session.query(Course).one()

    assert_course(
        course,
        task_url_template=UPDATED_TASK_URL_TEMPLATE,
        links=UPDATED_LINKS,
        timezone="Europe/Moscow",
        max_submissions=20,
        submission_penalty=0.2,
    )

    assert_empty_stats(
        db_api,
        FIRST_COURSE_NAME,
        SECOND_COURSE_EXPECTED_STATS_KEYS,
        SECOND_COURSE_EXPECTED_MAX_SCORE_STARTED,
    )

    assert session.query(TaskGroup).count() == expected_task_groups
    assert session.query(Task).count() == expected_tasks

    assert_tasks(
        session,
        bonus_tasks=bonus_tasks,
        large_tasks=large_tasks,
        special_tasks=special_tasks,
        disabled_groups=disabled_groups,
        disabled_tasks=disabled_tasks,
    )


def test_create_course_resolves_rms_defaults_and_sets_pending(db_api_with_initialized_first_course, session):
    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()

    assert course.ci_config_path == ".gitlab-ci.yml@test_course_public_repo"
    assert course.protected_branches == [
        {
            "name": "test_default_branch",
            "push_access_level": "developer",
            "merge_access_level": "developer",
            "allow_force_push": True,
        }
    ]
    assert course.rms_settings_pending is True


def test_update_course_unchanged_rms_keeps_pending_until_cleared(
    db_api_with_initialized_first_course, first_course_deadlines_config, session
):
    db_api_with_initialized_first_course.clear_rms_settings_pending(FIRST_COURSE_NAME)

    update_course(
        db_api_with_initialized_first_course,
        FIRST_COURSE_NAME,
        ManytaskUiConfig(task_url_template="https://example.com/$TASK_NAME", links={}),
        first_course_deadlines_config,
    )

    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    assert course.rms_settings_pending is False
    assert db_api_with_initialized_first_course.rms_settings_reconcile_needed(FIRST_COURSE_NAME) is False


def test_update_course_rms_change_sets_pending_again(
    db_api_with_initialized_first_course, first_course_deadlines_config, session
):
    db_api_with_initialized_first_course.clear_rms_settings_pending(FIRST_COURSE_NAME)

    update_course(
        db_api_with_initialized_first_course,
        FIRST_COURSE_NAME,
        ManytaskUiConfig(task_url_template="https://example.com/$TASK_NAME", links={}),
        first_course_deadlines_config,
        rms_config=ManytaskRmsConfig(ci_config_path=".gitlab-ci.yml@other/repo"),
    )

    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    assert course.ci_config_path == ".gitlab-ci.yml@other/repo"
    assert course.rms_settings_pending is True
    assert db_api_with_initialized_first_course.rms_settings_reconcile_needed(FIRST_COURSE_NAME) is True


def test_update_course_rms_still_pending_when_reapplied_unchanged(
    db_api_with_initialized_first_course, first_course_deadlines_config, session
):
    # rms_settings_pending is already True from course creation (NULL -> resolved defaults).
    update_course(
        db_api_with_initialized_first_course,
        FIRST_COURSE_NAME,
        ManytaskUiConfig(task_url_template="https://example.com/$TASK_NAME", links={}),
        first_course_deadlines_config,
    )

    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    assert course.rms_settings_pending is True


def test_update_course_protected_branches_order_insensitive_no_change(
    db_api_with_initialized_first_course, first_course_deadlines_config, session
):
    branches = [
        ProtectedBranchConfig(name="a", push_access_level="developer"),
        ProtectedBranchConfig(name="b", push_access_level="maintainer"),
    ]
    update_course(
        db_api_with_initialized_first_course,
        FIRST_COURSE_NAME,
        ManytaskUiConfig(task_url_template="https://example.com/$TASK_NAME", links={}),
        first_course_deadlines_config,
        rms_config=ManytaskRmsConfig(protected_branches=branches),
    )
    db_api_with_initialized_first_course.clear_rms_settings_pending(FIRST_COURSE_NAME)

    reordered_branches = [
        ProtectedBranchConfig(name="b", push_access_level="maintainer"),
        ProtectedBranchConfig(name="a", push_access_level="developer"),
    ]
    update_course(
        db_api_with_initialized_first_course,
        FIRST_COURSE_NAME,
        ManytaskUiConfig(task_url_template="https://example.com/$TASK_NAME", links={}),
        first_course_deadlines_config,
        rms_config=ManytaskRmsConfig(protected_branches=reordered_branches),
    )

    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    assert course.rms_settings_pending is False


def test_resync_with_changed_task_name(
    db_api,
    first_course_config,
    first_course_deadlines_config,
    first_course_deadlines_config_with_changed_task_name,
    first_course_updated_ui_config,
    first_course_grade_config,
    session,
):
    expected_task_groups = 7
    expected_tasks = 21
    disabled_tasks = ("task_0_0", "task_2_1")

    create_course(db_api, first_course_config, first_course_deadlines_config, first_course_grade_config)
    update_course(
        db_api,
        FIRST_COURSE_NAME,
        first_course_updated_ui_config,
        first_course_deadlines_config_with_changed_task_name,
        first_course_grade_config,
    )

    assert_empty_stats(
        db_api,
        FIRST_COURSE_NAME,
        FIRST_COURSE_EXPECTED_STATS_KEYS - {"task_0_0"} | {"task_0_0_changed"},
        FIRST_COURSE_EXPECTED_MAX_SCORE_STARTED,
    )

    assert session.query(TaskGroup).count() == expected_task_groups
    assert session.query(Task).count() == expected_tasks

    tasks = session.query(Task).all()
    for task in tasks:
        if task.group.name == BONUS_GROUP:
            assert task.name == BONUS_SCORE
        else:
            assert task.group.name == "group_" + task.name[len("task_")]

            assert task.enabled != (task.name in disabled_tasks)


def test_store_score(db_api_with_initialized_first_course, session):
    assert_counts(session, users=1, user_on_course=0)

    create_user(db_api_with_initialized_first_course)

    assert_counts(session, users=USER_EXPECTED, user_on_course=0)

    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    assert (
        db_api_with_initialized_first_course.store_score(
            FIRST_COURSE_NAME, TEST_USERNAME, "not_exist_task", update_func(1)
        )
        == 0
    )

    assert_counts(session, users=USER_EXPECTED, user_on_course=1)

    user = session.query(User).all()[-1]
    assert user.username == TEST_USERNAME

    user_on_course = session.query(UserOnCourse).one()
    assert user_on_course.user_id == user.id
    assert user_on_course.course.name == FIRST_COURSE_NAME

    assert session.query(Grade).count() == 0

    assert (
        db_api_with_initialized_first_course.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", update_func(1))
        == 1
    )

    assert_counts(session, users=USER_EXPECTED, user_on_course=1, grades=1)

    grade = session.query(Grade).one()
    assert grade.user_on_course_id == user_on_course.id
    assert grade.task.name == "task_0_0"
    assert grade.score == 1

    assert_user_results(
        db_api_with_initialized_first_course,
        FIRST_COURSE_NAME,
        TEST_USERNAME,
        FIRST_COURSE_EXPECTED_STATS_KEYS,
        {"task_0_0": 1.0},
        {TEST_USERNAME: named_scores({"task_0_0": (1, False)})},
        0,
        {"task_0_0": 1},
    )


@pytest.fixture
def submission_app(db_api_with_initialized_first_course: DataBaseApi, session: Session) -> Any:
    db_api = db_api_with_initialized_first_course
    create_user(db_api)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)
    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    course.status = CourseStatus.IN_PROGRESS
    session.commit()
    # Give API calls their own transactions while retaining this fixture's outer transaction.
    db_api._session_create = sessionmaker(bind=session.get_bind(), join_transaction_mode="create_savepoint")
    app = make_flask_app(api_bp)
    app.storage_api = db_api
    app.rms_api = MockRmsApi("https://gitlab.test.com")
    user = session.query(User).filter_by(username=TEST_USERNAME).one()
    register_rms_user(app, user)
    app.rms_api.users_by_username[user.username] = app.rms_api.users[user.rms_id]
    return app


def _post_submission(
    app: Any,
    *,
    verdict: str | None = "OK",
    score: str | None = None,
    task_name: str = "task_0_0",
    run_id: int | None = None,
) -> Response:
    course = app.storage_api.get_course(FIRST_COURSE_NAME)
    data = {
        "username": TEST_USERNAME,
        "task": task_name,
        "check_deadline": "False",
        "submit_time": "2026-11-15 10:20:30+0530",
    }
    if run_id is not None:
        data.update(contract_version="1", run_id=str(run_id))
    if verdict is not None:
        data["verdict"] = verdict
    if score is not None:
        data["score"] = score
    return app.test_client().post(
        f"/api/{FIRST_COURSE_NAME}/report",
        data=data,
        headers={"Authorization": f"Bearer {course.token}"},
    )


def test_report_keeps_every_attempt_and_default_verdict(submission_app: Any, session: Session) -> None:
    best_score = 90
    attempts = [("OK", "90"), ("FAIL", None), ("OK", "30"), ("FAIL", "unavailable"), (None, "50")]
    for verdict, score in attempts:
        response = _post_submission(submission_app, verdict=verdict, score=score)
        assert response.status_code == HTTPStatus.OK
        assert response.json["score"] == best_score
    session.expire_all()
    submissions = session.query(Submission).order_by(Submission.id).all()
    assert [submission.verdict for submission in submissions] == ["OK", "FAIL", "OK", "FAIL", "OK"]
    assert [submission.score for submission in submissions] == [90, None, 30, None, 50]
    assert [submission.applied_score for submission in submissions] == [90, None, 90, None, 90]
    assert len({submission.id for submission in submissions}) == len(attempts)
    for submission in submissions:
        assert submission.score_input is None
        assert submission.user_on_course.user.username == TEST_USERNAME
        assert submission.user_on_course.course.name == FIRST_COURSE_NAME
        assert submission.task.name == "task_0_0"
        assert submission.task.group.course_id == submission.user_on_course.course_id
        assert submission.submit_time == datetime(2026, 11, 15, 4, 50, 30, tzinfo=timezone.utc)
        assert submission.received_at.tzinfo is not None
    assert session.query(Grade).one().score == best_score


@pytest.mark.parametrize("old_score", [None, 80])
def test_failed_submission_preserves_grade_state(submission_app: Any, session: Session, old_score: int | None) -> None:
    db_api = submission_app.storage_api
    if old_score is not None:
        db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", lambda *_: old_score, is_solved=True)
    membership = session.query(UserOnCourse).one()
    membership.final_grade = 4
    membership.final_grade_override = 5
    session.commit()
    grade = session.query(Grade).one_or_none()
    previous = (grade.score, grade.is_solved, grade.last_submit_date) if grade else None
    response = _post_submission(submission_app, verdict="FAIL", score="0.0")
    assert response.status_code == HTTPStatus.OK
    assert response.json["score"] == (old_score or 0)
    session.expire_all()
    grade = session.query(Grade).one_or_none()
    assert ((grade.score, grade.is_solved, grade.last_submit_date) if grade else None) == previous
    membership = session.query(UserOnCourse).one()
    assert (membership.final_grade, membership.final_grade_override) == (4, 5)
    assert session.query(Submission).one().verdict == "FAIL"


@pytest.mark.parametrize("verdict", ["OK", "FAIL"])
def test_submission_requires_existing_enrollment(submission_app: Any, session: Session, verdict: str) -> None:
    session.delete(session.query(UserOnCourse).one())
    session.commit()
    response = _post_submission(submission_app, verdict=verdict, score="10")
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert b"Student is not enrolled in this course" in response.data
    assert session.query(UserOnCourse).count() == 0
    assert session.query(Submission).count() == 0
    assert session.query(Grade).count() == 0


@pytest.mark.parametrize("payload", [{"score": "invalid"}, {"task_name": "missing-task"}])
def test_invalid_report_does_not_create_history(submission_app: Any, session: Session, payload: dict[str, str]) -> None:
    response = _post_submission(submission_app, **payload)
    assert response.status_code in {HTTPStatus.BAD_REQUEST, HTTPStatus.NOT_FOUND}
    assert session.query(Submission).count() == 0
    assert session.query(Grade).count() == 0


def test_submission_and_score_rollback_together(submission_app: Any, session: Session) -> None:
    db_api = submission_app.storage_api
    old_score = 5
    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", lambda *_: old_score)
    report = SubmissionReport(submit_time=datetime.now(timezone.utc), score=2**63)
    # The score update itself is valid; the history insert overflows PostgreSQL's integer column.
    with pytest.raises(DataError):
        db_api.store_submission(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", report, lambda *_: 10)
    session.expire_all()
    assert session.query(Grade).one().score == old_score
    assert session.query(Submission).count() == 0


def test_submission_callback_failure_creates_neither_grade_nor_history(submission_app: Any, session: Session) -> None:
    def fail_update(_flags: str, _old_score: int) -> int:
        raise RuntimeError("Score update failed")

    with pytest.raises(RuntimeError, match="Score update failed"):
        submission_app.storage_api.store_submission(
            FIRST_COURSE_NAME,
            TEST_USERNAME,
            "task_0_0",
            SubmissionReport(submit_time=datetime.now(timezone.utc), score=10),
            fail_update,
        )
    assert session.query(Submission).count() == 0
    assert session.query(Grade).count() == 0


def test_submission_task_is_scoped_to_enrollment_course(
    db_api_with_two_initialized_courses: DataBaseApi,
    session: Session,
) -> None:
    db_api = db_api_with_two_initialized_courses
    create_user(db_api)
    report = SubmissionReport(submit_time=datetime.now(timezone.utc), verdict=SubmissionVerdict.FAIL)
    courses = {FIRST_COURSE_NAME, SECOND_COURSE_NAME}
    for course_name in courses:
        db_api.sync_user_on_course(course_name, TEST_USERNAME, False)
        db_api.store_submission(course_name, TEST_USERNAME, "task_0_0", report)
    submissions = session.query(Submission).all()
    assert len(submissions) == len(courses)
    assert submissions[0].task_id != submissions[1].task_id
    assert {submission.user_on_course.course.name for submission in submissions} == {
        FIRST_COURSE_NAME,
        SECOND_COURSE_NAME,
    }
    assert all(submission.task.group.course_id == submission.user_on_course.course_id for submission in submissions)


@pytest.mark.parametrize("parent", ["task", "membership"])
def test_submission_deletion_follows_its_parents(submission_app: Any, session: Session, parent: str) -> None:
    assert _post_submission(submission_app, verdict="FAIL").status_code == HTTPStatus.OK
    submission = session.query(Submission).one()
    session.delete(submission.task if parent == "task" else submission.user_on_course)
    session.commit()
    assert session.query(Submission).count() == 0


def test_submission_migration_preserves_existing_grades(submission_app: Any, session: Session) -> None:
    old_score = 42
    submission_app.storage_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", lambda *_: old_score)
    migration = import_module("manytask.migrations.versions.e4f5a6b7c8d9_add_submission_history")
    with Operations.context(MigrationContext.configure(session.connection())):
        migration.downgrade()
        assert not inspect(session.connection()).has_table("submissions")
        assert session.query(Grade).one().score == old_score
        migration.upgrade()
        assert inspect(session.connection()).has_table("submissions")
        assert session.query(Submission.id).count() == 0
        assert session.query(Grade).one().score == old_score


def test_store_score_solved_status(db_api_with_initialized_first_course, session) -> None:
    db_api = db_api_with_initialized_first_course
    create_user(db_api)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)
    task = session.query(Task).filter_by(name="task_0_0").one()
    task.min_score = 50
    task.is_large = True
    session.commit()

    # Automatic reports preserve earned completion; explicit edits may override it.
    updates = [
        (0, True, True),
        (50, None, True),
        (50, False, False),
        (50, None, False),
        (49, None, False),
        (50, None, True),
        (49, None, True),
    ]
    for score, is_solved, expected_solved in updates:
        saved_score = db_api.store_score(
            FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", lambda _flags, _old_score: score, is_solved=is_solved
        )
        assert saved_score == score
        session.expire_all()
        grade = session.query(Grade).one()
        assert grade.score == score
        assert grade.is_solved is expected_solved
        student = db_api.get_all_scores_with_names(FIRST_COURSE_NAME)[TEST_USERNAME]
        assert student.task_scores["task_0_0"] == TaskScore(score, expected_solved)


def test_database_solved_round_trip(db_api_with_initialized_first_course, session) -> None:
    db_api = db_api_with_initialized_first_course
    create_user(db_api)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)
    course = session.query(Course).one()
    course.status = CourseStatus.IN_PROGRESS
    task = session.query(Task).filter_by(name="task_0_0").one()
    task.is_large = True
    task.min_score = 50
    session.commit()
    db_api._sync_grades_config(
        FIRST_COURSE_NAME,
        ManytaskFinalGradeConfig(grades={5: [{Path("large_count"): 1}], 2: [{Path("total_score"): 0}]}),
    )
    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME, task.name, lambda _flags, _old_score: 0)
    app = make_flask_app(api_bp)
    app.storage_api = db_api
    app.rms_api = MockRmsApi("https://gitlab.test.com")
    client = app.test_client()
    headers = {"Authorization": f"Bearer {course.token}"}
    url = f"/api/{FIRST_COURSE_NAME}/database"

    for score, is_solved in [(0, True), (0, False), (50, False), (50, True)]:
        snapshot = client.get(url, headers=headers).get_json()
        row = next(row for row in snapshot["students"] if row["username"] == TEST_USERNAME)
        # Stale browser counters must never determine the saved grade or response.
        row["large_count"] = 99
        response = client.post(
            f"{url}/update",
            headers=headers,
            json={"row_data": row, "new_scores": {task.name: score}, "new_solved": {task.name: is_solved}},
        )
        assert response.status_code == HTTPStatus.OK
        payload = response.get_json()
        assert payload["success"] is True
        saved_row = json.loads(payload["row_data"])
        assert saved_row["scores"][task.name] == score
        assert saved_row["solved"][task.name] is is_solved
        assert saved_row["large_count"] == int(is_solved)
        assert saved_row["grade"] == (5 if is_solved else 2)
        session.expire_all()
        assert session.query(Grade).one().is_solved is is_solved
        reloaded = client.get(url, headers=headers).get_json()
        reloaded_row = next(row for row in reloaded["students"] if row["username"] == TEST_USERNAME)
        assert reloaded_row["solved"][task.name] is is_solved
        assert reloaded_row["large_count"] == int(is_solved)
        assert reloaded_row["grade"] == saved_row["grade"]
        db_api.recalculate_all_grades(FIRST_COURSE_NAME)
        assert db_api.get_effective_grade(FIRST_COURSE_NAME, TEST_USERNAME) == saved_row["grade"]


def test_completion_flag_backfill(db_api_with_initialized_first_course: DataBaseApi, session: Session) -> None:
    db_api = db_api_with_initialized_first_course
    create_user(db_api)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)
    # Each entry records the threshold, score and completion flag before the upgrade.
    old_scores = {
        "task_0_0": (50, 50, False),
        "task_0_1": (50, 49, False),
        "task_0_2": (0, 0, True),
        "task_1_0": (0, 1, False),
        "task_5_0": (0, 0, False),
    }
    for task_name, (min_score, score, is_solved) in old_scores.items():
        session.query(Task).filter_by(name=task_name).one().min_score = min_score
        session.commit()
        db_api.store_score(
            FIRST_COURSE_NAME, TEST_USERNAME, task_name, lambda _flags, _old_score: score, is_solved=is_solved
        )

    migration = import_module("manytask.migrations.versions.d2e3f4a5b6c7_backfill_task_completion")
    with Operations.context(MigrationContext.configure(session.connection())):
        migration.upgrade()
    session.expire_all()
    student = db_api.get_all_scores_with_names(FIRST_COURSE_NAME, username=TEST_USERNAME)[TEST_USERNAME]
    assert student.task_scores == {
        "task_0_0": TaskScore(50, True),
        "task_0_1": TaskScore(49, False),
        "task_0_2": TaskScore(0, True),
        "task_1_0": TaskScore(1, True),
        "task_5_0": TaskScore(0, False),
    }


def test_store_bonus_score(db_api_with_initialized_first_course, session):
    assert_counts(session, users=1, user_on_course=0)

    create_user(db_api_with_initialized_first_course)

    assert_counts(session, users=USER_EXPECTED, user_on_course=0)

    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    assert (
        db_api_with_initialized_first_course.store_score(
            FIRST_COURSE_NAME, TEST_USERNAME, "bonus_score", update_func(1)
        )
        == 1
    )

    assert (
        db_api_with_initialized_first_course.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", update_func(1))
        == 1
    )

    all_scores = db_api_with_initialized_first_course.get_all_scores_with_names(FIRST_COURSE_NAME)
    scores = db_api_with_initialized_first_course.get_scores(FIRST_COURSE_NAME, TEST_USERNAME)

    assert all_scores == {TEST_USERNAME: named_scores({"bonus_score": (1, False), "task_0_0": (1, False)})}
    assert scores == {"bonus_score": 1, "task_0_0": 1}


def test_store_score_bonus_task(db_api_with_initialized_first_course, session):
    expected_score = 22

    create_user(db_api_with_initialized_first_course)
    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    assert (
        db_api_with_initialized_first_course.store_score(
            FIRST_COURSE_NAME, TEST_USERNAME, "task_1_3", update_func(expected_score)
        )
        == expected_score
    )

    assert_counts(session, users=USER_EXPECTED, user_on_course=1, grades=1)

    grade = session.query(Grade).join(Task).filter(Task.name == "task_1_3").one()
    assert grade.task.name == "task_1_3"
    assert grade.score == expected_score

    assert_user_results(
        db_api_with_initialized_first_course,
        FIRST_COURSE_NAME,
        TEST_USERNAME,
        FIRST_COURSE_EXPECTED_STATS_KEYS,
        {"task_1_3": 1.0},
        {TEST_USERNAME: named_scores({"task_1_3": (expected_score, False)})},
        expected_score,
        {"task_1_3": expected_score},
    )


def test_store_score_with_changed_task_name(
    db_api,
    first_course_config,
    first_course_deadlines_config,
    first_course_deadlines_config_with_changed_task_name,
    first_course_updated_ui_config,
):
    create_course(db_api, first_course_config, first_course_deadlines_config)

    create_user(db_api)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", update_func(10))

    update_course(
        db_api,
        FIRST_COURSE_NAME,
        first_course_updated_ui_config,
        first_course_deadlines_config_with_changed_task_name,
    )

    assert_user_results(
        db_api,
        FIRST_COURSE_NAME,
        TEST_USERNAME,
        FIRST_COURSE_EXPECTED_STATS_KEYS - {"task_0_0"} | {"task_0_0_changed"},
        {},
        {TEST_USERNAME: named_scores({"task_0_0": (10, False)})},
        0,
        {},
    )


def test_sync_user_on_course(db_api_with_initialized_first_course, session):
    assert_counts(session, users=1, user_on_course=0)

    create_user(db_api_with_initialized_first_course)

    assert_counts(session, users=USER_EXPECTED, user_on_course=0)

    is_user_on_course = db_api_with_initialized_first_course.check_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME)
    assert not is_user_on_course

    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    is_course_admin = db_api_with_initialized_first_course.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)
    assert not is_course_admin

    is_user_on_course = db_api_with_initialized_first_course.check_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME)
    assert is_user_on_course

    assert_counts(session, users=USER_EXPECTED, user_on_course=1)

    # Explicit course-admin grant, such as enrollment with the course admin secret.
    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, True)

    is_course_admin = db_api_with_initialized_first_course.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)
    assert is_course_admin

    # Ordinary membership sync preserves the explicit course-admin assignment.
    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    is_course_admin = db_api_with_initialized_first_course.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)
    assert is_course_admin

    assert_counts(session, users=USER_EXPECTED, user_on_course=1)


def _create_namespace_with_course(
    session: Session,
    *,
    created_by_id: int,
    course_id: int = 1,
    namespace_id: int = 1,
) -> Namespace:
    """Create a namespace and attach the given course to it."""
    namespace = Namespace(
        id=namespace_id,
        name="Test Namespace",
        slug="test-namespace",
        description=None,
        gitlab_group_id=namespace_id,
        created_by_id=created_by_id,
    )
    session.add(namespace)
    course = session.query(Course).filter_by(id=course_id).one()
    course.namespace_id = namespace_id
    session.commit()
    return namespace


@pytest.mark.parametrize("instance_admin", [True, False])
def test_course_list_loads_edit_flags_in_bulk(
    db_api_with_two_initialized_courses: DataBaseApi,
    session: Session,
    engine: Engine,
    edited_second_course_config: CourseConfig,
    instance_admin: bool,
) -> None:
    db_api = db_api_with_two_initialized_courses
    owner_id = session.query(User).filter_by(username="instance_admin").one().id
    namespace = _create_namespace_with_course(session, created_by_id=owner_id)
    db_api.edit_course(edited_second_course_config)
    create_user(db_api)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, True)
    db_api.sync_user_on_course(SECOND_COURSE_NAME, TEST_USERNAME, False)
    app = make_flask_app(course_bp, instance_admin_bp)
    app.storage_api = db_api
    with app.test_request_context(), query_counter(engine) as counter:
        flask_session["manytask"] = {"username": "instance_admin" if instance_admin else TEST_USERNAME}
        courses = get_courses(app)

    # One role lookup and one projection, including namespace data and course permissions.
    expected_queries = 2
    assert counter.value == expected_queries
    by_name = {course["name"]: course for course in courses}
    assert by_name[FIRST_COURSE_NAME]["can_edit"] is True
    assert by_name[FIRST_COURSE_NAME]["namespace_slug"] == (namespace.slug if instance_admin else "")
    assert bool(by_name[FIRST_COURSE_NAME]["namespace_url"]) is instance_admin
    assert by_name[SECOND_COURSE_NAME]["can_edit"] is instance_admin


def test_visible_courses_respect_namespace_and_course_roles(
    db_api_with_two_initialized_courses: DataBaseApi, session: Session, edited_second_course_config: CourseConfig
) -> None:
    db_api = db_api_with_two_initialized_courses
    create_user(db_api)
    namespace = db_api.create_namespace("Test Namespace", "test-namespace", None, 1, TEST_USERNAME)
    session.query(Course).filter_by(name=FIRST_COURSE_NAME).one().namespace_id = namespace.id
    session.commit()
    db_api.edit_course(edited_second_course_config)
    db_api.sync_user_on_course(SECOND_COURSE_NAME, TEST_USERNAME, False)

    namespaces = db_api.get_admin_namespaces_with_user_counts(TEST_USERNAME, is_instance_admin=False)
    assert [(ns.id, count) for ns, count in namespaces] == [(namespace.id, 1)]
    courses = db_api.get_visible_courses(TEST_USERNAME, is_instance_admin=False)
    assert [(course.name, course.namespace_role) for course in courses] == [(FIRST_COURSE_NAME, "namespace_admin")]

    db_api.set_course_admin_status(SECOND_COURSE_NAME, TEST_USERNAME, True)
    courses = db_api.get_visible_courses(TEST_USERNAME, is_instance_admin=False)
    assert {course.name for course in courses} == {FIRST_COURSE_NAME, SECOND_COURSE_NAME}

    user_id = session.query(User).filter_by(username=TEST_USERNAME).one().id
    db_api.update_user_role_in_namespace(namespace.id, user_id, "program_manager")
    assert db_api.get_admin_namespaces_with_user_counts(TEST_USERNAME, is_instance_admin=False) == []
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)
    assert [course.name for course in db_api.get_visible_courses(TEST_USERNAME, is_instance_admin=False)] == [
        SECOND_COURSE_NAME
    ]


def test_namespace_authorship_does_not_grant_admin_access(
    db_api_with_initialized_first_course: DataBaseApi, session: Session
) -> None:
    """Authorship alone must not grant access to a namespace or its courses."""
    create_user(db_api_with_initialized_first_course)
    user = session.query(User).filter_by(username=TEST_USERNAME).one()

    namespace = _create_namespace_with_course(session, created_by_id=user.id)

    assert db_api_with_initialized_first_course.get_namespace_admin_namespaces(TEST_USERNAME) == []
    assert not db_api_with_initialized_first_course.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)
    assert TEST_USERNAME not in _access_levels_by_username(
        db_api_with_initialized_first_course.get_course_access_users(FIRST_COURSE_NAME)
    )
    with pytest.raises(PermissionError):
        db_api_with_initialized_first_course.get_namespace_by_id(namespace.id, TEST_USERNAME)


@pytest.mark.parametrize("new_role", [None, "student", "program_manager"], ids=["remove", "student", "program_manager"])
def test_namespace_creator_loses_admin_access_after_role_revocation(
    db_api_with_initialized_first_course: DataBaseApi, session: Session, new_role: str | None
) -> None:
    db_api = db_api_with_initialized_first_course
    create_user(db_api)
    user = session.query(User).filter_by(username=TEST_USERNAME).one()
    namespace = db_api.create_namespace("Test Namespace", "test-namespace", None, 1, TEST_USERNAME)
    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    course.namespace_id = namespace.id
    session.commit()

    assert db_api.get_namespace_users(namespace.id) == [(user.id, "namespace_admin")]
    assert db_api.get_namespace_admin_namespaces(TEST_USERNAME) == [namespace.id]
    assert db_api.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)
    app = make_flask_app(course_bp, instance_admin_bp)
    app.storage_api = db_api
    with app.test_request_context():
        flask_session["manytask"] = {"username": TEST_USERNAME}
        assert [course_data["name"] for course_data in get_courses(app)] == [FIRST_COURSE_NAME]

        if new_role is None:
            db_api.remove_user_from_namespace(namespace.id, user.id)
        else:
            db_api.update_user_role_in_namespace(namespace.id, user.id, new_role)

        assert db_api.get_namespace_admin_namespaces(TEST_USERNAME) == []
        assert not db_api.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)
        assert get_courses(app) == []

    expected_levels = {"program_manager"} if new_role == "program_manager" else None
    assert (
        _access_levels_by_username(db_api.get_course_access_users(FIRST_COURSE_NAME)).get(TEST_USERNAME)
        == expected_levels
    )
    assert session.query(Namespace).filter_by(id=namespace.id).one().created_by_id == user.id


@pytest.mark.parametrize("remaining_role", ["instance_admin", "course_admin"])
def test_namespace_role_revocation_preserves_independent_admin_access(
    db_api_with_initialized_first_course: DataBaseApi, session: Session, remaining_role: str
) -> None:
    db_api = db_api_with_initialized_first_course
    user, _ = add_user_on_course(session, is_course_admin=remaining_role == "course_admin")
    if remaining_role == "instance_admin":
        db_api.set_instance_admin_status(TEST_USERNAME, True)
    namespace = db_api.create_namespace("Test Namespace", "test-namespace", None, 1, TEST_USERNAME)
    session.query(Course).filter_by(name=FIRST_COURSE_NAME).one().namespace_id = namespace.id
    session.commit()

    db_api.remove_user_from_namespace(namespace.id, user.id)

    assert db_api.get_namespace_admin_namespaces(TEST_USERNAME) == []
    assert db_api.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)
    assert _access_levels_by_username(db_api.get_course_access_users(FIRST_COURSE_NAME))[TEST_USERNAME] == {
        remaining_role
    }


def test_check_if_course_admin_namespace_admin_role(db_api_with_initialized_first_course, session):
    """User with namespace_admin role must be treated as a course admin."""
    owner_id = session.query(User).filter_by(username="instance_admin").one().id
    create_user(db_api_with_initialized_first_course)
    user = session.query(User).filter_by(username=TEST_USERNAME).one()

    _create_namespace_with_course(session, created_by_id=owner_id)

    session.add(
        UserOnNamespace(
            user_id=user.id,
            namespace_id=1,
            role=UserOnNamespaceRole.NAMESPACE_ADMIN,
            assigned_by_id=owner_id,
        )
    )
    session.commit()

    assert db_api_with_initialized_first_course.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)


def test_check_if_course_admin_namespace_program_manager_is_not_admin(db_api_with_initialized_first_course, session):
    """User with only program_manager role in the namespace is not a course admin."""
    owner_id = session.query(User).filter_by(username="instance_admin").one().id
    create_user(db_api_with_initialized_first_course)
    user = session.query(User).filter_by(username=TEST_USERNAME).one()

    _create_namespace_with_course(session, created_by_id=owner_id)

    session.add(
        UserOnNamespace(
            user_id=user.id,
            namespace_id=1,
            role=UserOnNamespaceRole.PROGRAM_MANAGER,
            assigned_by_id=owner_id,
        )
    )
    session.commit()

    assert not db_api_with_initialized_first_course.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)


def test_get_all_scores_with_names_flags_admin_users(db_api_with_initialized_first_course, session):
    """get_all_scores_with_names should flag course/namespace/instance admins and program
    managers via is_admin, instead of excluding them from the result."""
    owner_id = session.query(User).filter_by(username="instance_admin").one().id
    _create_namespace_with_course(session, created_by_id=owner_id)

    regular_student, _ = add_user_on_course(session, student=STUDENT_1, user_id=2, is_course_admin=False)
    namespace_admin, _ = add_user_on_course(session, student=STUDENT_2, user_id=3, is_course_admin=False)

    session.add(
        UserOnNamespace(
            user_id=namespace_admin.id,
            namespace_id=1,
            role=UserOnNamespaceRole.NAMESPACE_ADMIN,
            assigned_by_id=owner_id,
        )
    )
    session.commit()

    all_scores = db_api_with_initialized_first_course.get_all_scores_with_names(FIRST_COURSE_NAME)

    assert all_scores[regular_student.username].is_admin is False
    assert all_scores[namespace_admin.username].is_admin is True


def test_check_if_course_admin_no_namespace_uses_course_flag(db_api_with_initialized_first_course, session):
    """When the course has no namespace, only the per-course admin flag matters."""
    create_user(db_api_with_initialized_first_course)

    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)
    assert not db_api_with_initialized_first_course.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)

    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, True)
    assert db_api_with_initialized_first_course.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME)


def test_many_users(db_api_with_initialized_first_course, session):
    expected_score_1 = 22
    expected_score_2 = 15
    expected_users = 3
    expected_user_on_course = 2
    expected_grades = 3
    expected_stats_ratio = 0.5

    create_user(db_api_with_initialized_first_course, STUDENT_1)
    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, STUDENT_1.username, False)

    db_api_with_initialized_first_course.store_score(FIRST_COURSE_NAME, TEST_USERNAME_1, "task_0_0", update_func(1))
    db_api_with_initialized_first_course.store_score(
        FIRST_COURSE_NAME, TEST_USERNAME_1, "task_1_3", update_func(expected_score_1)
    )

    create_user(db_api_with_initialized_first_course, STUDENT_2)
    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, STUDENT_2.username, False)

    assert (
        db_api_with_initialized_first_course.store_score(
            FIRST_COURSE_NAME, TEST_USERNAME_2, "task_0_0", update_func(expected_score_2)
        )
        == expected_score_2
    )

    assert_counts(session, users=expected_users, user_on_course=expected_user_on_course, grades=expected_grades)

    stats = db_api_with_initialized_first_course.get_stats(FIRST_COURSE_NAME)
    all_scores = db_api_with_initialized_first_course.get_all_scores_with_names(FIRST_COURSE_NAME)
    bonus_score_user1 = db_api_with_initialized_first_course.get_bonus_score(FIRST_COURSE_NAME, TEST_USERNAME_1)
    scores_user1 = db_api_with_initialized_first_course.get_scores(FIRST_COURSE_NAME, TEST_USERNAME_1)
    bonus_score_user2 = db_api_with_initialized_first_course.get_bonus_score(FIRST_COURSE_NAME, TEST_USERNAME_2)
    scores_user2 = db_api_with_initialized_first_course.get_scores(FIRST_COURSE_NAME, TEST_USERNAME_2)

    assert_stats(stats, FIRST_COURSE_EXPECTED_STATS_KEYS, {"task_0_0": 1.0, "task_1_3": expected_stats_ratio})

    assert all_scores == {
        TEST_USERNAME_1: named_scores({"task_0_0": (1, False), "task_1_3": (expected_score_1, False)}, STUDENT_1),
        TEST_USERNAME_2: named_scores({"task_0_0": (expected_score_2, False)}, STUDENT_2),
    }
    assert bonus_score_user1 == expected_score_1
    assert scores_user1 == {"task_0_0": 1, "task_1_3": expected_score_1}
    assert bonus_score_user2 == 0
    assert scores_user2 == {"task_0_0": expected_score_2}


def test_many_courses(db_api_with_two_initialized_courses, session):
    create_user(db_api_with_two_initialized_courses)
    db_api_with_two_initialized_courses.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)
    db_api_with_two_initialized_courses.sync_user_on_course(SECOND_COURSE_NAME, TEST_USERNAME, False)

    db_api_with_two_initialized_courses.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", update_func(30))
    db_api_with_two_initialized_courses.store_score(SECOND_COURSE_NAME, TEST_USERNAME, "task_1_3", update_func(40))

    assert_counts(session, users=2, user_on_course=2, grades=2)

    assert_user_results(
        db_api_with_two_initialized_courses,
        FIRST_COURSE_NAME,
        TEST_USERNAME,
        FIRST_COURSE_EXPECTED_STATS_KEYS,
        {"task_0_0": 1.0},
        {TEST_USERNAME: named_scores({"task_0_0": (30, False)})},
        0,
        {"task_0_0": 30},
    )

    user2_score = 40
    assert_user_results(
        db_api_with_two_initialized_courses,
        SECOND_COURSE_NAME,
        TEST_USERNAME,
        SECOND_COURSE_EXPECTED_STATS_KEYS,
        {"task_1_3": 1.0},
        {TEST_USERNAME: named_scores({"task_1_3": (user2_score, False)})},
        user2_score,
        {"task_1_3": user2_score},
    )


def test_many_users_and_courses(db_api_with_two_initialized_courses, session):
    expected_score_1 = 22
    expected_score_2 = 15
    expected_users = 3
    expected_user_on_course = 4
    expected_grades = 5
    expected_stats_ratio = 0.5

    create_user(db_api_with_two_initialized_courses, STUDENT_1)
    db_api_with_two_initialized_courses.sync_user_on_course(FIRST_COURSE_NAME, STUDENT_1.username, False)
    db_api_with_two_initialized_courses.sync_user_on_course(SECOND_COURSE_NAME, STUDENT_1.username, False)
    create_user(db_api_with_two_initialized_courses, STUDENT_2)
    db_api_with_two_initialized_courses.sync_user_on_course(FIRST_COURSE_NAME, STUDENT_2.username, False)
    db_api_with_two_initialized_courses.sync_user_on_course(SECOND_COURSE_NAME, STUDENT_2.username, False)

    db_api_with_two_initialized_courses.store_score(FIRST_COURSE_NAME, TEST_USERNAME_1, "task_0_0", update_func(1))
    db_api_with_two_initialized_courses.store_score(
        FIRST_COURSE_NAME, TEST_USERNAME_1, "task_1_3", update_func(expected_score_1)
    )
    db_api_with_two_initialized_courses.store_score(
        FIRST_COURSE_NAME, TEST_USERNAME_2, "task_0_0", update_func(expected_score_2)
    )

    db_api_with_two_initialized_courses.store_score(SECOND_COURSE_NAME, TEST_USERNAME_1, "task_1_0", update_func(99))
    db_api_with_two_initialized_courses.store_score(SECOND_COURSE_NAME, TEST_USERNAME_2, "task_1_1", update_func(7))

    assert_counts(session, users=expected_users, user_on_course=expected_user_on_course, grades=expected_grades)

    stats1 = db_api_with_two_initialized_courses.get_stats(FIRST_COURSE_NAME)
    all_scores1 = db_api_with_two_initialized_courses.get_all_scores_with_names(FIRST_COURSE_NAME)
    bonus_score1_user1 = db_api_with_two_initialized_courses.get_bonus_score(FIRST_COURSE_NAME, TEST_USERNAME_1)
    scores1_user1 = db_api_with_two_initialized_courses.get_scores(FIRST_COURSE_NAME, TEST_USERNAME_1)
    bonus_score1_user2 = db_api_with_two_initialized_courses.get_bonus_score(FIRST_COURSE_NAME, TEST_USERNAME_2)
    scores1_user2 = db_api_with_two_initialized_courses.get_scores(FIRST_COURSE_NAME, TEST_USERNAME_2)

    assert_stats(stats1, FIRST_COURSE_EXPECTED_STATS_KEYS, {"task_0_0": 1.0, "task_1_3": expected_stats_ratio})

    assert all_scores1 == {
        TEST_USERNAME_1: named_scores({"task_0_0": (1, False), "task_1_3": (expected_score_1, False)}, STUDENT_1),
        TEST_USERNAME_2: named_scores({"task_0_0": (expected_score_2, False)}, STUDENT_2),
    }
    assert bonus_score1_user1 == expected_score_1
    assert scores1_user1 == {"task_0_0": 1, "task_1_3": expected_score_1}
    assert bonus_score1_user2 == 0
    assert scores1_user2 == {"task_0_0": expected_score_2}

    stats2 = db_api_with_two_initialized_courses.get_stats(SECOND_COURSE_NAME)
    all_scores2 = db_api_with_two_initialized_courses.get_all_scores_with_names(SECOND_COURSE_NAME)
    bonus_score2_user1 = db_api_with_two_initialized_courses.get_bonus_score(SECOND_COURSE_NAME, TEST_USERNAME_1)
    scores2_user1 = db_api_with_two_initialized_courses.get_scores(SECOND_COURSE_NAME, TEST_USERNAME_1)
    bonus_score2_user2 = db_api_with_two_initialized_courses.get_bonus_score(SECOND_COURSE_NAME, TEST_USERNAME_2)
    scores2_user2 = db_api_with_two_initialized_courses.get_scores(SECOND_COURSE_NAME, TEST_USERNAME_2)

    assert_stats(
        stats2, SECOND_COURSE_EXPECTED_STATS_KEYS, {"task_1_0": expected_stats_ratio, "task_1_1": expected_stats_ratio}
    )

    assert all_scores2 == {
        TEST_USERNAME_1: named_scores({"task_1_0": (99, False)}, STUDENT_1),
        TEST_USERNAME_2: named_scores({"task_1_1": (7, False)}, STUDENT_2),
    }
    assert bonus_score2_user1 == 0
    assert scores2_user1 == {"task_1_0": 99}
    assert bonus_score2_user2 == 0
    assert scores2_user2 == {"task_1_1": 7}


def test_deadlines(db_api_with_two_initialized_courses, session):
    deadline1 = (
        session.query(Deadline)
        .join(TaskGroup)
        .filter(TaskGroup.name == "group_1")
        .join(Course)
        .filter(Course.name == FIRST_COURSE_NAME)
        .one()
    )

    assert deadline1.start == datetime(2000, 1, 2, 18, 0, tzinfo=ZoneInfo("Europe/Berlin"))
    assert deadline1.steps == {0.5: datetime(2000, 2, 2, 23, 59, tzinfo=ZoneInfo("Europe/Berlin"))}
    assert deadline1.end == datetime(2000, 2, 2, 23, 59, tzinfo=ZoneInfo("Europe/Berlin"))

    deadline2 = (
        session.query(Deadline)
        .join(TaskGroup)
        .filter(TaskGroup.name == "group_1")
        .join(Course)
        .filter(Course.name == SECOND_COURSE_NAME)
        .one()
    )

    assert deadline2.start == datetime(2000, 1, 1, 18, 0, tzinfo=ZoneInfo("Europe/Moscow"))
    assert deadline2.steps == {0.5: datetime(2000, 2, 1, 23, 59, tzinfo=ZoneInfo("Europe/Moscow"))}
    assert deadline2.end == datetime(2000, 2, 1, 23, 59, tzinfo=ZoneInfo("Europe/Moscow"))


def test_bad_requests(db_api_with_two_initialized_courses, session):
    bonus_score = db_api_with_two_initialized_courses.get_bonus_score(FIRST_COURSE_NAME, "unknown_user")
    scores = db_api_with_two_initialized_courses.get_scores(FIRST_COURSE_NAME, "unknown_user")

    assert bonus_score == 0
    assert scores == {}

    assert_counts(session, users=1, user_on_course=0, grades=0)


def test_auto_tables_creation(engine, alembic_cfg, postgres_container, first_course_config):
    with engine.begin() as connection:
        alembic_cfg.attributes["connection"] = connection
        command.downgrade(alembic_cfg, "base")  # Base.metadata.drop_all(engine)

    with pytest.raises(ProgrammingError) as exc_info:
        db_api = DataBaseApi(
            DatabaseConfig(
                database_url=postgres_container.get_connection_url(),
                instance_admin_username="admin",
                apply_migrations=False,
            )
        )

        with Session(engine) as session:
            test_not_initialized_course(session, db_api, first_course_config)

    assert isinstance(exc_info.value.orig, UndefinedTable)

    db_api = DataBaseApi(db_config(postgres_container.get_connection_url()))  # apply_migrations=True

    with Session(engine) as session:
        test_not_initialized_course(session, db_api, first_course_config)


def test_auto_database_migration(engine, alembic_cfg, postgres_container, first_course_config):
    script = ScriptDirectory.from_config(alembic_cfg)
    revisions = list(script.walk_revisions("base", "head"))
    revisions.reverse()

    with engine.begin() as connection:
        alembic_cfg.attributes["connection"] = connection

        for revision in revisions:
            command.downgrade(alembic_cfg, "base")
            command.upgrade(alembic_cfg, revision.revision)

            db_api = DataBaseApi(db_config(postgres_container.get_connection_url()))

            with Session(engine) as session:
                test_not_initialized_course(session, db_api, first_course_config)


def test_store_score_integrity_error(db_api_with_two_initialized_courses, session):
    user = make_user()

    session.add(user)
    session.commit()

    create_user(db_api_with_two_initialized_courses)
    db_api_with_two_initialized_courses.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    score = db_api_with_two_initialized_courses.store_score(
        FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", update_func(1)
    )
    assert score == 1

    assert_counts(session, users=USER_EXPECTED, user_on_course=1, grades=1)


def test_store_score_update_error(db_api_with_two_initialized_courses, session):
    create_user(db_api_with_two_initialized_courses)
    db_api_with_two_initialized_courses.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    def failing_update(_, score):
        raise ValueError("Update failed")

    with pytest.raises(ValueError) as exc_info:
        db_api_with_two_initialized_courses.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", failing_update)
    assert "Update failed" in str(exc_info.value)

    assert session.query(Grade).count() == 0


def test_get_course_success(db_api_with_two_initialized_courses, first_course_config, second_course_config):
    # update_course resolves and persists the effective (defaults-resolved) rms settings, so the
    # freshly-loaded course carries those instead of the None the config fixtures start with.
    first_course_config.status = CourseStatus.HIDDEN
    first_course_config.ci_config_path = f".gitlab-ci.yml@{first_course_config.gitlab_course_public_repo}"
    first_course_config.protected_branches = [
        ProtectedBranchSettings(
            name=first_course_config.gitlab_default_branch,
            push_access_level="developer",
            merge_access_level="developer",
            allow_force_push=True,
        )
    ]
    course = db_api_with_two_initialized_courses.get_course(FIRST_COURSE_NAME)
    assert course.__dict__ == ManytaskCourse(first_course_config).__dict__

    second_course_config.status = CourseStatus.HIDDEN
    second_course_config.ci_config_path = f".gitlab-ci.yml@{second_course_config.gitlab_course_public_repo}"
    second_course_config.protected_branches = [
        ProtectedBranchSettings(
            name=second_course_config.gitlab_default_branch,
            push_access_level="developer",
            merge_access_level="developer",
            allow_force_push=True,
        )
    ]
    course = db_api_with_two_initialized_courses.get_course(SECOND_COURSE_NAME)
    assert course.__dict__ == ManytaskCourse(second_course_config).__dict__


def test_get_course_unknown(db_api_with_two_initialized_courses):
    course = db_api_with_two_initialized_courses.get_course("Unknown course")
    assert course is None


def test_store_score_raises_exception_if_user_does_not_exist(db_api_with_initialized_first_course):
    with pytest.raises(NoResultFound):
        db_api_with_initialized_first_course.store_score(FIRST_COURSE_NAME, TEST_USERNAME_2, "task_0_0", update_func(1))


def test_store_get_stored_user_raises_exception_if_user_does_not_exist(db_api_with_initialized_first_course):
    with pytest.raises(NoResultFound):
        db_api_with_initialized_first_course.get_stored_user_by_username(TEST_USERNAME)


def test_store_sync_user_on_course_raises_exception_if_user_does_not_exist(db_api_with_initialized_first_course):
    with pytest.raises(NoResultFound):
        db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)


def test_apply_migrations_exceptions(db_api_with_two_initialized_courses, postgres_container):
    with patch.object(command, "upgrade", side_effect=TestException()):
        with pytest.raises(TestException):
            db_api_with_two_initialized_courses._apply_migrations(postgres_container.get_connection_url())

    with patch.object(command, "upgrade", side_effect=IntegrityError(None, None, TestException())):
        with pytest.raises(IntegrityError) as exc_info:
            db_api_with_two_initialized_courses._apply_migrations(postgres_container.get_connection_url())

        assert isinstance(exc_info.value.orig, TestException)

    with patch.object(command, "upgrade", side_effect=IntegrityError(None, None, UniqueViolation())):
        db_api_with_two_initialized_courses._apply_migrations(postgres_container.get_connection_url())

    with patch.object(command, "upgrade", side_effect=ProgrammingError(None, None, TestException())):
        with pytest.raises(ProgrammingError) as exc_info:
            db_api_with_two_initialized_courses._apply_migrations(postgres_container.get_connection_url())

        assert isinstance(exc_info.value.orig, TestException)

    with patch.object(command, "upgrade", side_effect=ProgrammingError(None, None, DuplicateColumn())):
        db_api_with_two_initialized_courses._apply_migrations(postgres_container.get_connection_url())

    with patch.object(command, "upgrade", side_effect=DuplicateTable()):
        db_api_with_two_initialized_courses._apply_migrations(postgres_container.get_connection_url())


def test_sync_and_get_admin_status_admin_update(db_api_with_two_initialized_courses, session):
    user, _ = add_user_on_course(session, is_course_admin=False)

    db_api_with_two_initialized_courses.sync_and_get_admin_status(FIRST_COURSE_NAME, TEST_USERNAME, True)

    updated_user_on_course = session.query(UserOnCourse).filter_by(user_id=user.id, course_id=1).one()
    assert updated_user_on_course.is_course_admin


def test_sync_and_get_admin_status_admin_no_update(db_api_with_two_initialized_courses, session):
    user, _ = add_user_on_course(session, is_course_admin=True)

    db_api_with_two_initialized_courses.sync_and_get_admin_status(FIRST_COURSE_NAME, TEST_USERNAME, False)

    updated_user_on_course = session.query(UserOnCourse).filter_by(user_id=user.id, course_id=1).one()
    assert updated_user_on_course.is_course_admin


def test_set_course_admin_status_grant(db_api_with_two_initialized_courses, session):
    user, _ = add_user_on_course(session, is_course_admin=False)

    db_api_with_two_initialized_courses.set_course_admin_status(FIRST_COURSE_NAME, TEST_USERNAME, True)

    updated_user_on_course = session.query(UserOnCourse).filter_by(user_id=user.id, course_id=1).one()
    assert updated_user_on_course.is_course_admin


def test_set_course_admin_status_revoke(db_api_with_two_initialized_courses, session):
    user, _ = add_user_on_course(session, is_course_admin=True)

    db_api_with_two_initialized_courses.set_course_admin_status(FIRST_COURSE_NAME, TEST_USERNAME, False)

    updated_user_on_course = session.query(UserOnCourse).filter_by(user_id=user.id, course_id=1).one()
    assert not updated_user_on_course.is_course_admin


def test_set_course_admin_status_can_revoke_last_admin(db_api_with_two_initialized_courses, session):
    # a course may have zero course admins, unlike an instance
    user, _ = add_user_on_course(session, is_course_admin=True)

    db_api_with_two_initialized_courses.set_course_admin_status(FIRST_COURSE_NAME, TEST_USERNAME, False)

    updated_user_on_course = session.query(UserOnCourse).filter_by(user_id=user.id, course_id=1).one()
    assert not updated_user_on_course.is_course_admin


def test_set_course_admin_status_unknown_user(db_api_with_two_initialized_courses, session):
    # should not raise, just log an error
    db_api_with_two_initialized_courses.set_course_admin_status(FIRST_COURSE_NAME, "nonexistent_user", True)


def test_get_course_users_with_admin_status(db_api_with_two_initialized_courses, session):
    add_user_on_course(session, is_course_admin=True)
    add_user_on_course(session, student=STUDENT_1, user_id=3, is_course_admin=False)

    result = db_api_with_two_initialized_courses.get_course_users_with_admin_status(FIRST_COURSE_NAME)

    result_map = {stored_user.username: is_admin for stored_user, is_admin in result}
    assert result_map == {TEST_USERNAME: True, TEST_USERNAME_1: False}


def test_get_course_users_with_admin_status_unknown_course(db_api_with_two_initialized_courses):
    assert db_api_with_two_initialized_courses.get_course_users_with_admin_status("nonexistent_course") == []


def _access_levels_by_username(access_users) -> dict[str, set[str]]:
    return {access_user.username: set(access_user.access_levels) for access_user in access_users}


def test_get_course_access_users_instance_admin(db_api_with_initialized_first_course):
    """The bootstrap instance admin has access to every course."""
    result = db_api_with_initialized_first_course.get_course_access_users(FIRST_COURSE_NAME)

    assert _access_levels_by_username(result) == {"instance_admin": {"instance_admin"}}


def test_get_course_access_users_course_admin(db_api_with_initialized_first_course, session):
    add_user_on_course(session, is_course_admin=True)

    result = db_api_with_initialized_first_course.get_course_access_users(FIRST_COURSE_NAME)

    assert _access_levels_by_username(result)[TEST_USERNAME] == {"course_admin"}


def test_get_course_access_users_excludes_plain_students(db_api_with_initialized_first_course, session):
    """A course member without the admin flag must not appear in the access table."""
    add_user_on_course(session, is_course_admin=False)

    result = db_api_with_initialized_first_course.get_course_access_users(FIRST_COURSE_NAME)

    assert TEST_USERNAME not in _access_levels_by_username(result)


def test_get_course_access_users_namespace_roles(db_api_with_initialized_first_course, session):
    """Namespace admins and program managers of the course's namespace are included."""
    owner_id = session.query(User).filter_by(username="instance_admin").one().id
    namespace_admin, _ = add_user_on_course(session, student=STUDENT_1, user_id=3, is_course_admin=False)
    program_manager, _ = add_user_on_course(session, student=STUDENT_2, user_id=4, is_course_admin=False)

    _create_namespace_with_course(session, created_by_id=owner_id)
    session.add(
        UserOnNamespace(
            user_id=namespace_admin.id,
            namespace_id=1,
            role=UserOnNamespaceRole.NAMESPACE_ADMIN,
            assigned_by_id=owner_id,
        )
    )
    session.add(
        UserOnNamespace(
            user_id=program_manager.id,
            namespace_id=1,
            role=UserOnNamespaceRole.PROGRAM_MANAGER,
            assigned_by_id=owner_id,
        )
    )
    session.commit()

    result = _access_levels_by_username(db_api_with_initialized_first_course.get_course_access_users(FIRST_COURSE_NAME))

    assert result[TEST_USERNAME_1] == {"namespace_admin"}
    assert result[TEST_USERNAME_2] == {"program_manager"}
    assert not db_api_with_initialized_first_course.check_if_course_admin(FIRST_COURSE_NAME, TEST_USERNAME_2)


def test_get_course_access_users_merges_levels_of_one_user(db_api_with_initialized_first_course, session):
    """A user holding several levels appears once, with all of them listed."""
    owner_id = session.query(User).filter_by(username="instance_admin").one().id
    user, _ = add_user_on_course(session, is_course_admin=True)

    _create_namespace_with_course(session, created_by_id=owner_id)
    session.add(
        UserOnNamespace(
            user_id=user.id,
            namespace_id=1,
            role=UserOnNamespaceRole.NAMESPACE_ADMIN,
            assigned_by_id=owner_id,
        )
    )
    session.commit()

    result = db_api_with_initialized_first_course.get_course_access_users(FIRST_COURSE_NAME)

    matching = [access_user for access_user in result if access_user.username == TEST_USERNAME]
    assert len(matching) == 1
    assert set(matching[0].access_levels) == {"namespace_admin", "course_admin"}


def test_get_course_access_users_ignores_other_namespace(db_api_with_two_initialized_courses, session):
    """Roles in a namespace the course does not belong to must not leak in."""
    owner_id = session.query(User).filter_by(username="instance_admin").one().id
    other_user, _ = add_user_on_course(session, student=STUDENT_1, user_id=3, is_course_admin=False)

    # The namespace is attached to the *second* course only.
    _create_namespace_with_course(session, created_by_id=owner_id, course_id=2, namespace_id=2)
    session.add(
        UserOnNamespace(
            user_id=other_user.id,
            namespace_id=2,
            role=UserOnNamespaceRole.NAMESPACE_ADMIN,
            assigned_by_id=owner_id,
        )
    )
    session.commit()

    result = _access_levels_by_username(db_api_with_two_initialized_courses.get_course_access_users(FIRST_COURSE_NAME))

    assert TEST_USERNAME_1 not in result


def test_get_course_access_users_course_without_namespace(db_api_with_initialized_first_course, session):
    """A course with no namespace still reports instance and course admins."""
    add_user_on_course(session, is_course_admin=True)

    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    assert course.namespace_id is None

    result = _access_levels_by_username(db_api_with_initialized_first_course.get_course_access_users(FIRST_COURSE_NAME))

    assert result == {"instance_admin": {"instance_admin"}, TEST_USERNAME: {"course_admin"}}


def test_get_course_access_users_sorted_by_username(db_api_with_initialized_first_course, session):
    add_user_on_course(session, student=STUDENT_2, user_id=4, is_course_admin=True)
    add_user_on_course(session, student=STUDENT_1, user_id=3, is_course_admin=True)

    result = db_api_with_initialized_first_course.get_course_access_users(FIRST_COURSE_NAME)

    usernames = [access_user.username for access_user in result]
    assert usernames == sorted(usernames)


def test_get_course_access_users_unknown_course(db_api_with_two_initialized_courses):
    assert db_api_with_two_initialized_courses.get_course_access_users("nonexistent_course") == []


def test_check_user_on_course(db_api_with_two_initialized_courses, session):
    add_user_on_course(session, is_course_admin=True)

    assert db_api_with_two_initialized_courses.check_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME)


def test_update_or_create_user_existing(db_api_with_two_initialized_courses, session):
    user = make_user(id=2)
    session.add(user)
    session.commit()

    assert session.query(User).filter_by(username=TEST_USERNAME).one().id == user.id
    create_user(db_api_with_two_initialized_courses)
    assert session.query(User).filter_by(username=TEST_USERNAME).one().id == user.id


def test_update_or_create_user_binds_initial_admin(db_api, session):
    admin = session.query(User).filter_by(username="instance_admin").one()
    admin_id = admin.id
    assert (admin.rms_id, admin.auth_id, admin.is_instance_admin) == ("-1", -1, True)

    db_api.update_or_create_user("instance_admin", TEST_FIRST_NAME, TEST_LAST_NAME, TEST_RMS_ID, TEST_AUTH_ID)

    admin = session.query(User).filter_by(username="instance_admin").one()
    assert admin.id == admin_id
    assert (admin.first_name, admin.last_name) == (TEST_FIRST_NAME, TEST_LAST_NAME)
    assert (admin.rms_id, admin.auth_id, admin.is_instance_admin) == (TEST_RMS_ID, TEST_AUTH_ID, True)
    assert db_api.get_stored_user_by_auth_id(TEST_AUTH_ID).instance_admin is True

    with pytest.raises(UserIdentityConflictError):
        db_api.update_or_create_user("instance_admin", TEST_FIRST_NAME, TEST_LAST_NAME, "other", TEST_AUTH_ID + 1)


def test_update_or_create_user_rejects_different_identity(db_api_with_two_initialized_courses, session):
    user = make_user(id=2, is_instance_admin=True)
    session.add(user)
    session.commit()

    with pytest.raises(UserIdentityConflictError):
        db_api_with_two_initialized_courses.update_or_create_user(
            TEST_USERNAME, TEST_FIRST_NAME, TEST_LAST_NAME, "different-rms-id", TEST_AUTH_ID + 1
        )

    stored_user = session.query(User).filter_by(username=TEST_USERNAME).one()
    assert stored_user.rms_id == TEST_RMS_ID
    assert stored_user.auth_id == TEST_AUTH_ID
    assert stored_user.is_instance_admin is True


def test_update_or_create_user_nonexisting(db_api_with_two_initialized_courses, session):
    assert session.query(User).filter_by(username=TEST_USERNAME).one_or_none() is None
    create_user(db_api_with_two_initialized_courses)
    assert session.query(User).filter_by(username=TEST_USERNAME).one()


def test_convert_timedelta_to_datetime():
    start = datetime(2025, 5, 5, 5, 5, tzinfo=ZoneInfo("Europe/Berlin"))
    value_datetime = datetime(2026, 6, 6, 6, 6, tzinfo=ZoneInfo("Europe/Berlin"))
    value_timedelta = timedelta(days=397, hours=1, minutes=1)  # value_datetime - start

    assert DataBaseApi._convert_timedelta_to_datetime(start, value_datetime) == value_datetime
    assert DataBaseApi._convert_timedelta_to_datetime(start, value_timedelta) == value_datetime


def change_timedelta_to_datetime(group: ManytaskGroupConfig) -> ManytaskGroupConfig:
    group.steps = {k: DataBaseApi._convert_timedelta_to_datetime(group.start, v) for k, v in group.steps.items()}
    group.end = DataBaseApi._convert_timedelta_to_datetime(group.start, group.end)

    return group


def check_find_task(
    db_api,
    course_name,
    course_deadlines_config,
):
    for group in course_deadlines_config.groups:
        group = change_timedelta_to_datetime(group)

        for task in group.tasks:
            if not task.enabled:
                with pytest.raises(TaskDisabledError) as e:
                    db_api.find_task(course_name, task.name)
                assert str(e.value) == f"Task {task.name} is disabled"
                continue
            if not group.enabled:
                with pytest.raises(TaskDisabledError) as e:
                    db_api.find_task(course_name, task.name)
                assert str(e.value) == f"Task {task.name} group {group.name} is disabled"
                continue

            found_course, found_group, found_task = db_api.find_task(course_name, task.name)

            assert found_group == group
            assert found_task == task
            assert found_course.course_name == course_name


@pytest.mark.parametrize("course_number", [1, 2])
def test_find_task(
    db_api_with_two_initialized_courses,
    first_course_deadlines_config,
    second_course_deadlines_config,
    course_number,
):
    course_name = (FIRST_COURSE_NAME, SECOND_COURSE_NAME)[course_number - 1]
    course_deadlines_config = (first_course_deadlines_config, second_course_deadlines_config)[course_number - 1]

    check_find_task(db_api_with_two_initialized_courses, course_name, course_deadlines_config)


@pytest.mark.parametrize("config_number", [1, 2, 3])
def test_find_task_with_resync(
    db_api_with_two_initialized_courses,
    second_course_deadlines_config,
    first_course_deadlines_config_with_changed_order_of_groups,
    first_course_deadlines_config_with_changed_order_of_tasks,
    first_course_updated_ui_config,
    config_number,
):
    course_deadlines_config = (
        second_course_deadlines_config,
        first_course_deadlines_config_with_changed_order_of_groups,
        first_course_deadlines_config_with_changed_order_of_tasks,
    )[config_number - 1]

    update_course(
        db_api_with_two_initialized_courses,
        FIRST_COURSE_NAME,
        first_course_updated_ui_config,
        course_deadlines_config,
    )

    check_find_task(db_api_with_two_initialized_courses, FIRST_COURSE_NAME, course_deadlines_config)


def test_find_task_not_found(db_api_with_two_initialized_courses):
    task_name = "non-existent_task"

    with pytest.raises(KeyError) as e:
        db_api_with_two_initialized_courses.find_task(FIRST_COURSE_NAME, task_name)
    assert e.value.args[0] == f"Task {task_name} not found"

    with pytest.raises(KeyError) as e:
        db_api_with_two_initialized_courses.find_task(SECOND_COURSE_NAME, task_name)
    assert e.value.args[0] == f"Task {task_name} not found"


def check_get_groups(
    db_api,
    course_name,
    course_deadlines_config,
    enabled,
    started,
    now,
):
    result_groups = db_api.get_groups(course_name, enabled=enabled, started=started, now=now)

    assert len([group.name for group in result_groups]) == len(set([group.name for group in result_groups]))

    groups = [change_timedelta_to_datetime(group) for group in course_deadlines_config.groups]

    if enabled is not None:
        groups = [group for group in groups if group.enabled == enabled]
        for i in range(len(groups)):
            groups[i].tasks = [task for task in groups[i].tasks if task.enabled == enabled]

    if started is not None:
        if started:
            groups = [group for group in groups if group.start <= FIXED_CURRENT_TIME]
        else:
            groups = [group for group in groups if group.start > FIXED_CURRENT_TIME]

    assert result_groups == groups


@pytest.mark.parametrize("course_number", [1, 2])
@pytest.mark.parametrize("enabled", [None, True, False])
@pytest.mark.parametrize("started", [None, True, False])
@pytest.mark.parametrize("now", [FIXED_CURRENT_TIME, None])
def test_get_groups(  # noqa: PLR0913
    db_api_with_two_initialized_courses,
    first_course_deadlines_config,
    second_course_deadlines_config,
    course_number,
    enabled,
    started,
    now,
):
    course_name = (FIRST_COURSE_NAME, SECOND_COURSE_NAME)[course_number - 1]
    course_deadlines_config = (first_course_deadlines_config, second_course_deadlines_config)[course_number - 1]

    check_get_groups(db_api_with_two_initialized_courses, course_name, course_deadlines_config, enabled, started, now)


@pytest.mark.parametrize("config_number", [1, 2, 3])
@pytest.mark.parametrize("enabled", [None, True, False])
@pytest.mark.parametrize("started", [None, True, False])
@pytest.mark.parametrize("now", [FIXED_CURRENT_TIME, None])
def test_get_groups_with_resync(  # noqa: PLR0913
    db_api_with_two_initialized_courses,
    second_course_deadlines_config,
    first_course_deadlines_config_with_changed_order_of_groups,
    first_course_deadlines_config_with_changed_order_of_tasks,
    first_course_updated_ui_config,
    config_number,
    enabled,
    started,
    now,
):
    course_deadlines_config = (
        second_course_deadlines_config,
        first_course_deadlines_config_with_changed_order_of_groups,
        first_course_deadlines_config_with_changed_order_of_tasks,
    )[config_number - 1]

    update_course(
        db_api_with_two_initialized_courses,
        FIRST_COURSE_NAME,
        first_course_updated_ui_config,
        course_deadlines_config,
    )

    check_get_groups(
        db_api_with_two_initialized_courses, FIRST_COURSE_NAME, course_deadlines_config, enabled, started, now
    )


def test_delete_empty_course(db_api_with_two_initialized_courses: DataBaseApi, session: Session) -> None:
    db_api = db_api_with_two_initialized_courses
    course_id = session.query(Course.id).filter_by(name=FIRST_COURSE_NAME).scalar()
    assert session.query(TaskGroup).filter_by(course_id=course_id).count() > 0
    assert session.query(ComplexFormula).filter_by(course_id=course_id).count() > 0
    remaining_task_count = session.query(Task).join(TaskGroup).filter(TaskGroup.course_id != course_id).count()
    remaining_formula_count = (
        session.query(PrimaryFormula).join(ComplexFormula).filter(ComplexFormula.course_id != course_id).count()
    )

    assert db_api.delete_course(FIRST_COURSE_NAME)

    assert db_api.get_course(FIRST_COURSE_NAME) is None
    assert db_api.get_course(SECOND_COURSE_NAME) is not None
    assert session.query(TaskGroup).filter_by(course_id=course_id).count() == 0
    assert session.query(ComplexFormula).filter_by(course_id=course_id).count() == 0
    assert session.query(Task).count() == remaining_task_count
    assert session.query(PrimaryFormula).count() == remaining_formula_count
    assert not db_api.delete_course(FIRST_COURSE_NAME)


@pytest.mark.parametrize("is_admin", [False, True])
def test_delete_course_with_registered_user(
    db_api_with_initialized_first_course: DataBaseApi, session: Session, is_admin: bool
) -> None:
    db_api = db_api_with_initialized_first_course
    db_api.update_or_create_user(TEST_USERNAME, TEST_FIRST_NAME, TEST_LAST_NAME, TEST_RMS_ID, TEST_AUTH_ID)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, is_admin)
    task_count = session.query(Task).count()

    with pytest.raises(CourseNotEmptyError, match="users are already registered"):
        db_api.delete_course(FIRST_COURSE_NAME)

    assert db_api.get_course(FIRST_COURSE_NAME) is not None
    assert db_api.check_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME)
    assert session.query(Task).count() == task_count


def test_edit_course(db_api_with_initialized_first_course, edited_first_course_config, session):
    db_api_with_initialized_first_course.edit_course(edited_first_course_config)

    assert session.query(Course).count() == 1
    course = session.query(Course).one()

    assert_course(
        course,
        registration_secret=edited_first_course_config.registration_secret,
        show_allscores=False,
        status=CourseStatus.IN_PROGRESS,
        gitlab_course_group=edited_first_course_config.gitlab_course_group,
        gitlab_course_public_repo=edited_first_course_config.gitlab_course_public_repo,
        gitlab_course_students_group=edited_first_course_config.gitlab_course_students_group,
        gitlab_default_branch=edited_first_course_config.gitlab_default_branch,
        timezone="Europe/Berlin",
        max_submissions=10,
        submission_penalty=0.1,
    )

    assert_empty_stats(
        db_api_with_initialized_first_course,
        FIRST_COURSE_NAME,
        FIRST_COURSE_EXPECTED_STATS_KEYS,
        FIRST_COURSE_EXPECTED_MAX_SCORE_STARTED,
    )


def test_zero_instance_admin_is_in_db_and_set_admin_status(db_api, session):
    assert session.query(User).count() == 1
    assert session.query(User).one().is_instance_admin

    db_api.set_instance_admin_status(session.query(User).one().username, False)
    assert session.query(User).one().is_instance_admin  # should not be possible to remove last admin

    create_user(db_api)

    assert not session.query(User).filter_by(username=TEST_USERNAME).one().is_instance_admin
    db_api.set_instance_admin_status(TEST_USERNAME, True)
    assert session.query(User).filter_by(username=TEST_USERNAME).one().is_instance_admin
    db_api.set_instance_admin_status(TEST_USERNAME, False)
    assert not session.query(User).filter_by(username=TEST_USERNAME).one().is_instance_admin


def test_update_user_profile(db_api, session):
    create_user(db_api)

    db_api.update_user_profile(TEST_USERNAME, "NewFirstName", "NewLastName")
    updated_user = session.query(User).filter_by(username=TEST_USERNAME).populate_existing().one()

    assert updated_user.first_name == "NewFirstName"
    assert updated_user.last_name == "NewLastName"

    db_api.update_user_profile(TEST_USERNAME, None, "LastName")
    updated_user = session.query(User).filter_by(username=TEST_USERNAME).populate_existing().one()

    assert updated_user.first_name == "NewFirstName"
    assert updated_user.last_name == "LastName"

    db_api.update_user_profile(TEST_USERNAME, "FirstName", None)
    updated_user = session.query(User).filter_by(username=TEST_USERNAME).populate_existing().one()

    assert updated_user.first_name == "FirstName"
    assert updated_user.last_name == "LastName"


def test_grade_config_estimation_with_adding_grade(
    db_api_with_two_initialized_courses,
    first_course_updated_ui_config,
    second_course_deadlines_config,
    second_course_grade_config_with_additional_grade,
    session,
):
    mock_scores = [
        {"percent": 75.0, "large_count": 2, "scores": {}},
        {"percent": 83.2, "large_count": 3, "scores": {}},
        {"percent": 92.7, "large_count": 1, "scores": {}},
        {"percent": 60.4, "large_count": 2, "scores": {}},
        {"percent": 52.8, "large_count": 0, "scores": {}},
    ]
    mock_grades = [4, 5, 2, 4, 2]
    mock_grades_updated = [4, 5, 3, 4, 2]
    grade_config_data = db_api_with_two_initialized_courses.get_grades(SECOND_COURSE_NAME)

    for i, score in enumerate(mock_scores):
        assert grade_config_data.evaluate(score) == mock_grades[i]

    update_course(
        db_api_with_two_initialized_courses,
        SECOND_COURSE_NAME,
        first_course_updated_ui_config,
        second_course_deadlines_config,
        second_course_grade_config_with_additional_grade,
    )

    grade_config_data = db_api_with_two_initialized_courses.get_grades(SECOND_COURSE_NAME)

    for i, score in enumerate(mock_scores):
        assert grade_config_data.evaluate(score) == mock_grades_updated[i]


def test_calculate_and_save_grade_allows_downgrade_in_progress(
    db_api_with_initialized_first_course,
    session,
):
    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    course.status = CourseStatus.IN_PROGRESS
    session.commit()

    create_user(db_api_with_initialized_first_course)
    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    user_on_course = (
        session.query(UserOnCourse)
        .join(User)
        .filter(User.username == TEST_USERNAME, UserOnCourse.course_id == course.id)
        .one()
    )
    user_on_course.final_grade = GRADE_BEFORE_DOWNGRADE
    session.commit()

    row = {"percent": 0, "large_count": 0}
    new_grade = db_api_with_initialized_first_course.calculate_and_save_grade(FIRST_COURSE_NAME, TEST_USERNAME, row)

    assert new_grade == GRADE_AFTER_DOWNGRADE_IN_PROGRESS
    session.expire_all()
    assert (
        session.query(UserOnCourse).filter_by(id=user_on_course.id).one().final_grade
        == GRADE_AFTER_DOWNGRADE_IN_PROGRESS
    )


def test_calculate_and_save_grade_no_downgrade_in_doreshka_and_all_tasks_issued(
    db_api_with_initialized_first_course,
    session,
):
    create_user(db_api_with_initialized_first_course)
    db_api_with_initialized_first_course.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    course = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    user_on_course = (
        session.query(UserOnCourse)
        .join(User)
        .filter(User.username == TEST_USERNAME, UserOnCourse.course_id == course.id)
        .one()
    )

    row = {"percent": 0, "large_count": 0}

    course.status = CourseStatus.DORESHKA
    user_on_course.final_grade = GRADE_FROZEN_VALUE
    session.commit()
    new_grade = db_api_with_initialized_first_course.calculate_and_save_grade(FIRST_COURSE_NAME, TEST_USERNAME, row)
    assert new_grade == GRADE_FROZEN_VALUE

    course.status = CourseStatus.ALL_TASKS_ISSUED
    user_on_course.final_grade = GRADE_FROZEN_VALUE
    session.commit()
    new_grade = db_api_with_initialized_first_course.calculate_and_save_grade(FIRST_COURSE_NAME, TEST_USERNAME, row)
    assert new_grade == GRADE_FROZEN_VALUE


def test_grade_config_estimation_with_removing_grade(
    db_api_with_two_initialized_courses,
    first_course_updated_ui_config,
    second_course_deadlines_config,
    second_course_grade_config,
    second_course_grade_config_with_additional_grade,
    session,
):
    update_course(
        db_api_with_two_initialized_courses,
        SECOND_COURSE_NAME,
        first_course_updated_ui_config,
        second_course_deadlines_config,
        second_course_grade_config_with_additional_grade,
    )

    mock_scores = [
        {"percent": 75.0, "large_count": 2, "scores": {}},
        {"percent": 83.2, "large_count": 3, "scores": {}},
        {"percent": 92.7, "large_count": 1, "scores": {}},
        {"percent": 60.4, "large_count": 2, "scores": {}},
        {"percent": 52.8, "large_count": 0, "scores": {}},
    ]
    mock_grades = [4, 5, 3, 4, 2]
    mock_grades_updated = [4, 5, 2, 4, 2]
    grade_config_data = db_api_with_two_initialized_courses.get_grades(SECOND_COURSE_NAME)

    for i, score in enumerate(mock_scores):
        assert grade_config_data.evaluate(score) == mock_grades[i]

    update_course(
        db_api_with_two_initialized_courses,
        SECOND_COURSE_NAME,
        first_course_updated_ui_config,
        second_course_deadlines_config,
        second_course_grade_config,
    )

    grade_config_data = db_api_with_two_initialized_courses.get_grades(SECOND_COURSE_NAME)

    for i, score in enumerate(mock_scores):
        assert grade_config_data.evaluate(score) == mock_grades_updated[i]


@pytest.mark.parametrize(
    "method_name, method_kwargs",
    [
        ("get_all_scores_with_names", {"course_name": FIRST_COURSE_NAME}),
        ("recalculate_all_grades", {"course_name": FIRST_COURSE_NAME}),
        ("get_stats", {"course_name": FIRST_COURSE_NAME}),
        ("get_groups", {"course_name": FIRST_COURSE_NAME, "enabled": True, "started": True}),
        ("get_user_courses_names_with_statuses", {"username": TEST_USERNAME_1}),
        ("get_visible_courses", {"username": TEST_USERNAME_1, "is_instance_admin": False}),
        ("get_visible_courses", {"username": "instance_admin", "is_instance_admin": True}),
    ],
)
def test_constant_queries(  # noqa: PLR0913
    db_api_with_initialized_first_course,
    second_course_config,
    second_course_deadlines_config,
    second_course_grade_config,
    session,
    engine,
    method_name,
    method_kwargs,
):
    """Query count must not grow with entity count (students or courses)."""
    db_api = db_api_with_initialized_first_course
    method = getattr(db_api, method_name)

    # Setup 1st course and 1st student
    course1 = session.query(Course).filter_by(name=FIRST_COURSE_NAME).one()
    course1.status = CourseStatus.IN_PROGRESS
    session.commit()

    create_user(db_api, STUDENT_1)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME_1, True)
    db_api.store_score(FIRST_COURSE_NAME, STUDENT_1.username, "task_0_0", update_func(1))

    with query_counter(engine) as counter:
        method(**method_kwargs)
    queries_initial = counter.value

    # Setup 2nd course
    create_course(db_api, second_course_config, second_course_deadlines_config, second_course_grade_config)
    course2 = session.query(Course).filter_by(name=SECOND_COURSE_NAME).one()
    course2.status = CourseStatus.IN_PROGRESS
    session.commit()

    # Register 1st student on 2nd course
    db_api.sync_user_on_course(SECOND_COURSE_NAME, TEST_USERNAME_1, True)
    db_api.store_score(SECOND_COURSE_NAME, STUDENT_1.username, "task_0_0", update_func(1))

    # Setup 2nd student and register on both courses
    create_user(db_api, STUDENT_2)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME_2, True)
    db_api.store_score(FIRST_COURSE_NAME, STUDENT_2.username, "task_0_0", update_func(1))
    db_api.sync_user_on_course(SECOND_COURSE_NAME, TEST_USERNAME_2, True)
    db_api.store_score(SECOND_COURSE_NAME, STUDENT_2.username, "task_0_0", update_func(1))

    with query_counter(engine) as counter:
        method(**method_kwargs)
    queries_scaled = counter.value

    assert queries_initial == queries_scaled


def _with_min_score(deadlines_config: ManytaskDeadlinesConfig, task_name: str, min_score: int):
    config = deadlines_config.model_copy(deep=True)
    for group in config.schedule:
        for task in group.tasks:
            if task.name == task_name:
                task.min_score = min_score
    return config


def _set_value(value: int):
    return lambda _flags, _old_score: value


def test_store_score_marks_large_task_solved(
    db_api_with_initialized_first_course, first_course_deadlines_config, first_course_grade_config
):
    db_api = db_api_with_initialized_first_course
    ui_config = ManytaskUiConfig(task_url_template="https://gitlab.test.com/test/$GROUP_NAME/$TASK_NAME")
    large_task = "task_5_0"

    update_course(
        db_api,
        FIRST_COURSE_NAME,
        ui_config,
        _with_min_score(first_course_deadlines_config, large_task, 30),
        first_course_grade_config,
    )
    create_user(db_api, STUDENT_1)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, STUDENT_1.username, False)
    create_user(db_api, STUDENT_2)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, STUDENT_2.username, False)

    # below min_score: not solved; regular tasks are never marked
    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME_1, large_task, _set_value(20))
    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME_1, "task_0_0", _set_value(1))
    assert db_api.get_solved_tasks(FIRST_COURSE_NAME, TEST_USERNAME_1) == set()

    # reaches min_score: solved
    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME_1, large_task, _set_value(30))
    assert db_api.get_solved_tasks(FIRST_COURSE_NAME, TEST_USERNAME_1) == {large_task}

    # raise min_score: already solved task stays solved, new submissions can't solve it anymore
    update_course(
        db_api,
        FIRST_COURSE_NAME,
        ui_config,
        _with_min_score(first_course_deadlines_config, large_task, 10000),
        first_course_grade_config,
    )
    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME_2, large_task, _set_value(50))
    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME_1, large_task, _set_value(25))  # e.g. reduced by admin

    assert db_api.get_solved_tasks(FIRST_COURSE_NAME, TEST_USERNAME_1) == {large_task}
    assert db_api.get_solved_tasks(FIRST_COURSE_NAME, TEST_USERNAME_2) == set()

    all_scores = db_api.get_all_scores_with_names(FIRST_COURSE_NAME)
    assert all_scores[TEST_USERNAME_1].task_scores[large_task] == TaskScore(score=25, is_solved=True)
    assert all_scores[TEST_USERNAME_2].task_scores[large_task] == TaskScore(score=50, is_solved=False)
    assert all_scores[TEST_USERNAME_1].count_solved_large_tasks([large_task]) == 1
    assert all_scores[TEST_USERNAME_2].count_solved_large_tasks([large_task]) == 0


def test_store_zero_score_does_not_mark_large_task_solved(db_api_with_initialized_first_course):
    db_api = db_api_with_initialized_first_course
    create_user(db_api)
    db_api.sync_user_on_course(FIRST_COURSE_NAME, TEST_USERNAME, False)

    # task_5_0 is large with min_score 0: zero score must not be remembered as solved
    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_5_0", _set_value(0))
    assert db_api.get_solved_tasks(FIRST_COURSE_NAME, TEST_USERNAME) == set()

    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_5_0", _set_value(1))
    assert db_api.get_solved_tasks(FIRST_COURSE_NAME, TEST_USERNAME) == {"task_5_0"}


def _assert_original_receipt(first: Response, retry: Response) -> None:
    assert retry.status_code == HTTPStatus.OK
    assert retry.json["score"] == first.json["score"]
    assert retry.json["verdict"] == first.json["verdict"]
    for field in ("commit_time", "submit_time"):
        assert datetime.fromisoformat(retry.json[field]) == datetime.fromisoformat(first.json[field])


@pytest.fixture
def registered_run_id(submission_app: Any, session: Session) -> int:
    db = submission_app.storage_api
    user = session.query(User).filter_by(username=TEST_USERNAME).one()
    push_id = db.register_submission_push(
        ProviderPush("gitlab", "event-score", "repo-1", "a" * 40, "b" * 40, FIRST_COURSE_NAME, user.rms_id)
    )
    return db.start_submission_run(push_id, RunRegistration("job", ("task_0_0",), "config-1", "0.5"))


@pytest.mark.parametrize(
    ("first", "retry", "expected_status"),
    [
        ("0.5", "0.5", HTTPStatus.OK),
        ("0.5", "0.50", HTTPStatus.OK),
        ("0.5", "0.25", HTTPStatus.CONFLICT),
        ("0.5", "50", HTTPStatus.CONFLICT),
        ("50", "0.25", HTTPStatus.CONFLICT),
        ("50", "+050", HTTPStatus.OK),
        (None, None, HTTPStatus.OK),
        (None, "100", HTTPStatus.CONFLICT),
    ],
)
def test_versioned_retry_after_maximum_changes(
    submission_app: Any,
    session: Session,
    registered_run_id: int,
    first: str | None,
    retry: str | None,
    expected_status: HTTPStatus,
) -> None:
    task = session.query(Task).filter_by(name="task_0_0").one()
    task.score = 100
    session.commit()
    accepted = _post_submission(submission_app, score=first, run_id=registered_run_id)
    assert accepted.status_code == HTTPStatus.OK
    original_points = 100 if first is None else 50
    assert accepted.json["score"] == original_points

    task.score = 200
    session.commit()
    manual_score = 65
    submission_app.storage_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME, task.name, lambda *_: manual_score)
    retried = _post_submission(submission_app, score=retry, run_id=registered_run_id)
    assert retried.status_code == expected_status
    if expected_status == HTTPStatus.OK:
        _assert_original_receipt(accepted, retried)
    session.expire_all()
    assert session.query(Submission).one().score == original_points
    assert session.query(Grade).one().score == manual_score


def test_versioned_retry_preserves_failure(submission_app: Any, session: Session, registered_run_id: int) -> None:
    first = _post_submission(submission_app, verdict="FAIL", score="unavailable", run_id=registered_run_id)
    retry = _post_submission(submission_app, verdict="FAIL", run_id=registered_run_id)
    assert first.status_code == HTTPStatus.OK
    _assert_original_receipt(first, retry)
    assert _post_submission(submission_app, score="0", run_id=registered_run_id).status_code == HTTPStatus.CONFLICT
    assert session.query(Submission).one().score_input is None
    assert session.query(Grade).count() == 0


def test_retry_of_report_stored_before_score_input_migration(
    submission_app: Any, session: Session, registered_run_id: int
) -> None:
    accepted = _post_submission(submission_app, score="50", run_id=registered_run_id)
    assert accepted.status_code == HTTPStatus.OK
    migration = import_module("manytask.migrations.versions.d2a3a72e6a2b_submission_score_input")
    with Operations.context(MigrationContext.configure(session.connection())):
        migration.downgrade()
        migration.upgrade()
    session.expire_all()
    assert session.query(Submission).one().score_input is None
    retry = _post_submission(submission_app, score="50", run_id=registered_run_id)
    _assert_original_receipt(accepted, retry)
    assert _post_submission(submission_app, score="51", run_id=registered_run_id).status_code == HTTPStatus.CONFLICT


def test_versioned_report_deduplication_and_run_scope(submission_app: Any, session: Session) -> None:
    first_score, manual_score, next_score = 50, 65, 80
    expected_attempts = 2
    db_api = submission_app.storage_api
    rms_id = session.query(User).filter_by(username=TEST_USERNAME).one().rms_id
    push = ProviderPush("gitlab", "event-abc", "repo-1", "a" * 40, "b" * 40, FIRST_COURSE_NAME, rms_id)
    push_id = db_api.register_submission_push(push)
    assert db_api.register_submission_push(push) == push_id
    with pytest.raises(SubmissionConflict):
        db_api.register_submission_push(replace(push, repository_id="repo-2"))

    registration = RunRegistration("pipeline-job-1", ("task_0_0",), "config-1", "0.5")
    run_id = db_api.start_submission_run(push_id, registration)
    assert db_api.start_submission_run(push_id, registration) == run_id
    rejected = _post_submission(submission_app, score=str(first_score), run_id=run_id, task_name="task_0_1")
    assert rejected.status_code == HTTPStatus.FORBIDDEN
    accepted = _post_submission(submission_app, score=str(first_score), run_id=run_id)
    assert accepted.status_code == HTTPStatus.OK
    assert accepted.json["score"] == first_score

    db_api.store_score(FIRST_COURSE_NAME, TEST_USERNAME, "task_0_0", lambda *_: manual_score)
    retried = _post_submission(submission_app, score=str(first_score), run_id=run_id)
    assert retried.json["score"] == first_score
    session.expire_all()
    assert session.query(Grade).one().score == manual_score
    assert session.query(Submission).count() == 1
    assert _post_submission(submission_app, score="51", run_id=run_id).status_code == HTTPStatus.CONFLICT

    rerun_id = db_api.start_submission_run(push_id, replace(registration, provider_run_id="pipeline-job-2"))
    response = _post_submission(submission_app, score=str(next_score), run_id=rerun_id)
    assert response.status_code == HTTPStatus.OK
    assert response.json["score"] == next_score
    assert session.query(Submission).count() == expected_attempts
