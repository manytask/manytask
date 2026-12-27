import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Type, TypeVar, cast
from zoneinfo import ZoneInfo

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from psycopg2.errors import DuplicateColumn, DuplicateTable, UniqueViolation
from pydantic import AnyUrl
from sqlalchemy import Row, Select, and_, create_engine, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, NoResultFound, ProgrammingError
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker
from sqlalchemy.sql.functions import coalesce, func

from . import models
from .abstract import (
    CourseAccessUser,
    CourseListEntry,
    StorageApi,
    StoredUser,
    StudentCourseScores,
    SubmissionReport,
    TaskScore,
)
from .config import (
    ManytaskConfig,
    ManytaskDeadlinesConfig,
    ManytaskFinalGradeConfig,
    ManytaskGroupConfig,
    ManytaskTaskConfig,
)
from .course import Course as AppCourse
from .course import CourseConfig as AppCourseConfig
from .course import (
    CourseStatus,
    ProtectedBranchSettings,
    resolve_effective_ci_config_path,
    resolve_effective_protected_branches,
)
from .models import (
    ROLE_COURSE_ADMIN,
    ROLE_INSTANCE_ADMIN,
    ROLE_NAMESPACE_ADMIN,
    ROLE_PROGRAM_MANAGER,
    Course,
    Deadline,
    Grade,
    Task,
    TaskGroup,
    User,
    UserOnCourse,
)
from .submission_contract import (
    ArchiveObject,
    ArchiveState,
    ProviderPush,
    RunRegistration,
    SubmissionArchive,
    SubmissionConflict,
    SubmissionReceipt,
    SubmissionScopeError,
)
from .utils.generic import calculate_percent
from .verdict import SubmissionVerdict

ModelType = TypeVar("ModelType", bound=models.Base)

logger = logging.getLogger(__name__)
UNBOUND_INSTANCE_ADMIN_RMS_ID = "-1"
UNBOUND_INSTANCE_ADMIN_AUTH_ID = -1


class TaskDisabledError(Exception):
    pass


class UserIdentityConflictError(Exception):
    """A username already belongs to a different authentication account."""


class CourseNotEmptyError(Exception):
    """A course cannot be deleted while users are registered on it."""


class NamespaceNotEmptyError(ValueError):
    """A namespace still contains courses and cannot be deleted."""


def calculate_effective_grade(
    course_status: CourseStatus,
    grades_config: ManytaskFinalGradeConfig,
    student_scores_data: dict[str, Any],
    saved_grade: int | None,
) -> int:
    """Calculate effective grade for a student. Pure function, no DB access.

    Logic:
    1. If course is FINISHED, return saved grade (frozen).
    2. Calculate grade from scores using grades_config.evaluate().
    3. In DORESHKA: cap at 3, then take max(saved, capped) to prevent downgrade.
    4. In ALL_TASKS_ISSUED: take max(saved, calculated) to prevent downgrade.
    5. Otherwise (IN_PROGRESS): return calculated grade as-is (downgrade allowed).
    """
    if course_status == CourseStatus.FINISHED:
        return saved_grade if saved_grade is not None else 0

    try:
        calculated_grade = grades_config.evaluate(student_scores_data)
        if calculated_grade is None:
            calculated_grade = 0
    except ValueError:
        calculated_grade = 0

    freeze_statuses = {CourseStatus.DORESHKA, CourseStatus.ALL_TASKS_ISSUED}

    if course_status in freeze_statuses:
        capped_grade = calculated_grade
        if course_status == CourseStatus.DORESHKA:
            capped_grade = min(calculated_grade, 3)

        if saved_grade is not None:
            return max(saved_grade, capped_grade)
        return capped_grade

    return calculated_grade


def _protected_branches_key(branches: Iterable[Any]) -> dict[str, tuple[Any, Any, Any]]:
    """Order-insensitive comparison key: branch name -> (push, merge, allow_force_push)."""
    result = {}
    for branch in branches:
        if isinstance(branch, dict):
            result[branch["name"]] = (
                branch["push_access_level"],
                branch["merge_access_level"],
                branch["allow_force_push"],
            )
        else:
            result[branch.name] = (branch.push_access_level, branch.merge_access_level, branch.allow_force_push)
    return result


def _rms_settings_changed(
    stored_ci_config_path: Optional[str],
    stored_protected_branches: Optional[list[dict[str, Any]]],
    new_ci_config_path: str,
    new_protected_branches: list[ProtectedBranchSettings],
) -> bool:
    if stored_ci_config_path != new_ci_config_path:
        return True
    return _protected_branches_key(stored_protected_branches or []) != _protected_branches_key(new_protected_branches)


@dataclass
class DatabaseConfig:
    """Configuration for Database connection and settings."""

    database_url: str
    instance_admin_username: str
    apply_migrations: bool = False
    session_factory: Optional[Callable[[], Session]] = None


class DataBaseApi(StorageApi):
    """Class for interacting with a database with the StorageApi functionality"""

    DEFAULT_ALEMBIC_PATH = Path(__file__).parent / "alembic.ini"

    def __init__(
        self,
        config: DatabaseConfig,
    ):
        """Initialize Database connection with configuration.

        :param config: DatabaseConfig instance containing all necessary settings
        """
        logger.info("Initializing database storage for instance_admin=%s", config.instance_admin_username)
        self.database_url = config.database_url
        self.apply_migrations = config.apply_migrations

        self.engine = create_engine(self.database_url, echo=False)

        if config.session_factory is None:
            self._session_create: Callable[[], Session] = sessionmaker(bind=self.engine)
        else:
            self._session_create = config.session_factory

        if self._check_pending_migrations(self.database_url):
            if self.apply_migrations:
                self._apply_migrations(self.database_url)
            else:
                logger.error("There are pending migrations that have not been applied")

        # Create the zero-instance admin user if it does not exist
        with self._session_create() as session:
            self._update_or_create(
                session,
                models.User,
                username=config.instance_admin_username,
                defaults={"is_instance_admin": True},
                create_defaults={
                    "first_name": "Instance",
                    "last_name": "Admin",
                    "rms_id": UNBOUND_INSTANCE_ADMIN_RMS_ID,
                    "auth_id": UNBOUND_INSTANCE_ADMIN_AUTH_ID,
                },
            )
            session.commit()
            logger.info("Initialized instance admin user=%s", config.instance_admin_username)

    def get_scores(
        self,
        course_name: str,
        username: str,
    ) -> dict[str, int]:
        """Method for getting all user scores

        :param course_name: course name
        :param username: student username

        :return: dict with the names of tasks and their scores
        """

        with self._session_create() as session:
            grades = self._get_scores(session, course_name, username, enabled=True, started=True, only_bonus=False)

            if grades is None:
                return {}

            scores: dict[str, int] = {}
            for grade in grades:
                scores[grade.task.name] = grade.score

        return scores

    def get_solved_tasks(self, course_name: str, username: str) -> set[str]:
        """Names of the user's enabled and started tasks marked as `is_solved`."""

        with self._session_create() as session:
            grades = self._get_scores(session, course_name, username, enabled=True, started=True, only_bonus=False)
            if grades is None:
                return set()
            return {grade.task.name for grade in grades if grade.is_solved}

    def get_bonus_score(
        self,
        course_name: str,
        username: str,
    ) -> int:
        """Method for getting user's total bonus score

        :param course_name: course name
        :param username: student username

        :return: user's total bonus score
        """

        with self._session_create() as session:
            grades = self._get_scores(session, course_name, username, enabled=True, started=True, only_bonus=True)

        if grades is None:
            return 0

        return sum([grade.score for grade in grades])

    @staticmethod
    def _to_stored_user(user: models.User) -> StoredUser:
        return StoredUser(
            username=user.username,
            first_name=user.first_name,
            last_name=user.last_name,
            rms_id=user.rms_id,
            auth_id=user.auth_id,
            user_id=user.id,
            instance_admin=user.is_instance_admin,
        )

    def get_stored_user_by_username(
        self,
        username: str,
    ) -> StoredUser:
        """Method for getting user's stored data

        :param username: user name

        :return: created or received StoredUser object
        """

        with self._session_create() as session:
            user = self._get(
                session,
                models.User,
                username=username,
            )

            return self._to_stored_user(user)

    def get_stored_user_by_rms_id(
        self,
        rms_id: str,
    ) -> StoredUser | None:
        """Method for getting user's stored data
        :param rms_id: gitlab or sourcecraft user id
        :return: StoredUser object if exist else None
        """

        with self._session_create() as session:
            try:
                user = self._get(
                    session,
                    models.User,
                    rms_id=rms_id,
                )

                return self._to_stored_user(user)

            except NoResultFound:
                return None

    def get_stored_user_by_auth_id(
        self,
        auth_id: int,
    ) -> StoredUser | None:
        """Method for getting user's stored data
        :param auth_id: autho provider id (gitlab or yauid)
        :return: StoredUser object if exist else None
        """

        with self._session_create() as session:
            try:
                user = self._get(
                    session,
                    models.User,
                    auth_id=auth_id,
                )

                return self._to_stored_user(user)

            except NoResultFound:
                return None

    def get_stored_user_by_db_id(
        self,
        db_id: int,
    ) -> StoredUser | None:
        """Method for getting user's stored data by database ID
        :param db_id: Database User.id
        :return: StoredUser object if exist else None
        """

        with self._session_create() as session:
            try:
                user = self._get(
                    session,
                    models.User,
                    id=db_id,
                )

                return self._to_stored_user(user)

            except NoResultFound:
                return None

    def check_if_instance_admin(
        self,
        username: str,
    ) -> bool:
        """Method for checking user's admin status

        :param username: user name

        :return: if the user is an admin on any course
        """
        logger.debug("Checking instance admin status for user '%s'", username)

        with self._session_create() as session:
            try:
                user = self._get(session, models.User, username=username)
                is_admin = user.is_instance_admin
                logger.info("User '%s' instance admin status: %s", username, is_admin)
                return is_admin
            except NoResultFound as e:
                logger.info("No user found with username '%s' when checking admin status: %s", username, e)
                return False

    def check_if_course_admin(
        self,
        course_name: str,
        username: str,
    ) -> bool:
        """Method for checking user's admin status

        A user is considered a course admin if any of the following holds:
        - the user is an instance admin;
        - the user has a namespace_admin membership in the course's namespace;
        - the user has the course admin flag set for this course.

        :param course_name: course name
        :param username: user name

        :return: if the user is an admin on the course
        """

        admin_levels = {ROLE_INSTANCE_ADMIN, ROLE_NAMESPACE_ADMIN, ROLE_COURSE_ADMIN}
        return any(
            access_user.username == username and bool(admin_levels.intersection(access_user.access_levels))
            for access_user in self.get_course_access_users(course_name)
        )

    def sync_user_on_course(self, course_name: str, username: str, course_admin: bool) -> None:
        """Ensure course membership, optionally granting explicit course admin rights.

        :param course_name: course name
        :param username: user name
        :param course_admin: explicit grant, such as enrollment with the course
            admin secret; inherited instance or namespace rights do not belong here
        """

        logger.info("Syncing course membership course=%s user=%s course_admin=%s", course_name, username, course_admin)
        with self._session_create() as session:
            course = self._get(session, models.Course, name=course_name)
            user_on_course = self._get_or_create_user_on_course(session, username, course)
            user_on_course.is_course_admin = user_on_course.is_course_admin or course_admin

            session.commit()
            logger.info("Synced course membership course=%s user=%s", course_name, username)

    def get_all_scores_with_names(
        self, course_name: str, *, username: str | None = None
    ) -> dict[str, StudentCourseScores]:
        """Get all users' scores with names and grade data for the given course.

        Returns:
            dict mapping username to a StudentCourseScores object.

        Every user with any kind of admin access (instance admin, namespace admin,
        program manager, or course admin) is included but flagged via
        :attr:`StudentCourseScores.is_admin`, so callers can hide or gray them out
        depending on who is viewing the table.
        """

        with self._session_create() as session:
            course = self._get(session, models.Course, name=course_name)
            namespace_id = course.namespace_id

            admin_namespace_subquery = None
            if namespace_id is not None:
                admin_namespace_subquery = select(models.UserOnNamespace.user_id).where(
                    models.UserOnNamespace.namespace_id == namespace_id,
                    models.UserOnNamespace.role.in_(
                        (
                            models.UserOnNamespaceRole.NAMESPACE_ADMIN,
                            models.UserOnNamespaceRole.PROGRAM_MANAGER,
                        )
                    ),
                )

            statement = (
                select(
                    User.id.label("user_id"),
                    User.username,
                    User.first_name,
                    User.last_name,
                    User.is_instance_admin,
                    UserOnCourse.is_course_admin,
                    Task.name.label("task_name"),
                    coalesce(Grade.score, 0).label("score"),
                    coalesce(Grade.is_solved, False).label("is_solved"),
                    UserOnCourse.final_grade,
                    UserOnCourse.final_grade_override,
                    UserOnCourse.comment,
                )
                .join(UserOnCourse, UserOnCourse.user_id == User.id)
                .join(Course, Course.id == UserOnCourse.course_id)
                .outerjoin(Grade, (Grade.user_on_course_id == UserOnCourse.id))
                .outerjoin(Grade.task)
                .outerjoin(Task.group)
                .where(
                    Course.name == course_name,
                )
            )

            if username is not None:
                statement = statement.where(User.username == username)
            rows = session.execute(statement).all()

            admin_user_ids: set[int] = set()
            if admin_namespace_subquery is not None:
                admin_user_ids = set(session.execute(admin_namespace_subquery).scalars().all())

            scores_and_names: dict[str, StudentCourseScores] = {}

            for row in rows:
                student = scores_and_names.get(row.username)
                if student is None:
                    is_admin = bool(row.is_instance_admin) or bool(row.is_course_admin) or row.user_id in admin_user_ids
                    student = StudentCourseScores(
                        username=row.username,
                        first_name=row.first_name,
                        last_name=row.last_name,
                        final_grade=row.final_grade,
                        final_grade_override=row.final_grade_override,
                        comment=row.comment,
                        is_admin=is_admin,
                    )
                    scores_and_names[row.username] = student
                if row.task_name is not None:
                    student.task_scores[row.task_name] = TaskScore(score=row.score, is_solved=row.is_solved)

            return scores_and_names

    @staticmethod
    def _build_grades_config(course: models.Course) -> ManytaskFinalGradeConfig:
        grades: dict[int, list[dict[Path, int | float]]] = {}
        for grade in course.course_grades:
            formulas = []
            for f in grade.primary_formulas.all():
                f.primary_formula
                formulas.append({Path(k): v for k, v in f.primary_formula.items()})

            grades[grade.grade] = formulas

        grades_order = sorted(list(grades.keys()), reverse=True)
        return ManytaskFinalGradeConfig(grades=grades, grades_order=grades_order)

    def get_grades(self, course_name: str) -> ManytaskFinalGradeConfig:
        """Method for getting config with grades for the course

        :param course_name: course name

        :return: dict with list of possible criterions for each grade
        """

        with self._session_create() as session:
            course = DataBaseApi._get(session, models.Course, name=course_name)
            return DataBaseApi._build_grades_config(course)

    def get_stats(self, course_name: str) -> dict[str, float]:
        """Method for getting stats of all tasks

        Excludes users with PROGRAM_MANAGER role from statistics.

        :param course_name: course name

        :return: dict with the names of tasks and their stats
        """

        with self._session_create() as session:
            course = self._get(session, models.Course, name=course_name)
            namespace_id = course.namespace_id

            program_managers_subquery = None
            if namespace_id is not None:
                program_managers_subquery = select(models.UserOnNamespace.user_id).where(
                    models.UserOnNamespace.namespace_id == namespace_id,
                    models.UserOnNamespace.role == models.UserOnNamespaceRole.PROGRAM_MANAGER,
                )

            users_count_query = (
                session.query(func.count(UserOnCourse.id))
                .join(Course, Course.id == UserOnCourse.course_id)
                .filter(Course.name == course_name)
            )
            if program_managers_subquery is not None:
                users_count_query = users_count_query.filter(~UserOnCourse.user_id.in_(program_managers_subquery))
            users_on_courses_count = users_count_query.scalar()

            # fmt: off
            return {
                task_name: (
                    submits_count / users_on_courses_count
                    if users_on_courses_count > 0
                    else 0
                )
                for task_id, task_name, submits_count in
                self._get_tasks_submits_count(session, course_name, program_managers_subquery)
            }
            # fmt: on

    def store_score(
        self,
        course_name: str,
        username: str,
        task_name: str,
        update_fn: Callable[..., Any],
        *,
        is_solved: bool | None = None,
    ) -> int:
        """Method for storing user's task score

        :param course_name: course name
        :param username: user name
        :param task_name: task name
        :param update_fn: function for updating the score
        :param is_solved: explicit solved status; otherwise preserve completion earned by large tasks

        :return: saved score
        """
        logger.info(
            "Attempting to store score for user '%s' in course '%s' task '%s'", username, course_name, task_name
        )

        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                user_on_course = self._get_user_on_course(session, username, course, for_update=True)

                try:
                    task = self._get_task_by_name_and_course_id(session, task_name, course.id)
                except NoResultFound:
                    logger.warning("Task '%s' not found in course '%s'", task_name, course_name)
                    return 0

                grade = self._get_or_create_sfu_grade(session, user_on_course.id, task.id)
                new_score = self._update_grade(grade, task, update_fn, is_solved=is_solved)

                session.commit()
                logger.info(
                    "Setting score to %d for user_id=%s (username=%s) on task=%s",
                    new_score,
                    user_on_course.user.id,
                    user_on_course.user.username,
                    task_name,
                )
                return new_score

            except Exception as e:
                session.rollback()
                logger.error("Failed to update score for '%s' on '%s': %s", username, task_name, str(e))
                raise

    @staticmethod
    def _update_grade(
        grade: models.Grade,
        task: models.Task,
        update_fn: Callable[..., Any],
        *,
        is_solved: bool | None = None,
    ) -> int:
        new_score: int = update_fn("", grade.score)
        if is_solved is not None:
            grade.is_solved = is_solved
        elif new_score != grade.score and task.is_large and new_score > 0 and new_score >= task.min_score:
            # Preserve completion earned under an earlier min_score unless explicitly overridden.
            grade.is_solved = True
        grade.score = new_score
        grade.last_submit_date = datetime.now(timezone.utc)
        return new_score

    def register_submission_push(self, push: ProviderPush) -> int:
        """Register trusted provider metadata against the existing course enrollment."""
        with self._session_create() as session, session.begin():
            course = self._get(session, models.Course, name=push.course_name)
            if course.status == CourseStatus.FINISHED:
                raise SubmissionScopeError("The course is finished")
            user = self._get(session, models.User, rms_id=push.rms_user_id)
            enrollment = self._get_user_on_course(session, user.username, course, for_update=True)
            values = {
                "provider": push.provider,
                "event_id": push.event_id,
                "repository_id": push.repository_id,
                "revision_sha": push.revision_sha,
                "before_sha": push.before_sha,
                "user_on_course_id": enrollment.id,
            }
            statement = (
                insert(models.SubmissionPush)
                .values(**values)
                .on_conflict_do_nothing(constraint="uq_submission_pushes_provider_event")
            )
            session.execute(statement)
            record = (
                session.query(models.SubmissionPush).filter_by(provider=push.provider, event_id=push.event_id).one()
            )
            if any(getattr(record, field) != value for field, value in values.items()):
                raise SubmissionConflict("Provider push key already identifies a different push")
            return record.id

    @staticmethod
    def _submission_archive(push: models.SubmissionPush) -> SubmissionArchive:
        archive = None
        state = ArchiveState(push.archive_state)
        if state is ArchiveState.READY:
            assert push.archive_key and push.archive_sha256 and push.archive_size and push.archive_manifest
            archive = ArchiveObject(push.archive_key, push.archive_sha256, push.archive_size, push.archive_manifest)
        return SubmissionArchive(push.id, push.revision_sha, state, archive)

    def get_submission_archive(self, push_id: int) -> SubmissionArchive:
        with self._session_create() as session:
            return self._submission_archive(self._get(session, models.SubmissionPush, id=push_id))

    def store_submission_archive(
        self, push_id: int, state: ArchiveState, archive: ArchiveObject | None = None
    ) -> SubmissionArchive:
        if (state is ArchiveState.READY) != (archive is not None):
            raise ValueError("A ready snapshot requires verified archive metadata")
        with self._session_create() as session, session.begin():
            push = session.query(models.SubmissionPush).filter_by(id=push_id).with_for_update().one()
            if push.archive_state == ArchiveState.READY:
                existing = self._submission_archive(push)
                if archive is not None and archive != existing.object:
                    raise SubmissionConflict("The push already has a different archive")
                return existing
            push.archive_state = state
            if archive is not None:
                push.archive_key = archive.key
                push.archive_sha256 = archive.sha256
                push.archive_size = archive.size
                push.archive_manifest = archive.manifest
            return self._submission_archive(push)

    def start_submission_run(self, push_id: int, registration: RunRegistration) -> int:
        """Reserve the set of tasks once per CI run, independent of delivery retries."""
        with self._session_create() as session, session.begin():
            push = session.query(models.SubmissionPush).filter_by(id=push_id).with_for_update().one()
            values = asdict(registration)
            values["tasks"] = list(registration.tasks)
            run = (
                session.query(models.SubmissionRun)
                .filter_by(push_id=push.id, provider_run_id=registration.provider_run_id)
                .one_or_none()
            )
            if run is None:
                run = models.SubmissionRun(push_id=push.id, **values)
                session.add(run)
                session.flush()
            elif any(getattr(run, field) != value for field, value in values.items()):
                raise SubmissionConflict("Provider run key already identifies a different run")
            return run.id

    @staticmethod
    def _find_submission_retry(
        session: Session, enrollment_id: int, task: models.Task, submission: SubmissionReport
    ) -> SubmissionReceipt | None:
        if submission.run_id is None:
            return None
        run = session.scalar(
            select(models.SubmissionRun)
            .join(models.SubmissionPush, models.SubmissionRun.push_id == models.SubmissionPush.id)
            .where(
                models.SubmissionRun.id == submission.run_id, models.SubmissionPush.user_on_course_id == enrollment_id
            )
        )
        if run is None or task.name not in run.tasks:
            raise SubmissionScopeError("The run does not accept results for this enrollment and task")
        previous = session.scalar(select(models.Submission).filter_by(run_id=run.id, task_id=task.id))
        if previous is None:
            return None
        if previous.verdict != submission.verdict.value or previous.score != submission.score:
            raise SubmissionConflict("A different result was already accepted for this run and task")
        assert previous.response_score is not None
        return SubmissionReceipt(
            previous.response_score, previous.submit_time, SubmissionVerdict(previous.verdict), inserted=False
        )

    def store_submission(
        self,
        course_name: str,
        username: str,
        task_name: str,
        submission: SubmissionReport,
        update_fn: Callable[..., Any] | None = None,
    ) -> SubmissionReceipt:
        """Keep every attempt; only OK can update Grade, in the same transaction.

        Membership must already exist. Task lookup is scoped to that course.
        """
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                user_on_course = self._get_user_on_course(session, username, course, for_update=True)
                task = self._get_task_by_name_and_course_id(session, task_name, course.id)
                retry = self._find_submission_retry(session, user_on_course.id, task, submission)
                if retry is not None:
                    return retry
                if submission.verdict is SubmissionVerdict.OK:
                    if update_fn is None:
                        raise ValueError("OK submissions require a score update function")
                    grade = self._get_or_create_sfu_grade(session, user_on_course.id, task.id)
                    final_score = self._update_grade(grade, task, update_fn)
                else:
                    previous_grade = (
                        session.query(models.Grade)
                        .filter_by(user_on_course_id=user_on_course.id, task_id=task.id)
                        .one_or_none()
                    )
                    final_score = previous_grade.score if previous_grade else 0
                session.add(
                    models.Submission(
                        user_on_course_id=user_on_course.id,
                        task_id=task.id,
                        verdict=submission.verdict.value,
                        score=submission.score,
                        applied_score=final_score if submission.verdict is SubmissionVerdict.OK else None,
                        submit_time=submission.submit_time,
                        run_id=submission.run_id,
                        response_score=final_score if submission.run_id is not None else None,
                    )
                )
                session.commit()
                logger.info(
                    "Recorded submission for user=%s, course=%s, task=%s, verdict=%s",
                    username,
                    course_name,
                    task_name,
                    submission.verdict,
                )
                return SubmissionReceipt(final_score, submission.submit_time, submission.verdict)
            except Exception:
                session.rollback()
                raise

    def get_course(
        self,
        course_name: str,
    ) -> AppCourse | None:
        """Get course.Course by course_name

        Get models.Course by course_name from database and convert it to course.Course
        """
        try:
            with self._session_create() as session:
                course: models.Course = self._get(session, models.Course, name=course_name)

            return course.to_app_course()
        except NoResultFound:
            return None

    def create_course(
        self,
        settings_config: AppCourseConfig,
    ) -> bool:
        """Create from config object

        :param settings_config: CourseConfig object

        :return: is course created, false if course created before
        """
        logger.info("Attempting to create course with name '%s'", settings_config.course_name)

        with self._session_create() as session:
            try:
                self._get(session, models.Course, name=settings_config.course_name)
                logger.info("Course '%s' already exists", settings_config.course_name)
                return False
            except NoResultFound:
                logger.debug("Creating new course '%s'", settings_config.course_name)
                self._create(
                    session,
                    models.Course,
                    name=settings_config.course_name,
                    namespace_id=settings_config.namespace_id,
                    registration_secret=settings_config.registration_secret,
                    token=settings_config.token,
                    show_allscores=settings_config.show_allscores,
                    status=settings_config.status,
                    gitlab_course_group=settings_config.gitlab_course_group,
                    gitlab_course_public_repo=settings_config.gitlab_course_public_repo,
                    gitlab_course_students_group=settings_config.gitlab_course_students_group,
                    gitlab_default_branch=settings_config.gitlab_default_branch,
                    task_url_template=settings_config.task_url_template,
                    links=settings_config.links,
                    deadlines_type=settings_config.deadlines_type,
                )
                logger.info("Successfully created course '%s'", settings_config.course_name)
                return True

    def edit_course(
        self,
        settings_config: AppCourseConfig,
    ) -> bool:
        """Edit Course by course_name from config object

        :param course_name: course name
        :param settings_config: CourseConfig object

        :return: True if course was updated, False if course not found
        """
        logger.info("Attempting to edit course '%s'", settings_config.course_name)

        with self._session_create() as session:
            try:
                self._update(
                    session,
                    models.Course,
                    defaults={
                        "gitlab_course_group": settings_config.gitlab_course_group,
                        "gitlab_course_public_repo": settings_config.gitlab_course_public_repo,
                        "gitlab_course_students_group": settings_config.gitlab_course_students_group,
                        "gitlab_default_branch": settings_config.gitlab_default_branch,
                        "registration_secret": settings_config.registration_secret,
                        "show_allscores": settings_config.show_allscores,
                        "status": settings_config.status,
                        "task_url_template": settings_config.task_url_template,
                        "links": settings_config.links,
                        "deadlines_type": settings_config.deadlines_type,
                    },
                    name=settings_config.course_name,
                )
                logger.info("Successfully updated course '%s'", settings_config.course_name)
                return True
            except NoResultFound:
                logger.error("Failed to update course: course '%s' not found", settings_config.course_name)
                return False

    def delete_course(self, course_name: str) -> bool:
        """Delete the course and its configuration only when nobody is registered."""
        logger.info("Deleting course=%s", course_name)
        with self._session_create() as session:
            # Block new registrations (FK key-share locks) until deletion commits.
            course = session.scalar(select(Course).where(Course.name == course_name).with_for_update())
            if course is None:
                logger.warning("Cannot delete course=%s: not found", course_name)
                return False
            if session.scalar(select(UserOnCourse.id).where(UserOnCourse.course_id == course.id).limit(1)) is not None:
                logger.warning("Cannot delete course=%s: users are registered", course_name)
                raise CourseNotEmptyError("Cannot delete this course because users are already registered.")
            session.delete(course)
            session.commit()
            logger.info("Deleted course=%s", course_name)
            return True

    def update_course(
        self,
        course_name: str,
        config: ManytaskConfig,
    ) -> None:
        """Update course settings from config objects

        :param course_name: course name
        :param config: ManytaskConfig object
        """
        logger.info("Updating course settings for course '%s'", course_name)

        with self._session_create() as session:
            course = self._get(session, models.Course, name=course_name)

            configured_branches = (
                [
                    ProtectedBranchSettings(
                        name=branch.name,
                        push_access_level=branch.push_access_level,
                        merge_access_level=branch.merge_access_level,
                        allow_force_push=branch.allow_force_push,
                    )
                    for branch in config.rms.protected_branches
                ]
                if config.rms and config.rms.protected_branches
                else None
            )
            new_ci_config_path = resolve_effective_ci_config_path(
                config.rms.ci_config_path if config.rms else None,
                course.gitlab_course_public_repo,
            )
            new_protected_branches = resolve_effective_protected_branches(
                configured_branches,
                course.gitlab_default_branch,
            )
            rms_settings_changed = _rms_settings_changed(
                course.ci_config_path, course.protected_branches, new_ci_config_path, new_protected_branches
            )

            self._update(
                session,
                models.Course,
                defaults={
                    "task_url_template": config.ui.task_url_template,
                    "links": config.ui.links,
                    "deadlines_type": config.deadlines.deadlines,
                    "ci_config_path": new_ci_config_path,
                    "protected_branches": [asdict(branch) for branch in new_protected_branches],
                    "rms_settings_pending": course.rms_settings_pending or rms_settings_changed,
                },
                name=course_name,
            )

        self._update_task_groups_from_config(course_name, config.deadlines)
        self._sync_columns(course_name, config.deadlines, config.status)
        self._sync_grades_config(course_name, config.grades)

        logger.info("Successfully updated course '%s'", course_name)

    def rms_settings_reconcile_needed(self, course_name: str) -> bool:
        with self._session_create() as session:
            course = self._get(session, models.Course, name=course_name)
            return bool(course.rms_settings_pending)

    def clear_rms_settings_pending(self, course_name: str) -> None:
        logger.info("Clearing RMS settings pending flag for course=%s", course_name)
        with self._session_create() as session:
            self._update(session, models.Course, defaults={"rms_settings_pending": False}, name=course_name)
            logger.info("Cleared RMS settings pending flag for course=%s", course_name)

    def find_task(self, course_name: str, task_name: str) -> tuple[AppCourse, ManytaskGroupConfig, ManytaskTaskConfig]:
        """Find task and its group by task name. Serialize result to Config objects.

        Raise TaskDisabledError if task or its group is disabled

        :param course_name: course name
        :param task_name: task name

        :return: pair of ManytaskGroupConfig and ManytaskTaskConfig objects
        """

        with self._session_create() as session:
            logger.debug("Looking for task '%s' in course '%s'", task_name, course_name)
            course = self._get(session, models.Course, name=course_name)
            try:
                task = self._get_task_by_name_and_course_id(session, task_name, course.id)
            except NoResultFound:
                logger.error("Task '%s' not found in course '%s'", task_name, course_name)
                raise KeyError(f"Task {task_name} not found")

            if not task.enabled:
                raise TaskDisabledError(f"Task {task_name} is disabled")
            if not task.group.enabled:
                raise TaskDisabledError(f"Task {task_name} group {task.group.name} is disabled")

            group = task.group
            group_tasks = group.tasks
            group_deadlines = group.deadline

        logger.info("Successfully found task '%s' in course '%s'", task_name, course_name)

        group_config = ManytaskGroupConfig(
            group=group.name,
            enabled=group.enabled,
            start=group_deadlines.start,
            steps=cast(dict[float, datetime | timedelta], group_deadlines.steps),
            end=group_deadlines.end,
            tasks=[
                ManytaskTaskConfig(
                    task=group_task.name,
                    enabled=group_task.enabled,
                    score=group_task.score,
                    min_score=group_task.min_score,
                    is_bonus=group_task.is_bonus,
                    is_large=group_task.is_large,
                    is_special=group_task.is_special,
                    url=AnyUrl(group_task.url) if group_task.url is not None else None,
                )
                for group_task in group_tasks
            ],
        )

        task_config = ManytaskTaskConfig(
            task=task.name,
            enabled=task.enabled,
            score=task.score,
            min_score=task.min_score,
            is_bonus=task.is_bonus,
            is_large=task.is_large,
            is_special=task.is_special,
        )

        return course.to_app_course(), group_config, task_config

    def get_groups(
        self,
        course_name: str,
        enabled: bool | None = None,
        started: bool | None = None,
        now: datetime | None = None,
    ) -> list[ManytaskGroupConfig]:
        """Get tasks groups. Serialize result to Config object.

        :param course_name: course name
        :param enabled: flag to check for group is enabled
        :param started: flag to check for group is started
        :param now: optional param for setting current time

        :return: list of ManytaskGroupConfig objects
        """

        if now is None:
            now = self.get_now_with_timezone(course_name)

        with self._session_create() as session:
            logger.debug(
                "Fetching groups for course '%s', enabled=%s, started=%s, now=%s", course_name, enabled, started, now
            )
            course = self._get(session, models.Course, name=course_name)

            query = (
                session.query(models.TaskGroup)
                .join(models.Deadline)
                .filter(models.TaskGroup.course_id == course.id)
                .options(
                    joinedload(models.TaskGroup.deadline),
                    selectinload(models.TaskGroup.tasks),
                )
            )

            if enabled is not None:
                query = query.filter(models.TaskGroup.enabled == enabled)

            if started is not None:
                if started:
                    query = query.filter(now >= models.Deadline.start)
                else:
                    query = query.filter(now < models.Deadline.start)

            groups = query.order_by(models.TaskGroup.position).all()
            logger.info("Found %s groups in course '%s'", len(groups), course_name)

            result_groups = []
            for group in groups:
                tasks = []

                for task in group.tasks:
                    if enabled is not None and enabled != task.enabled:
                        continue

                    tasks.append(
                        ManytaskTaskConfig(
                            task=task.name,
                            enabled=task.enabled,
                            score=task.score,
                            min_score=task.min_score,
                            is_bonus=task.is_bonus,
                            is_large=task.is_large,
                            is_special=task.is_special,
                            url=AnyUrl(task.url) if task.url is not None else None,
                        )
                    )

                result_groups.append(
                    ManytaskGroupConfig(
                        group=group.name,
                        enabled=group.enabled,
                        start=group.deadline.start,
                        steps=cast(dict[float, datetime | timedelta], group.deadline.steps),
                        end=group.deadline.end,
                        tasks=tasks,
                    )
                )

        return result_groups

    def get_now_with_timezone(self, course_name: str) -> datetime:
        """Get current time with course timezone"""

        with self._session_create() as session:
            course = self._get(session, models.Course, name=course_name)
        return datetime.now(tz=ZoneInfo(course.timezone))

    def max_score(self, course_name: str, started: bool | None = True) -> int:
        with self._session_create() as session:
            tasks = self._get_all_tasks(session, course_name, enabled=True, started=started, is_bonus=False)

        return sum(task.score for task in tasks)

    def max_score_started(self, course_name: str) -> int:
        return self.max_score(course_name, started=True)

    def sync_and_get_admin_status(self, course_name: str, username: str, course_admin: bool) -> bool:
        """Sync admin flag in gitlab and db"""

        logger.info(
            "Syncing course admin status course=%s user=%s course_admin=%s", course_name, username, course_admin
        )
        with self._session_create() as session:
            logger.debug(
                f"Syncing admin status for user '{username}' in course '{course_name}', new_status={course_admin}"
            )
            course = self._get(session, models.Course, name=course_name)
            user = self._get(session, models.User, username=username)
            user_on_course = self._get(session, models.UserOnCourse, user_id=user.id, course_id=course.id)
            if course_admin != user_on_course.is_course_admin and course_admin:
                logger.info("Granting course admin rights to '%s' in course '%s'", username, course_name)
                user_on_course = self._update(
                    session=session,
                    model=models.UserOnCourse,
                    defaults={"is_course_admin": course_admin},
                    user_id=user.id,
                    course_id=course.id,
                )
            return user_on_course.is_course_admin

    def check_user_on_course(self, course_name: str, username: str) -> bool:
        """Checking that user has been enrolled on course"""

        with self._session_create() as session:
            logger.debug("Checking if user '%s' is enrolled in course '%s'", username, course_name)
            course = self._get(session, models.Course, name=course_name)
            user = self._get(session, models.User, username=username)
            try:
                self._get(session, models.UserOnCourse, user_id=user.id, course_id=course.id)
                logger.info("User '%s' is enrolled in course '%s'", username, course_name)
                return True
            except Exception:
                logger.warning("User '%s' isn't enrolled in course '%s'", username, course_name)
                return False

    @staticmethod
    def _bind_or_validate_existing_user(
        session: Session, user: models.User, first_name: str, last_name: str, rms_id: str, auth_id: int
    ) -> None:
        if (
            user.is_instance_admin
            and user.rms_id == UNBOUND_INSTANCE_ADMIN_RMS_ID
            and user.auth_id == UNBOUND_INSTANCE_ADMIN_AUTH_ID
        ):
            logger.info("Binding initial admin identity for user=%s", user.username)
            user.first_name = first_name
            user.last_name = last_name
            user.rms_id = rms_id
            user.auth_id = auth_id
            session.commit()
            logger.info("Bound initial admin identity for user=%s", user.username)
        elif user.rms_id != rms_id or user.auth_id != auth_id:
            logger.warning("Cannot update identity for user=%s: account conflict", user.username)
            raise UserIdentityConflictError(f"Username '{user.username}' belongs to a different account")

    def update_or_create_user(self, username: str, first_name: str, last_name: str, rms_id: str, auth_id: int) -> None:
        """Create a user, bind the initial admin, or keep an existing provider identity."""

        logger.info("Creating or updating user=%s", username)
        with self._session_create() as session:
            existing_user = self._query_with_for_update(session, models.User, username=username)
            if existing_user is not None:
                self._bind_or_validate_existing_user(session, existing_user, first_name, last_name, rms_id, auth_id)
                return

            session.add(
                models.User(
                    username=username,
                    first_name=first_name,
                    last_name=last_name,
                    rms_id=rms_id,
                    auth_id=auth_id,
                )
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                # A concurrent insert may have claimed this username after our first lookup.
                existing_user = self._query_with_for_update(session, models.User, username=username)
                if existing_user is not None:
                    self._bind_or_validate_existing_user(session, existing_user, first_name, last_name, rms_id, auth_id)
                    return
                raise
            logger.info("User '%s' created or updated in database", username)

    def get_user_courses_names_with_statuses(self, username: str) -> list[tuple[str, CourseStatus]]:
        """Get a list of courses names that the user participates in"""

        with self._session_create() as session:
            logger.debug("Fetching courses with statuses for user '%s'", username)
            try:
                user = self._get(session, models.User, username=username)
            except NoResultFound:
                logger.warning("User '%s' not found in database", username)
                return []

            hidden_for_user = [CourseStatus.CREATED, CourseStatus.HIDDEN]
            user_on_courses = (
                session.query(models.UserOnCourse)
                .filter(models.UserOnCourse.user_id == user.id)
                .join(models.Course)
                .filter(models.Course.status.notin_(hidden_for_user))
                .options(joinedload(models.UserOnCourse.course))
                .all()
            )

            result = [(user_on_course.course.name, user_on_course.course.status) for user_on_course in user_on_courses]
            logger.info("User '%s' participates in %s courses", username, len(result))
            return result

    def get_all_courses_names_with_statuses(self) -> list[tuple[str, CourseStatus]]:
        """Get a list of all courses names"""

        with self._session_create() as session:
            courses = session.query(models.Course).all()
            logger.info("Fetched all courses: count=%s", len(courses))

            result = [(course.name, course.status) for course in courses]
            return result

    @staticmethod
    def _admin_namespace_ids(username: str) -> Select[tuple[int]]:
        membership = models.UserOnNamespace
        return (
            select(membership.namespace_id)
            .join(User, User.id == membership.user_id)
            .where(User.username == username, membership.role == models.UserOnNamespaceRole.NAMESPACE_ADMIN)
            .correlate(None)
        )

    def get_namespace_admin_namespaces(self, username: str) -> list[int]:
        """Get namespace IDs where the user has a namespace_admin membership."""
        with self._session_create() as session:
            return list(session.scalars(self._admin_namespace_ids(username)))

    def get_admin_namespaces_with_user_counts(
        self, username: str, *, is_instance_admin: bool
    ) -> list[tuple[models.Namespace, int]]:
        """Load the namespace table with member counts, including empty namespaces."""
        namespace = models.Namespace
        statement = (
            select(namespace, func.count(models.UserOnNamespace.id))
            .outerjoin(namespace.users_on_namespaces)
            .group_by(namespace.id)
        )
        if not is_instance_admin:
            statement = statement.where(namespace.id.in_(self._admin_namespace_ids(username)))
        with self._session_create() as session:
            return [(ns, count) for ns, count in session.execute(statement)]

    def get_visible_courses(self, username: str, *, is_instance_admin: bool) -> list[CourseListEntry]:
        """Fetch only the fields needed by the course table and switcher."""
        namespace = models.Namespace
        membership = models.UserOnNamespace
        columns = select(Course.name, Course.status, namespace.id, namespace.slug).select_from(Course)
        with self._session_create() as session:
            if is_instance_admin:
                # The caller grants edit access to every row, regardless of membership.
                rows = session.execute(columns.outerjoin(Course.namespace))
                return [CourseListEntry(*row) for row in rows]

            is_namespace_admin = membership.role == models.UserOnNamespaceRole.NAMESPACE_ADMIN
            # Namespace admins see their namespaces plus direct course assignments.
            # Other users see their regular enrollments plus direct assignments.
            visible_enrollment = and_(
                ~self._admin_namespace_ids(username).exists(),
                UserOnCourse.id.is_not(None),
                Course.status.notin_([CourseStatus.CREATED, CourseStatus.HIDDEN]),
            )
            statement = (
                columns.add_columns(UserOnCourse.is_course_admin, membership.role)
                .join(User, User.username == username)
                .outerjoin(UserOnCourse, and_(UserOnCourse.course_id == Course.id, UserOnCourse.user_id == User.id))
                .outerjoin(
                    membership, and_(membership.namespace_id == Course.namespace_id, membership.user_id == User.id)
                )
                .outerjoin(namespace, namespace.id == membership.namespace_id)
                .where(or_(UserOnCourse.is_course_admin, is_namespace_admin, visible_enrollment))
            )
            return [
                CourseListEntry(name, status, ns_id, slug, bool(admin), role.value if role else None)
                for name, status, ns_id, slug, admin, role in session.execute(statement)
            ]

    def get_all_users(self) -> list[StoredUser]:
        """Get all users from the database

        :return: list of all users
        """
        with self._session_create() as session:
            users = session.query(models.User).all()
            logger.info("Fetched all users: count=%s", len(users))
            return [self._to_stored_user(user) for user in users]

    def get_course_users_with_admin_status(self, course_name: str) -> list[tuple[StoredUser, bool]]:
        """Get all users enrolled on a course together with their course admin status

        :param course_name: course name
        :return: list of tuples (StoredUser, is_course_admin)
        """
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
            except NoResultFound:
                logger.warning("Course '%s' not found when fetching course users", course_name)
                return []

            users_on_courses = (
                session.query(models.UserOnCourse)
                .filter(models.UserOnCourse.course_id == course.id)
                .options(joinedload(models.UserOnCourse.user))
                .all()
            )
            logger.info("Fetched users for course '%s': count=%s", course_name, len(users_on_courses))
            return [(self._to_stored_user(uoc.user), uoc.is_course_admin) for uoc in users_on_courses]

    def get_course_access_users(self, course_name: str) -> list[CourseAccessUser]:
        """Get every user with admin access to a course, from any scope.

        Collects four independent sources and merges them by user, so a user holding
        several levels (e.g. an instance admin who is also a course admin) appears
        once with all levels listed:

        * instance admins (:attr:`models.User.is_instance_admin`)
        * admins of the course's namespace
        * program managers of the course's namespace
        * course admins of the course itself

        The namespace-scoped sources are skipped when the course has no namespace.

        :param course_name: course name
        :return: list of :class:`CourseAccessUser`, ordered by username
        """
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
            except NoResultFound:
                logger.warning("Course '%s' not found when fetching course access users", course_name)
                return []

            access_users: dict[int, CourseAccessUser] = {}

            def add(user: models.User, access_level: str) -> None:
                entry = access_users.get(user.id)
                if entry is None:
                    entry = CourseAccessUser(
                        username=user.username,
                        first_name=user.first_name,
                        last_name=user.last_name,
                    )
                    access_users[user.id] = entry
                if access_level not in entry.access_levels:
                    entry.access_levels.append(access_level)

            for user in session.query(models.User).filter(models.User.is_instance_admin.is_(True)).all():
                add(user, ROLE_INSTANCE_ADMIN)

            if course.namespace_id is not None:
                namespace_roles = {
                    models.UserOnNamespaceRole.NAMESPACE_ADMIN: ROLE_NAMESPACE_ADMIN,
                    models.UserOnNamespaceRole.PROGRAM_MANAGER: ROLE_PROGRAM_MANAGER,
                }
                users_on_namespace = (
                    session.query(models.UserOnNamespace)
                    .filter(models.UserOnNamespace.namespace_id == course.namespace_id)
                    .options(joinedload(models.UserOnNamespace.user))
                    .all()
                )
                for user_on_namespace in users_on_namespace:
                    access_level = namespace_roles.get(user_on_namespace.role)
                    if access_level is not None:
                        add(user_on_namespace.user, access_level)

            users_on_course = (
                session.query(models.UserOnCourse)
                .filter(
                    models.UserOnCourse.course_id == course.id,
                    models.UserOnCourse.is_course_admin.is_(True),
                )
                .options(joinedload(models.UserOnCourse.user))
                .all()
            )
            for user_on_course in users_on_course:
                add(user_on_course.user, ROLE_COURSE_ADMIN)

            logger.info("Fetched access users for course '%s': count=%s", course_name, len(access_users))
            return sorted(access_users.values(), key=lambda access_user: access_user.username)

    def set_instance_admin_status(self, username: str, is_admin: bool) -> None:
        """Change user admin status

        :param username: manytask username
        :param is_admin: new admin status
        """
        logger.info("Setting instance admin status to %s for user '%s'", is_admin, username)

        with self._session_create() as session:
            try:
                if not is_admin:
                    logger.debug("Checking admin count before removing admin status from '%s'", username)
                    admin_count = session.query(func.count()).filter(models.User.is_instance_admin.is_(True)).scalar()
                    if admin_count <= 1:
                        logger.error("Cannot remove admin status from user '%s': this is the last admin", username)
                        return

                self._update(session, models.User, defaults={"is_instance_admin": is_admin}, username=username)
                logger.info("Successfully updated admin status for user '%s' to %s", username, is_admin)

            except NoResultFound:
                logger.error("Failed to set admin status: user '%s' not found in database", username)

    def set_course_admin_status(self, course_name: str, username: str, is_admin: bool) -> None:
        """Change user course admin status

        :param course_name: course name
        :param username: manytask username
        :param is_admin: new course admin status
        """
        logger.info("Setting course admin status to %s for user '%s' in course '%s'", is_admin, username, course_name)

        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                user = self._get(session, models.User, username=username)

                self._update(
                    session,
                    models.UserOnCourse,
                    defaults={"is_course_admin": is_admin},
                    user_id=user.id,
                    course_id=course.id,
                )
                logger.info(
                    "Successfully updated course admin status for user '%s' in course '%s' to %s",
                    username,
                    course_name,
                    is_admin,
                )

            except NoResultFound:
                logger.error(
                    "Failed to set course admin status: user '%s' or course '%s' not found in database",
                    username,
                    course_name,
                )

    def update_user_profile(self, username: str, new_first_name: str | None, new_last_name: str | None) -> None:
        """Update user profile information
        :param username: manytask username
        :param new_first_name: new first name
        :param new_last_name: new last name
        """
        logger.info("Updating profile for user=%s", username)
        with self._session_create() as session:
            try:
                user = self._get(session, models.User, username=username)

                if new_first_name:
                    user.first_name = new_first_name
                if new_last_name:
                    user.last_name = new_last_name

                session.commit()

                changes = []
                if new_first_name:
                    changes.append("first_name")
                if new_last_name:
                    changes.append("last_name")

                if changes:
                    logger.info("Updated user %s profile: %s", username, ", ".join(changes))
            except NoResultFound:
                logger.error("User %s not found in the database", username)

    def _update_task_groups_from_config(
        self,
        course_name: str,
        deadlines_config: ManytaskDeadlinesConfig,
    ) -> None:
        """Update task groups based on new deadline config data.

        This method:
        1. Finds tasks that need to be moved to different groups
        2. Creates any missing groups
        3. Updates task group assignments

        :param deadlines_config: ManytaskDeadlinesConfig object
        """
        with self._session_create() as session:
            logger.info("Updating task groups from config for course '%s'", course_name)
            new_task_names = set()
            new_task_to_group = {}
            for group in deadlines_config.groups:
                for task_config in group.tasks:
                    new_task_names.add(task_config.name)
                    new_task_to_group[task_config.name] = group.name

            existing_tasks = session.query(models.Task).join(models.TaskGroup).all()

            # Check for duplicates (name + course)
            tasks_to_update = {}
            for existing_task in existing_tasks:
                if existing_task.name in new_task_names:
                    task_group = existing_task.group
                    task_course = task_group.course

                    if task_course.name == course_name:
                        new_group_name = new_task_to_group[existing_task.name]
                        if task_group.name != new_group_name:
                            tasks_to_update[existing_task.id] = new_group_name

            # Create any missing groups
            course = self._get(session, models.Course, name=course_name)
            needed_group_names = set(tasks_to_update.values())
            existing_groups = session.query(models.TaskGroup).filter_by(course_id=course.id).all()
            existing_group_names = {g.name for g in existing_groups}

            for group_name in needed_group_names:
                if group_name not in existing_group_names:
                    new_group = models.TaskGroup(name=group_name, course_id=course.id)
                    session.add(new_group)
                    logger.info("Created new task group '%s' for course '%s'", group_name, course_name)

            session.commit()

            # Update groups for existing tasks
            for task_id, new_group_name in tasks_to_update.items():
                existing_task = session.query(models.Task).filter_by(id=task_id).one()

                new_group = (
                    session.query(models.TaskGroup)
                    .filter_by(name=new_group_name, course_id=existing_task.group.course_id)
                    .one()
                )
                existing_task.group = new_group
                logger.info(
                    "Moved task '%s' to group '%s' in course '%s'", existing_task.name, new_group_name, course_name
                )

            session.commit()
            logger.info("Task groups updated from config for course '%s'", course_name)

    def _sync_columns(
        self,
        course_name: str,
        deadlines_config: ManytaskDeadlinesConfig,
        status: CourseStatus | None,
    ) -> None:
        """Method for updating deadlines config

        :param course_name: course name
        :param deadlines_config: ManytaskDeadlinesConfig object
        :param status: status of course
        """

        groups = deadlines_config.groups

        logger.info("Syncing deadlines config for course '%s'", course_name)
        with self._session_create() as session:
            course = self._get(session, models.Course, name=course_name)

            if course.status == CourseStatus.CREATED:
                course.status = CourseStatus.HIDDEN

            if status is not None:
                course.status = status

            existing_course_tasks = (
                session.query(models.Task).join(models.TaskGroup).filter(models.TaskGroup.course_id == course.id).all()
            )
            existing_course_groups = session.query(models.TaskGroup).filter_by(course_id=course.id).all()

            # Disabling tasks and groups removed from the config
            for existing_task in existing_course_tasks:
                existing_task.enabled = False
                existing_task.position = 0
            for existing_group in existing_course_groups:
                existing_group.enabled = False
                existing_group.position = 0

            # update deadlines parameters
            course.timezone = deadlines_config.timezone
            course.max_submissions = deadlines_config.max_submissions
            course.submission_penalty = deadlines_config.submission_penalty

            # update deadlines for each group
            for group_pos, group in enumerate(groups, start=1):
                tasks = group.tasks

                deadline_start = group.start
                deadline_steps = {
                    k: self._convert_timedelta_to_datetime(group.start, v) for k, v in group.steps.items()
                }
                deadline_end = self._convert_timedelta_to_datetime(group.start, group.end)

                task_group = DataBaseApi._update_or_create(
                    session,
                    models.TaskGroup,
                    defaults={"enabled": group.enabled, "position": group_pos},
                    name=group.name,
                    course_id=course.id,
                )

                DataBaseApi._update_deadline_for_task_group(
                    session, task_group, deadline_start, deadline_steps, deadline_end
                )
                logger.debug("Updated deadline for group '%s' in course '%s'", group.name, course_name)

                for task_pos, task in enumerate(tasks, start=1):
                    self._update_or_create(
                        session,
                        models.Task,
                        defaults={
                            "score": task.score,
                            "min_score": task.min_score,
                            "is_bonus": task.is_bonus,
                            "is_large": task.is_large,
                            "is_special": task.is_special,
                            "enabled": task.enabled,
                            "url": str(task.url) if task.url is not None else None,
                            "position": task_pos,
                        },
                        name=task.name,
                        group_id=task_group.id,
                    )
                    logger.debug(
                        "Updated/created task '%s' in group '%s' (course '%s')", task.name, group.name, course_name
                    )
            session.commit()
        logger.info("Deadlines config synced for course '%s'", course_name)

    def _sync_grades_config(self, course_name: str, grades_config: ManytaskFinalGradeConfig | None) -> None:
        logger.info("Syncing grades config for course=%s", course_name)
        if grades_config is None:
            # shortcut to remove existing grade formulas
            logger.debug("No grades config provided for course=%s, skipping sync", course_name)
            grades_config = ManytaskFinalGradeConfig(grades={}, grades_order=[])
            return

        with self._session_create() as session:
            course = self._get(session, models.Course, name=course_name)
            logger.debug("Syncing grades config for course=%s id=%s", course.name, course.id)
            existing_complex_formulas = session.query(models.ComplexFormula).filter_by(course_id=course.id).all()

            existing_complex_formulas_grades = set(
                complex_formula.grade for complex_formula in existing_complex_formulas
            )
            config_complex_formulas_grades = set(grades_config.grades.keys())

            # add new grades
            for grade in config_complex_formulas_grades - existing_complex_formulas_grades:
                logger.info("Adding new grade=%s to course_id=%s", grade, course.id)
                complex_formula = self._update_or_create(
                    session, models.ComplexFormula, grade=grade, course_id=course.id
                )

                for primary_formula in grades_config.grades[grade]:
                    primary_formula_dict = {str(k): v for k, v in primary_formula.items()}
                    logger.debug("Creating primary formula=%s for grade=%s", primary_formula_dict, grade)
                    self._create(
                        session,
                        models.PrimaryFormula,
                        primary_formula=primary_formula_dict,
                        complex_id=complex_formula.id,
                    )

            # remove deleted grades
            for grade in existing_complex_formulas_grades - config_complex_formulas_grades:
                logger.info("Removing deleted grade=%s from course_id=%s", grade, course.id)
                complex_formula = (
                    session.query(models.ComplexFormula)
                    .filter_by(
                        course_id=course.id,
                        grade=grade,
                    )
                    .one()
                )

                session.query(models.PrimaryFormula).filter_by(
                    complex_id=complex_formula.id,
                ).delete()

                session.query(models.ComplexFormula).filter_by(
                    course_id=course.id,
                    grade=grade,
                ).delete()

            # update existing grades
            for grade in existing_complex_formulas_grades & config_complex_formulas_grades:
                logger.debug("Updating existing grade=%s for course_id=%s", grade, course.id)
                complex_formula = (
                    session.query(models.ComplexFormula)
                    .filter_by(
                        course_id=course.id,
                        grade=grade,
                    )
                    .one()
                )

                existing_primary_formulas = (
                    session.query(models.PrimaryFormula).filter_by(complex_id=complex_formula.id).all()
                )
                existing_primary_formulas_set = set(
                    frozenset((k, v) for k, v in primary_formula.primary_formula.items())
                    for primary_formula in existing_primary_formulas
                )
                new_primary_formulas_set = set(
                    frozenset((str(k), v) for k, v in primary_formula.items())
                    for primary_formula in grades_config.grades[grade]
                )

                # remove deleted primary formulas
                # Get all existing formula objects to delete by ID (not by JSON comparison)
                for formula_obj in existing_primary_formulas:
                    formula_frozen = frozenset(formula_obj.primary_formula.items())
                    if formula_frozen in (existing_primary_formulas_set - new_primary_formulas_set):
                        formula_dict = dict(formula_obj.primary_formula)
                        logger.debug("Removing primary formula=%s from grade=%s", formula_dict, grade)
                        session.delete(formula_obj)

                # add new primary formulas
                for formula in new_primary_formulas_set - existing_primary_formulas_set:
                    formula_dict = dict()
                    for k, v in formula:
                        formula_dict[k] = v
                    logger.debug("Adding new primary formula=%s to grade=%s", formula_dict, grade)
                    self._create(
                        session,
                        models.PrimaryFormula,
                        primary_formula=formula_dict,
                        complex_id=complex_formula.id,
                    )

            session.commit()
            logger.info("Grades config sync completed for course=%s id=%s", course.name, course.id)

    def _check_pending_migrations(self, database_url: str) -> bool:
        logger.debug("Checking pending migrations")
        alembic_cfg = Config(self.DEFAULT_ALEMBIC_PATH, config_args={"sqlalchemy.url": database_url})

        with self.engine.begin() as connection:
            alembic_cfg.attributes["connection"] = connection

            context = MigrationContext.configure(connection)
            current_rev = context.get_current_revision()

            script = ScriptDirectory.from_config(alembic_cfg)
            head_rev = script.get_current_head()

            logger.debug("Current revision=%s, head revision=%s", current_rev, head_rev)
            if current_rev == head_rev:
                logger.info("No pending migrations found")
                return False

            logger.info("Pending migrations detected")
            return True

    def _apply_migrations(self, database_url: str) -> None:
        logger.info("Applying database migrations")
        alembic_cfg = Config(self.DEFAULT_ALEMBIC_PATH, config_args={"sqlalchemy.url": database_url})

        try:
            with self.engine.begin() as connection:
                alembic_cfg.attributes["connection"] = connection
                command.upgrade(alembic_cfg, "head")  # models.Base.metadata.create_all(self.engine)
            logger.info("Migrations applied successfully")
        except IntegrityError as e:  # if tables are created concurrently
            if not isinstance(e.orig, UniqueViolation):
                raise
        except ProgrammingError as e:  # if tables are created concurrently
            if not isinstance(e.orig, DuplicateColumn):
                raise
        except DuplicateTable:  # if tables are created concurrently
            pass

    def _get_user_on_course(
        self, session: Session, username: str, course: models.Course, *, for_update: bool = False
    ) -> models.UserOnCourse:
        """Fetch an existing enrollment; optionally lock it before changing its fields."""
        user = self._get(session, models.User, username=username)
        query = session.query(models.UserOnCourse).filter_by(user_id=user.id, course_id=course.id)
        if for_update:
            query = query.with_for_update()
        return query.one()

    def _get_or_create_user_on_course(
        self, session: Session, username: str, course: models.Course
    ) -> models.UserOnCourse:
        logger.info("Ensuring course membership user=%s course_id=%s", username, course.id)
        user = self._get(
            session,
            models.User,
            username=username,
        )

        user_on_course = self._get_or_create(session, models.UserOnCourse, user_id=user.id, course_id=course.id)

        return user_on_course

    def _get_scores(
        self,
        session: Session,
        course_name: str,
        username: str,
        enabled: bool | None = None,
        started: bool | None = None,
        only_bonus: bool = False,
    ) -> Optional[Iterable["models.Grade"]]:
        try:
            course = self._get(session, models.Course, name=course_name)
            user = self._get(session, models.User, username=username)

            user_on_course = self._get(session, models.UserOnCourse, user_id=user.id, course_id=course.id)
        except NoResultFound:
            return None

        grades = self._get_all_grades(
            user_on_course, enabled=enabled, started=started, only_bonus=only_bonus, include_bonus_score=True
        )
        return grades

    @staticmethod
    def _convert_timedelta_to_datetime(start: datetime, value: datetime | timedelta) -> datetime:
        if isinstance(value, datetime):
            return value
        return start + value

    @staticmethod
    def _get(
        session: Session,
        model: Type[ModelType],
        **kwargs: Any,  # params for get
    ) -> ModelType:
        try:
            logger.debug("Getting %s with params: %s", model.__name__, kwargs)
            return session.query(model).filter_by(**kwargs).one()
        except NoResultFound:
            logger.error("%s not found with params: %s", model.__name__, kwargs)
            raise NoResultFound(f"{model.__name__} not found with params: {kwargs}")

    @staticmethod
    def _update(
        session: Session,
        model: Type[ModelType],
        defaults: Optional[dict[str, Any]] = None,  # params for update
        **kwargs: Any,  # params for get
    ) -> ModelType:
        instance = DataBaseApi._get(session, model, **kwargs)

        if defaults:
            logger.info("Updating %s id=%s fields=%s", model.__name__, getattr(instance, "id", None), sorted(defaults))
            for key, value in defaults.items():
                setattr(instance, key, value)
            session.commit()
        return instance

    @staticmethod
    def _create(
        session: Session,
        model: Type[ModelType],
        **kwargs: Any,  # params for create
    ) -> ModelType:
        try:
            logger.info("Creating %s fields=%s", model.__name__, sorted(kwargs))
            instance = model(**kwargs)
            session.add(instance)
            session.commit()
            return instance
        except IntegrityError:
            session.rollback()
            logger.warning("%s already exists, fetching existing", model.__name__)
            return session.query(model).filter_by(**kwargs).one()

    @staticmethod
    def _query_with_for_update(
        session: Session, model: Type[ModelType], allow_none: bool = True, **kwargs: Any
    ) -> Optional[ModelType]:
        """Query a model with SELECT FOR UPDATE to prevent concurrent modifications.

        :param session: SQLAlchemy session
        :param model: Model class to query
        :param allow_none: If True, returns None if no instance found, otherwise raises NoResultFound
        :param kwargs: Filter parameters
        :return: Model instance or None if allow_none is True and no instance found
        :raises: NoResultFound if allow_none is False and no instance found
        """
        query = session.query(model).with_for_update().filter_by(**kwargs)
        return query.one_or_none() if allow_none else query.one()

    @staticmethod
    def _create_or_update_instance(
        session: Session,
        model: Type[ModelType],
        instance: Optional[ModelType],
        defaults: Optional[dict[str, Any]] = None,
        create_defaults: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> ModelType:
        """Create a new instance or update existing one with defaults.

        :param session: SQLAlchemy session
        :param model: Model class
        :param instance: Existing instance if any
        :param defaults: Default values to update on the instance
        :param create_defaults: Additional defaults to use only for creation
        :param kwargs: Parameters for instance creation
        :return: Created or updated instance
        """
        if instance:
            if defaults:
                logger.info(
                    "Updating existing %s id=%s fields=%s (pending commit)",
                    model.__name__,
                    getattr(instance, "id", None),
                    sorted(defaults),
                )
                for key, value in defaults.items():
                    setattr(instance, key, value)
                session.flush()
            return instance

        if defaults is not None:
            kwargs.update(defaults)
        if create_defaults is not None:
            kwargs.update(create_defaults)

        try:
            logger.info("Creating new %s fields=%s (pending commit)", model.__name__, sorted(kwargs))
            new_instance = model(**kwargs)
            session.add(new_instance)
            session.flush()
            return new_instance
        except IntegrityError:
            session.rollback()
            logger.warning("%s creation conflict, fetching existing", model.__name__)
            existing_instance = cast(
                ModelType, DataBaseApi._query_with_for_update(session, model, allow_none=False, **kwargs)
            )
            if defaults:
                for key, value in defaults.items():
                    setattr(existing_instance, key, value)
            session.flush()
            return existing_instance

    @staticmethod
    def _get_or_create(
        session: Session,
        model: Type[ModelType],
        defaults: Optional[dict[str, Any]] = None,  # params for create
        **kwargs: Any,  # params for get
    ) -> ModelType:
        try:
            instance = DataBaseApi._query_with_for_update(session, model, **kwargs)
            return DataBaseApi._create_or_update_instance(
                session,
                model,
                instance,
                defaults=None,
                create_defaults=defaults,
                **kwargs,
            )
        except Exception:
            session.rollback()
            logger.exception("Failed to get or create %s with params %s", model.__name__, kwargs)
            raise

    @staticmethod
    def _update_or_create(
        session: Session,
        model: Type[ModelType],
        defaults: Optional[dict[str, Any]] = None,  # params for update
        create_defaults: Optional[dict[str, Any]] = None,  # params for create
        **kwargs: Any,  # params for get
    ) -> ModelType:
        try:
            instance = DataBaseApi._query_with_for_update(session, model, **kwargs)
            return DataBaseApi._create_or_update_instance(session, model, instance, defaults, create_defaults, **kwargs)
        except Exception:
            session.rollback()
            logger.exception("Failed to update or create %s with params %s", model.__name__, kwargs)
            raise

    @staticmethod
    def _get_or_create_sfu_grade(
        session: Session,
        user_on_course_id: int,
        task_id: int,
    ) -> models.Grade:
        """Get or create a Grade with SELECT FOR UPDATE to prevent concurrent modifications.

        :param session: SQLAlchemy session
        :param user_on_course_id: ID of the UserOnCourse
        :param task_id: ID of the Task
        :return: The existing or newly created Grade
        """
        try:
            grade = DataBaseApi._query_with_for_update(
                session, models.Grade, user_on_course_id=user_on_course_id, task_id=task_id
            )
            return DataBaseApi._create_or_update_instance(
                session,
                models.Grade,
                grade,
                create_defaults={"score": 0},
                user_on_course_id=user_on_course_id,
                task_id=task_id,
            )
        except Exception:
            session.rollback()
            logger.exception(
                f"Failed to get or create grade for user_on_course_id={user_on_course_id}, task_id={task_id}"
            )
            raise

    @staticmethod
    def _get_task_by_name_and_course_id(session: Session, name: str, course_id: int) -> models.Task:
        logger.debug("Fetching task '%s' for course_id=%s", name, course_id)
        return (
            session.query(models.Task).filter_by(name=name).join(models.TaskGroup).filter_by(course_id=course_id).one()
        )

    @staticmethod
    def _update_deadline_for_task_group(
        session: Session,
        task_group: models.TaskGroup,
        deadline_start: datetime,
        deadline_steps: dict[Any, Any],  # json steps
        deadline_end: datetime,
    ) -> None:
        if task_group.deadline_id is None:
            deadline = DataBaseApi._create(
                session, models.Deadline, start=deadline_start, steps=deadline_steps, end=deadline_end
            )
            DataBaseApi._update(session, models.TaskGroup, defaults={"deadline_id": deadline.id}, id=task_group.id)
            logger.info("Created new deadline for task group '%s'", task_group.name)
        else:
            DataBaseApi._update(
                session,
                models.Deadline,
                defaults={"start": deadline_start, "steps": deadline_steps, "end": deadline_end},
                id=task_group.deadline.id,
            )
            logger.info("Updated deadline for task group '%s'", task_group.name)

    def _get_all_grades(
        self,
        user_on_course: models.UserOnCourse,
        enabled: bool | None = None,
        started: bool | None = None,
        only_bonus: bool = False,
        include_bonus_score: bool = False,
    ) -> Iterable["models.Grade"]:
        query = (
            user_on_course.grades.options(selectinload(models.Grade.task))
            .join(models.Task)
            .join(models.TaskGroup)
            .join(models.Deadline)
        )

        if enabled is not None:
            cond = and_(models.Task.enabled == enabled, models.TaskGroup.enabled == enabled)
            if include_bonus_score:
                cond = or_(cond, models.Task.name == "bonus_score")
            query = query.filter(cond)

        if started is not None:
            if started:
                query = query.filter(self.get_now_with_timezone(user_on_course.course.name) >= models.Deadline.start)
            else:
                query = query.filter(self.get_now_with_timezone(user_on_course.course.name) < models.Deadline.start)

        if only_bonus:
            query = query.filter(models.Task.is_bonus)

        return query.all()

    def _get_all_tasks(
        self,
        session: Session,
        course_name: str,
        enabled: bool | None = None,
        started: bool | None = None,
        is_bonus: bool | None = None,
    ) -> Iterable["models.Task"]:
        course = DataBaseApi._get(session, models.Course, name=course_name)

        query = (
            session.query(models.Task)
            .join(models.TaskGroup)
            .join(models.Deadline)
            .filter(models.TaskGroup.course_id == course.id)
        )

        if enabled is not None:
            query = query.filter(and_(models.Task.enabled == enabled, models.TaskGroup.enabled == enabled))

        if is_bonus is not None:
            query = query.filter(models.Task.is_bonus == is_bonus)

        if started is not None:
            now = self.get_now_with_timezone(course_name)
            if started:
                query = query.filter(now >= models.Deadline.start)
            else:
                query = query.filter(now < models.Deadline.start)

        return query.all()

    @staticmethod
    def _get_course_users_on_courses_count(
        session: Session,
        course_name: str,
    ) -> int:
        course = DataBaseApi._get(session, models.Course, name=course_name)

        return session.query(func.count(models.UserOnCourse.id)).filter_by(course_id=course.id).one()[0]

    def _get_tasks_submits_count(
        self,
        session: Session,
        course_name: str,
        program_managers_subquery: Select[tuple[int]] | None = None,
    ) -> list[Row[tuple[int, str, int]]]:
        """Get count of task submits, optionally excluding program managers.

        :param session: Database session
        :param course_name: Name of the course
        :param program_managers_subquery: Subquery to select user IDs to exclude (program managers)
        :return: List of (task_id, task_name, submits_count) tuples
        """
        join_conditions = [Grade.task_id == Task.id]
        if program_managers_subquery is not None:
            join_conditions.append(
                Grade.user_on_course_id.in_(
                    select(UserOnCourse.id).where(
                        and_(
                            UserOnCourse.course_id == Course.id,
                            ~UserOnCourse.user_id.in_(program_managers_subquery),
                        )
                    )
                )
            )

        query = (
            session.query(
                Task.id,
                Task.name,
                func.count(Grade.id),
            )
            .join(TaskGroup, Task.group_id == TaskGroup.id)
            .join(Course, Course.id == TaskGroup.course_id)
            .join(Deadline, TaskGroup.deadline_id == Deadline.id)
            .outerjoin(Grade, and_(*join_conditions))
        )

        return (
            query.filter(
                Course.name == course_name,
                Task.enabled.is_(True),
                TaskGroup.enabled.is_(True),
                self.get_now_with_timezone(course_name) >= models.Deadline.start,
            )
            .group_by(Task.id, Task.name)
            .all()
        )

    def update_student_comment(self, course_name: str, username: str, comment: str | None) -> None:
        logger.info("Updating student comment course=%s user=%s", course_name, username)
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                user_on_course = self._get_user_on_course(session, username, course, for_update=True)

                user_on_course.comment = comment
                session.commit()

                logger.info("Updated comment for user=%s course=%s", username, course_name)
            except NoResultFound:
                logger.error(f"User {username} not found in course {course_name}")
                raise

    def create_namespace(
        self,
        name: str,
        slug: str,
        description: str | None,
        gitlab_group_id: int,
        created_by_username: str,
    ) -> models.Namespace:
        """Create a new namespace and assign creator as namespace_admin.

        :param name: Display name of the namespace
        :param slug: URL slug for the namespace
        :param description: Optional description
        :param gitlab_group_id: GitLab group ID
        :param created_by_username: manytask username of the creator
        :return: Created Namespace object
        :raises IntegrityError: If slug or gitlab_group_id already exists
        """
        with self._session_create() as session:
            try:
                logger.info("Creating namespace name=%s slug=%s for user=%s", name, slug, created_by_username)

                creator = self._get(session, models.User, username=created_by_username)

                namespace = self._create(
                    session,
                    models.Namespace,
                    slug=slug,
                    name=name,
                    gitlab_group_id=gitlab_group_id,
                    description=description,
                    created_by_id=creator.id,
                )

                self._create(
                    session,
                    models.UserOnNamespace,
                    user_id=creator.id,
                    namespace_id=namespace.id,
                    role=models.UserOnNamespaceRole.NAMESPACE_ADMIN,
                    assigned_by_id=creator.id,
                )

                logger.info(
                    "Namespace created successfully id=%s slug=%s, creator %s assigned as namespace_admin",
                    namespace.id,
                    slug,
                    created_by_username,
                )

                return namespace

            except IntegrityError as e:
                session.rollback()
                logger.error("Failed to create namespace slug=%s: %s", slug, str(e))
                raise

    def update_namespace(self, namespace_id: int, name: str, description: str | None) -> models.Namespace:
        """Update the display name and description of an existing namespace."""
        logger.info("Updating namespace id=%s", namespace_id)
        with self._session_create() as session:
            namespace = self._get(session, models.Namespace, id=namespace_id)
            namespace.name = name
            namespace.description = description
            session.commit()
            logger.info("Updated namespace id=%s", namespace_id)
            session.refresh(namespace)
            session.expunge(namespace)
            return namespace

    def delete_namespace(self, namespace_id: int, name: str) -> None:
        """Delete an empty namespace after confirming its current name."""
        logger.info("Deleting namespace id=%s", namespace_id)
        with self._session_create() as session:
            # Block concurrent renames and FK inserts while checking and deleting.
            namespace = session.query(models.Namespace).filter_by(id=namespace_id).with_for_update().one()
            if name != namespace.name:
                logger.warning("Cannot delete namespace id=%s: name does not match", namespace_id)
                raise ValueError("Namespace name does not match")
            if session.query(models.Course.id).filter_by(namespace_id=namespace_id).first() is not None:
                logger.warning("Cannot delete namespace id=%s: courses still exist", namespace_id)
                raise NamespaceNotEmptyError("Cannot delete namespace: it still contains courses")
            session.delete(namespace)
            session.commit()
            logger.info("Deleted namespace id=%s", namespace_id)

    def get_all_namespaces(self) -> list[models.Namespace]:
        """Get all namespaces (for Instance Admin).

        :return: List of all Namespace objects
        """
        with self._session_create() as session:
            logger.debug("Fetching all namespaces")
            namespaces = session.query(models.Namespace).all()
            logger.info("Fetched %d namespaces", len(namespaces))
            session.expunge_all()
            return namespaces

    def get_user_namespaces(self, username: str) -> list[tuple[models.Namespace, str]]:
        """Get namespaces where user has a role.

        :param username: manytask username
        :return: List of tuples (Namespace, role_name)
        """
        with self._session_create() as session:
            logger.debug("Fetching namespaces for user=%s", username)

            try:
                user = self._get(session, models.User, username=username)
            except NoResultFound:
                logger.warning("User %s not found", username)
                return []

            results = (
                session.query(models.Namespace, models.UserOnNamespace.role)
                .join(models.UserOnNamespace, models.UserOnNamespace.namespace_id == models.Namespace.id)
                .filter(models.UserOnNamespace.user_id == user.id)
                .all()
            )

            logger.info("User %s has access to %d namespaces", username, len(results))

            namespace_role_pairs = [(ns, role.value) for ns, role in results]
            session.expunge_all()

            return namespace_role_pairs

    def get_namespace_by_id(self, namespace_id: int, username: str) -> tuple[models.Namespace, str | None]:
        """Get namespace by ID with access control.

        Instance Admin can access any namespace (role=None).
        Regular users can only access namespaces where they have a role.

        :param namespace_id: ID of the namespace
        :param username: manytask username to check access
        :return: (Namespace, role) where role=None for Instance Admin
        :raises NoResultFound: if namespace doesn't exist
        :raises PermissionError: if user doesn't have access
        """
        with self._session_create() as session:
            logger.debug("Fetching namespace id=%s for user=%s", namespace_id, username)

            try:
                namespace = self._get(session, models.Namespace, id=namespace_id)
            except NoResultFound:
                logger.warning("Namespace id=%s not found", namespace_id)
                raise PermissionError(f"Access denied to namespace {namespace_id}")

            try:
                user = self._get(session, models.User, username=username)
            except NoResultFound:
                logger.warning("User %s not found", username)
                raise PermissionError(f"Access denied to namespace {namespace_id}")

            if user.is_instance_admin:
                logger.info("Instance Admin %s accessing namespace id=%s", username, namespace_id)
                session.expunge(namespace)
                return (namespace, None)

            try:
                user_on_namespace = self._get(
                    session,
                    models.UserOnNamespace,
                    user_id=user.id,
                    namespace_id=namespace_id,
                )
                role = user_on_namespace.role.value
                logger.info("User %s has role %s in namespace id=%s", username, role, namespace_id)
                session.expunge(namespace)
                return (namespace, role)
            except NoResultFound:
                logger.warning("User %s has no access to namespace id=%s", username, namespace_id)
                raise PermissionError(f"Access denied to namespace {namespace_id}")

    def add_user_to_namespace(
        self,
        namespace_id: int,
        username: str,
        role: str,
        assigned_by_username: str,
    ) -> models.UserOnNamespace:
        """Add a user to a namespace with a specific role.

        :param namespace_id: ID of the namespace
        :param username: manytask username of the user to add
        :param role: Role to assign ("namespace_admin" or "program_manager")
        :param assigned_by_username: Username of the user assigning the role
        :return: Created UserOnNamespace object
        :raises NoResultFound: If user or namespace not found
        :raises ValueError: If role is invalid
        :raises IntegrityError: If user already has a role in this namespace
        """
        with self._session_create() as session:
            logger.info(
                "Adding user %s to namespace_id=%s with role=%s by user %s",
                username,
                namespace_id,
                role,
                assigned_by_username,
            )

            try:
                user = self._get(session, models.User, username=username)
            except NoResultFound:
                logger.error("User %s not found", username)
                raise NoResultFound(f"User {username} not found")

            try:
                namespace = self._get(session, models.Namespace, id=namespace_id)
            except NoResultFound:
                logger.error("Namespace with id=%s not found", namespace_id)
                raise NoResultFound(f"Namespace with id={namespace_id} not found")

            try:
                assigned_by = self._get(session, models.User, username=assigned_by_username)
            except NoResultFound:
                logger.error("Assigning user %s not found", assigned_by_username)
                raise NoResultFound(f"User {assigned_by_username} not found")

            if role == ROLE_NAMESPACE_ADMIN:
                role_enum = models.UserOnNamespaceRole.NAMESPACE_ADMIN
            elif role == ROLE_PROGRAM_MANAGER:
                role_enum = models.UserOnNamespaceRole.PROGRAM_MANAGER
            else:
                logger.error("Invalid role: %s", role)
                raise ValueError(f"Invalid role: {role}. Must be '{ROLE_NAMESPACE_ADMIN}' or '{ROLE_PROGRAM_MANAGER}'")

            user_db_id = user.id
            username = user.username
            namespace_slug = namespace.slug

            user_on_namespace = models.UserOnNamespace(
                user_id=user.id,
                namespace_id=namespace.id,
                role=role_enum,
                assigned_by_id=assigned_by.id,
            )
            session.add(user_on_namespace)

            try:
                session.commit()

                session.refresh(user_on_namespace)

                logger.info(
                    "User %s (id=%s) added to namespace %s (id=%s) with role %s",
                    username,
                    user_db_id,
                    namespace_slug,
                    namespace_id,
                    role,
                )

                _ = user_on_namespace.id
                _ = user_on_namespace.user_id
                _ = user_on_namespace.namespace_id

                session.expunge(user_on_namespace)
                session.expunge(user)
                session.expunge(namespace)
                return user_on_namespace

            except IntegrityError:
                session.rollback()
                logger.warning(
                    "User id=%s (username=%s) already has a role in namespace id=%s",
                    user_db_id,
                    username,
                    namespace_id,
                )
                raise

    def get_namespace_users(self, namespace_id: int) -> list[tuple[int, str]]:
        """Get list of users with their roles in a namespace.

        :param namespace_id: ID of the namespace
        :return: List of tuples (user_id, role_string) where user_id is the database User.id
        """
        with self._session_create() as session:
            logger.debug("Fetching users for namespace_id=%s", namespace_id)

            results = (
                session.query(models.User.id, models.UserOnNamespace.role)
                .join(models.UserOnNamespace, models.UserOnNamespace.user_id == models.User.id)
                .filter(models.UserOnNamespace.namespace_id == namespace_id)
                .all()
            )

            logger.info("Found %d users in namespace_id=%s", len(results), namespace_id)

            user_role_pairs = [(user_id, role.value) for user_id, role in results]

            return user_role_pairs

    def remove_user_from_namespace(self, namespace_id: int, user_id: int) -> tuple[str, str]:
        """Remove a user from a namespace.

        :param namespace_id: ID of the namespace
        :param user_id: Database User.id (not rms_id)
        :return: Tuple of (role_string, rms_id) of the removed user
        :raises NoResultFound: If the user is not in the namespace
        """
        with self._session_create() as session:
            logger.info("Removing user_id=%s from namespace_id=%s", user_id, namespace_id)

            try:
                user_on_namespace = self._get(
                    session,
                    models.UserOnNamespace,
                    user_id=user_id,
                    namespace_id=namespace_id,
                )

                role = user_on_namespace.role.value
                user = self._get(session, models.User, id=user_id)
                rms_id = user.rms_id
                username = user.username

                session.delete(user_on_namespace)
                session.commit()

                logger.info(
                    "Successfully removed user %s (id=%s, rms_id=%s) with role %s from namespace_id=%s",
                    username,
                    user_id,
                    rms_id,
                    role,
                    namespace_id,
                )

                return (role, rms_id)

            except NoResultFound:
                logger.warning("User id=%s not found in namespace_id=%s", user_id, namespace_id)
                raise NoResultFound(f"User {user_id} is not in namespace {namespace_id}")

    def update_user_role_in_namespace(self, namespace_id: int, user_id: int, new_role: str) -> tuple[str, str, str]:
        """Update a user's role in a namespace.

        If new_role is 'student', removes the user from the namespace entirely.
        Otherwise, updates the role to namespace_admin or program_manager.

        :param namespace_id: ID of the namespace
        :param user_id: Database User.id (not rms_id)
        :param new_role: New role ('namespace_admin', 'program_manager', or 'student')
        :return: Tuple of (old_role, new_role, rms_id)
        :raises NoResultFound: If the user is not in the namespace
        :raises ValueError: If the role is invalid
        """
        with self._session_create() as session:
            logger.info(
                "Updating role for user_id=%s in namespace_id=%s to %s",
                user_id,
                namespace_id,
                new_role,
            )

            try:
                user_on_namespace = self._get(
                    session,
                    models.UserOnNamespace,
                    user_id=user_id,
                    namespace_id=namespace_id,
                )

                old_role = user_on_namespace.role.value
                user = self._get(session, models.User, id=user_id)
                rms_id = user.rms_id
                username = user.username

                if new_role == "student":
                    # Remove from namespace entirely
                    session.delete(user_on_namespace)
                    session.commit()
                    logger.info(
                        "Demoted user %s (id=%s, rms_id=%s) from %s to student in namespace_id=%s",
                        username,
                        user_id,
                        rms_id,
                        old_role,
                        namespace_id,
                    )
                    return (old_role, "student", rms_id)

                elif new_role == ROLE_NAMESPACE_ADMIN:
                    user_on_namespace.role = models.UserOnNamespaceRole.NAMESPACE_ADMIN
                elif new_role == ROLE_PROGRAM_MANAGER:
                    user_on_namespace.role = models.UserOnNamespaceRole.PROGRAM_MANAGER
                else:
                    raise ValueError(
                        f"Invalid role: {new_role}. Must be 'namespace_admin', 'program_manager', or 'student'"
                    )

                session.commit()
                logger.info(
                    "Updated role for user %s (id=%s, rms_id=%s) from %s to %s in namespace_id=%s",
                    username,
                    user_id,
                    rms_id,
                    old_role,
                    new_role,
                    namespace_id,
                )
                return (old_role, new_role, rms_id)

            except NoResultFound:
                logger.warning("User id=%s not found in namespace_id=%s", user_id, namespace_id)
                raise NoResultFound(f"User {user_id} is not in namespace {namespace_id}")

    def get_namespace_courses(self, namespace_id: int) -> list[dict[str, Any]]:
        """Get list of courses in a namespace with information about owners.

        :param namespace_id: ID of the namespace
        :return: List of dictionaries with course information:
            - id: Course database ID
            - name: Course name
            - status: Course status (value string)
            - gitlab_course_group: GitLab group path
            - owners: List of owner usernames
        """
        with self._session_create() as session:
            logger.info("Fetching courses for namespace_id=%s", namespace_id)

            courses = session.query(models.Course).filter_by(namespace_id=namespace_id).all()

            result = []
            for course in courses:
                course_admins = (
                    session.query(models.User.username)
                    .join(models.UserOnCourse)
                    .filter(
                        models.UserOnCourse.course_id == course.id,
                        models.UserOnCourse.is_course_admin,
                    )
                    .all()
                )

                owner_usernames = [admin[0] for admin in course_admins]

                result.append(
                    {
                        "id": course.id,
                        "name": course.name,
                        "status": course.status.value,
                        "gitlab_course_group": course.gitlab_course_group,
                        "owners": owner_usernames,
                    }
                )

            logger.info("Found %d courses for namespace_id=%s", len(result), namespace_id)
            return result

    def add_course_owners(
        self,
        course_id: int,
        owner_rms_ids: list[str],
        namespace_id: int,
    ) -> list[str]:
        """Add owners to a course.

        Validates that each owner has namespace_admin role in the course's namespace,
        then adds them as course admins.

        :param course_id: ID of the course
        :param owner_rms_ids: List of RMS IDs (GitLab user IDs) to add as owners
        :param namespace_id: ID of the namespace (for validation)
        :return: List of successfully added user RMS IDs
        :raises ValueError: If any owner doesn't have namespace_admin role in the namespace
        :raises NoResultFound: If course or users not found
        """
        with self._session_create() as session:
            logger.info(
                "Adding owners to course_id=%s: rms_ids=%s (validating against namespace_id=%s)",
                course_id,
                owner_rms_ids,
                namespace_id,
            )

            if not owner_rms_ids:
                logger.info("No owners to add")
                return []

            try:
                course = self._get(session, models.Course, id=course_id)
            except NoResultFound:
                logger.error("Course id=%s not found", course_id)
                raise NoResultFound(f"Course {course_id} not found")

            if course.namespace_id != namespace_id:
                logger.error(
                    "Course id=%s belongs to namespace_id=%s, not %s",
                    course_id,
                    course.namespace_id,
                    namespace_id,
                )
                raise ValueError(f"Course {course_id} does not belong to namespace {namespace_id}")

            added_owners = []

            for rms_id in owner_rms_ids:
                try:
                    user = self._get(session, models.User, rms_id=rms_id)

                    try:
                        user_on_namespace = self._get(
                            session,
                            models.UserOnNamespace,
                            user_id=user.id,
                            namespace_id=namespace_id,
                        )

                        if user_on_namespace.role != models.UserOnNamespaceRole.NAMESPACE_ADMIN:
                            logger.error(
                                "User %s (rms_id=%s) has role %s in namespace_id=%s, not namespace_admin",
                                user.username,
                                rms_id,
                                user_on_namespace.role.value,
                                namespace_id,
                            )
                            raise ValueError(
                                f"User with rms_id={rms_id} must have namespace_admin role in namespace {namespace_id}"
                            )
                    except NoResultFound:
                        logger.error(
                            "User %s (rms_id=%s) is not in namespace_id=%s",
                            user.username,
                            rms_id,
                            namespace_id,
                        )
                        raise ValueError(f"User with rms_id={rms_id} is not in namespace {namespace_id}")

                    self._update_or_create(
                        session,
                        models.UserOnCourse,
                        defaults={"is_course_admin": True},
                        user_id=user.id,
                        course_id=course_id,
                    )

                    logger.info(
                        "Added user %s (rms_id=%s, id=%s) as owner of course_id=%s",
                        user.username,
                        rms_id,
                        user.id,
                        course_id,
                    )

                    added_owners.append(rms_id)

                except NoResultFound:
                    logger.error("User with rms_id=%s not found in database", rms_id)
                    raise ValueError(f"User with rms_id={rms_id} not found")

            session.commit()

            logger.info(
                "Successfully added %d owners to course_id=%s",
                len(added_owners),
                course_id,
            )

            return added_owners

    def get_course_id_by_name(self, course_name: str) -> int | None:
        """Get course database ID by course name.

        :param course_name: Name of the course
        :return: Course ID if found, None otherwise
        """
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                return course.id
            except NoResultFound:
                return None

    def calculate_and_save_grade(
        self,
        course_name: str,
        username: str,
        student_scores_data: dict[str, Any],
    ) -> int:
        """Calculate and save final grade for a student.

        Delegates calculation to calculate_effective_grade() and persists the result.
        Override is NOT touched by this method.

        :param course_name: course name
        :param username: student's manytask username
        :param student_scores_data: dict with student scores, percent, large_count, etc.
        :return: calculated final grade
        """
        logger.info("Calculating and saving grade course=%s user=%s", course_name, username)
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                user_on_course = self._get_user_on_course(session, username, course, for_update=True)
                grades_config = DataBaseApi._build_grades_config(course)

                final_grade = calculate_effective_grade(
                    course.status,
                    grades_config,
                    student_scores_data,
                    user_on_course.final_grade,
                )

                user_on_course.final_grade = final_grade
                session.commit()

                logger.info(
                    f"Calculated and saved grade for {username} in {course_name}: "
                    f"final_grade={final_grade} (status={course.status.value})"
                )

                return final_grade

            except NoResultFound:
                logger.error(f"User {username} not found in course {course_name}")
                raise

    def recalculate_all_grades(self, course_name: str) -> None:
        """Recalculate and save grades for all students on the course.

        Call after changing grade configuration to keep saved grades in sync.
        Skips students with final_grade_override.
        """
        logger.info("Recalculating all grades for course=%s", course_name)
        scores_and_names = self.get_all_scores_with_names(course_name)
        grades_config = self.get_grades(course_name)
        course = self.get_course(course_name)
        if course is None:
            raise ValueError(f"Course {course_name} not found")

        large_tasks = []
        max_score: int = 0
        for group in self.get_groups(course_name, enabled=True, started=True):
            for task in group.tasks:
                if task.enabled:
                    if not task.is_bonus:
                        max_score += task.score
                    if task.is_large:
                        large_tasks.append(task.name)

        grades_to_save: dict[str, int] = {}

        for username, student in scores_and_names.items():
            if student.final_grade_override is not None:
                continue

            total_score = student.total_score

            row: dict[str, Any] = {
                "total_score": total_score,
                "percent": calculate_percent(total_score, max_score),
                "large_count": student.count_solved_large_tasks(large_tasks),
            }

            grades_to_save[username] = calculate_effective_grade(
                course.status,
                grades_config,
                row,
                student.final_grade,
            )

        self._batch_update_grades(course_name, grades_to_save)
        logger.info(f"Recalculated all grades for {course_name} ({len(grades_to_save)} students)")

    def _batch_update_grades(self, course_name: str, grades: dict[str, int]) -> None:
        """Batch update final_grade for multiple students in a single transaction.

        Does NOT touch final_grade_override.

        :param course_name: course name
        :param grades: dict mapping username to new final_grade
        """
        if not grades:
            return

        logger.info("Updating saved grades for %s students in course=%s", len(grades), course_name)
        with self._session_create() as session:
            course = self._get(session, models.Course, name=course_name)

            user_on_courses = (
                session.query(UserOnCourse)
                .join(User, User.id == UserOnCourse.user_id)
                .options(joinedload(UserOnCourse.user))
                .filter(
                    UserOnCourse.course_id == course.id,
                    User.username.in_(grades.keys()),
                )
                .all()
            )

            username_to_uoc = {}
            for uoc in user_on_courses:
                username_to_uoc[uoc.user.username] = uoc

            for username, grade in grades.items():
                matched_uoc = username_to_uoc.get(username)
                if matched_uoc is not None:
                    matched_uoc.final_grade = grade

            session.commit()
            logger.info(f"Batch updated grades for {len(grades)} students in {course_name}")

    def get_effective_grade(self, course_name: str, username: str) -> int:
        """Get effective grade for student (override if exists, otherwise final_grade).

        :param course_name: course name
        :param username: student username
        :return: effective grade (0 if no grade exists)
        """
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                user_on_course = self._get_user_on_course(session, username, course)

                # If override exists, use it
                if user_on_course.final_grade_override is not None:
                    logger.debug(f"Using override grade for {username}: {user_on_course.final_grade_override}")
                    return user_on_course.final_grade_override

                # Otherwise use final_grade
                if user_on_course.final_grade is not None:
                    return user_on_course.final_grade

                return 0

            except NoResultFound:
                logger.warning(f"User {username} not found in course {course_name}")
                return 0

    def override_grade(self, course_name: str, username: str, new_grade: int) -> None:
        """Set manual grade override for a student.

        :param course_name: course name
        :param username: student's manytask username
        :param new_grade: new grade value to set manually
        """
        logger.info("Setting grade override course=%s user=%s grade=%s", course_name, username, new_grade)
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                user_on_course = self._get_user_on_course(session, username, course, for_update=True)

                user_on_course.final_grade_override = new_grade
                session.commit()

                logger.info(f"Set grade override for {username} in {course_name}: {new_grade}")
            except NoResultFound:
                logger.error(f"User {username} not found in course {course_name}")
                raise

    def clear_grade_override(self, course_name: str, username: str) -> None:
        """Clear manual grade override for a student.

        :param course_name: course name
        :param username: student's manytask username
        """
        logger.info("Clearing grade override course=%s user=%s", course_name, username)
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                user_on_course = self._get_user_on_course(session, username, course, for_update=True)

                user_on_course.final_grade_override = None
                session.commit()

                logger.info(f"Cleared grade override for {username} in {course_name}")
            except NoResultFound:
                logger.error(f"User {username} not found in course {course_name}")
                raise

    def is_grade_overridden(self, course_name: str, username: str) -> bool:
        """Check if student's grade is manually overridden.

        :param course_name: course name
        :param username: student's manytask username
        :return: True if grade is overridden, False otherwise
        """
        with self._session_create() as session:
            try:
                course = self._get(session, models.Course, name=course_name)
                user_on_course = self._get_user_on_course(session, username, course)

                return user_on_course.final_grade_override is not None

            except NoResultFound:
                logger.warning(f"User {username} not found in course {course_name}")
                return False
