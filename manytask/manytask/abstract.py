from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable

from authlib.integrations.flask_client import OAuth

from .config import ManytaskConfig, ManytaskFinalGradeConfig, ManytaskGroupConfig, ManytaskTaskConfig
from .course import Course, CourseConfig, CourseStatus, ProtectedBranchSettings
from .submission_contract import (
    ArchiveObject,
    ArchiveState,
    ProviderPush,
    RunRegistration,
    SubmissionArchive,
    SubmissionReceipt,
)
from .verdict import SubmissionVerdict


@dataclass
class RmsUser:
    id: str
    username: str
    name: str

    def __repr__(self) -> str:
        return f"RmsUser(username={self.username})"


@dataclass
class StoredUser:
    username: str
    first_name: str
    last_name: str
    rms_id: str
    auth_id: int
    user_id: int
    instance_admin: bool = False

    def __repr__(self) -> str:
        return f"StoredUser(username={self.username})"

    @property
    def rms_identity(self) -> RmsUser:
        return RmsUser(id=self.rms_id, username=self.username, name=f"{self.first_name} {self.last_name}")


@dataclass
class CourseListEntry:
    """Course metadata and the viewer's roles for the course list."""

    name: str
    status: CourseStatus
    namespace_id: int | None
    namespace_slug: str | None
    is_course_admin: bool = False
    namespace_role: str | None = None


@dataclass
class CourseAccessUser:
    """A user who has some kind of admin access to a course.

    Access may come from three different scopes, which overlap: a user can be an
    instance admin *and* a course admin at the same time. ``access_levels`` therefore
    holds every level that applies, using the role constants from
    :mod:`manytask.models` (``instance_admin``, ``namespace_admin``,
    ``program_manager``, ``course_admin``).
    """

    username: str
    first_name: str
    last_name: str
    access_levels: list[str] = field(default_factory=list)

    def __repr__(self) -> str:
        return f"CourseAccessUser(username={self.username}, access_levels={self.access_levels})"


@dataclass
class TaskScore:
    """Score of a single task of a single student."""

    score: int
    is_solved: bool


@dataclass(frozen=True)
class SubmissionReport:
    """One reported attempt; score is in points before deadline penalties, or unavailable."""

    submit_time: datetime
    verdict: SubmissionVerdict = SubmissionVerdict.OK
    score: int | None = None
    run_id: int | None = None


@dataclass
class StudentCourseScores:
    """Scores, name and grade data of a single student on a single course."""

    username: str
    first_name: str
    last_name: str
    task_scores: dict[str, TaskScore] = field(default_factory=dict)
    final_grade: int | None = None
    final_grade_override: int | None = None
    comment: str | None = None
    is_admin: bool = False
    """True if the user is a course admin, namespace admin, instance admin, or program manager.

    Used to hide admin/staff accounts from the all-scores table when viewed by regular
    students, while still allowing admin viewers to see them (typically grayed out).
    """

    def __repr__(self) -> str:
        return f"StudentCourseScores(username={self.username}, tasks={len(self.task_scores)})"

    @property
    def scores(self) -> dict[str, int]:
        """Task name to score mapping, without the `is_solved` flag."""
        return {task_name: task_score.score for task_name, task_score in self.task_scores.items()}

    @property
    def total_score(self) -> int:
        """Sum of the scores of all the tasks."""
        return sum(task_score.score for task_score in self.task_scores.values())

    def count_solved_large_tasks(self, large_tasks: Iterable[str]) -> int:
        """Count enabled, started large tasks marked as solved."""
        return sum(
            1 for task_name in large_tasks if task_name in self.task_scores and self.task_scores[task_name].is_solved
        )


class StorageApi(ABC):
    @abstractmethod
    def get_scores(
        self,
        course_name: str,
        username: str,
    ) -> dict[str, int]: ...

    @abstractmethod
    def get_solved_tasks(self, course_name: str, username: str) -> set[str]:
        """Names of the user's tasks marked as `is_solved`."""
        ...

    @abstractmethod
    def get_bonus_score(
        self,
        course_name: str,
        username: str,
    ) -> int: ...

    @abstractmethod
    def get_stored_user_by_username(
        self,
        username: str,
    ) -> StoredUser: ...

    @abstractmethod
    def get_stored_user_by_rms_id(
        self,
        rms_id: str,
    ) -> StoredUser | None: ...

    @abstractmethod
    def get_stored_user_by_auth_id(
        self,
        auth_id: int,
    ) -> StoredUser | None: ...

    @abstractmethod
    def check_if_instance_admin(
        self,
        username: str,
    ) -> bool: ...

    @abstractmethod
    def check_if_course_admin(
        self,
        course_name: str,
        username: str,
    ) -> bool: ...

    @abstractmethod
    def sync_user_on_course(self, course_name: str, username: str, course_admin: bool) -> None: ...

    @abstractmethod
    def get_all_scores_with_names(
        self, course_name: str, *, username: str | None = None
    ) -> dict[str, StudentCourseScores]: ...

    @abstractmethod
    def update_student_comment(self, course_name: str, username: str, comment: str | None) -> None: ...

    @abstractmethod
    def get_grades(self, course_name: str) -> ManytaskFinalGradeConfig: ...

    @abstractmethod
    def get_stats(self, course_name: str) -> dict[str, float]: ...

    @abstractmethod
    def store_score(
        self,
        course_name: str,
        username: str,
        task_name: str,
        update_fn: Callable[..., Any],
        *,
        is_solved: bool | None = None,
    ) -> int: ...

    @abstractmethod
    def store_submission(
        self,
        course_name: str,
        username: str,
        task_name: str,
        submission: SubmissionReport,
        update_fn: Callable[..., Any] | None = None,
    ) -> SubmissionReceipt:
        """Store an attempt and score atomically, or return the receipt for a replay."""
        ...

    @abstractmethod
    def register_submission_push(self, push: ProviderPush) -> int: ...

    @abstractmethod
    def start_submission_run(self, push_id: int, registration: RunRegistration) -> int: ...

    @abstractmethod
    def get_submission_archive(self, push_id: int) -> SubmissionArchive: ...

    @abstractmethod
    def store_submission_archive(
        self, push_id: int, state: ArchiveState, archive: ArchiveObject | None = None
    ) -> SubmissionArchive: ...

    @abstractmethod
    def create_course(
        self,
        settings_config: CourseConfig,
    ) -> bool: ...

    @abstractmethod
    def edit_course(
        self,
        settings_config: CourseConfig,
    ) -> bool: ...

    @abstractmethod
    def delete_course(self, course_name: str) -> bool:
        """Delete an empty course; return False if missing, raise if users are registered."""
        ...

    @abstractmethod
    def update_course(
        self,
        course_name: str,
        config: ManytaskConfig,
    ) -> None: ...

    @abstractmethod
    def rms_settings_reconcile_needed(self, course_name: str) -> bool: ...

    @abstractmethod
    def clear_rms_settings_pending(self, course_name: str) -> None: ...

    @abstractmethod
    def get_course(
        self,
        course_name: str,
    ) -> Course | None: ...

    @abstractmethod
    def find_task(self, course_name: str, task_name: str) -> tuple[Course, ManytaskGroupConfig, ManytaskTaskConfig]: ...

    @abstractmethod
    def get_groups(
        self,
        course_name: str,
        enabled: bool | None = None,
        started: bool | None = None,
        now: datetime | None = None,
    ) -> list[ManytaskGroupConfig]: ...

    @abstractmethod
    def get_now_with_timezone(self, course_name: str) -> datetime: ...

    @abstractmethod
    def max_score(self, course_name: str, started: bool | None = True) -> int: ...

    @abstractmethod
    def max_score_started(self, course_name: str) -> int: ...

    @abstractmethod
    def sync_and_get_admin_status(self, course_name: str, username: str, course_admin: bool) -> bool: ...

    @abstractmethod
    def check_user_on_course(self, course_name: str, username: str) -> bool: ...

    @abstractmethod
    def update_or_create_user(
        self, username: str, first_name: str, last_name: str, rms_id: str, auth_id: int
    ) -> None: ...

    @abstractmethod
    def get_user_courses_names_with_statuses(self, username: str) -> list[tuple[str, CourseStatus]]: ...

    @abstractmethod
    def get_all_courses_names_with_statuses(self) -> list[tuple[str, CourseStatus]]: ...

    @abstractmethod
    def get_namespace_admin_namespaces(self, username: str) -> list[int]: ...

    @abstractmethod
    def get_admin_namespaces_with_user_counts(
        self, username: str, *, is_instance_admin: bool
    ) -> list[tuple[Any, int]]: ...

    @abstractmethod
    def get_visible_courses(self, username: str, *, is_instance_admin: bool) -> list[CourseListEntry]: ...

    @abstractmethod
    def get_all_users(self) -> list[StoredUser]: ...

    @abstractmethod
    def get_course_users_with_admin_status(self, course_name: str) -> list[tuple[StoredUser, bool]]: ...

    @abstractmethod
    def get_course_access_users(self, course_name: str) -> list[CourseAccessUser]: ...

    @abstractmethod
    def set_instance_admin_status(
        self,
        username: str,
        is_admin: bool,
    ) -> None: ...

    @abstractmethod
    def set_course_admin_status(
        self,
        course_name: str,
        username: str,
        is_admin: bool,
    ) -> None: ...

    @abstractmethod
    def update_user_profile(self, username: str, new_first_name: str | None, new_last_name: str | None) -> None: ...

    @abstractmethod
    def create_namespace(
        self,
        name: str,
        slug: str,
        description: str | None,
        gitlab_group_id: int,
        created_by_username: str,
    ) -> Any: ...

    @abstractmethod
    def get_all_namespaces(self) -> list[Any]: ...

    @abstractmethod
    def get_user_namespaces(self, username: str) -> list[tuple[Any, str]]: ...

    @abstractmethod
    def get_namespace_by_id(self, namespace_id: int, username: str) -> tuple[Any, str | None]: ...

    @abstractmethod
    def update_namespace(self, namespace_id: int, name: str, description: str | None) -> Any: ...

    @abstractmethod
    def delete_namespace(self, namespace_id: int, name: str) -> None: ...

    @abstractmethod
    def add_user_to_namespace(
        self,
        namespace_id: int,
        username: str,
        role: str,
        assigned_by_username: str,
    ) -> Any: ...

    @abstractmethod
    def get_namespace_users(self, namespace_id: int) -> list[tuple[int, str]]: ...

    @abstractmethod
    def add_course_owners(
        self,
        course_id: int,
        owner_rms_ids: list[str],
        namespace_id: int,
    ) -> list[str]:
        """
        :returns: list of successfully added user_rms_ids
        """
        ...

    @abstractmethod
    def get_stored_user_by_db_id(
        self,
        db_id: int,
    ) -> StoredUser | None: ...

    @abstractmethod
    def get_namespace_courses(self, namespace_id: int) -> list[dict[str, Any]]: ...

    @abstractmethod
    def remove_user_from_namespace(self, namespace_id: int, user_id: int) -> tuple[str, str]: ...

    @abstractmethod
    def update_user_role_in_namespace(self, namespace_id: int, user_id: int, new_role: str) -> tuple[str, str, str]: ...

    @abstractmethod
    def get_course_id_by_name(self, course_name: str) -> int | None: ...

    @abstractmethod
    def recalculate_all_grades(self, course_name: str) -> None: ...

    @abstractmethod
    def calculate_and_save_grade(
        self,
        course_name: str,
        username: str,
        student_scores_data: dict[str, Any],
    ) -> int: ...

    @abstractmethod
    def get_effective_grade(self, course_name: str, username: str) -> int: ...

    @abstractmethod
    def override_grade(self, course_name: str, username: str, new_grade: int) -> None: ...

    @abstractmethod
    def clear_grade_override(self, course_name: str, username: str) -> None: ...

    @abstractmethod
    def is_grade_overridden(self, course_name: str, username: str) -> bool: ...


class RmsApiException(Exception):
    pass


class RmsApi(ABC):
    _base_url: str

    @property
    def base_url(self) -> str:
        return self._base_url

    @abstractmethod
    def register_new_user(
        self,
        username: str,
        firstname: str,
        lastname: str,
        email: str,
        password: str,
    ) -> RmsUser: ...

    @abstractmethod
    def create_public_repo(
        self,
        course_group: str,
        course_public_repo: str,
    ) -> None: ...

    @abstractmethod
    def create_private_repo(
        self,
        course_group: str,
        repo_path: str,
        public_repo: str,
        students_group: str,
        course_name: str,
        template_language: str | None = None,
    ) -> None: ...

    @abstractmethod
    def create_students_group(
        self,
        course_students_group: str,
        parent_group_id: int | None = None,
    ) -> Any:
        """
        :returns: Group object or None
        """
        ...

    @abstractmethod
    def configure_course_manytask_token(
        self, public_repo: str, students_group: str, token: str, private_repo: str | None = None
    ) -> None: ...

    @abstractmethod
    def create_namespace_group(
        self,
        name: str,
        path: str,
        description: str | None = None,
    ) -> int: ...

    @abstractmethod
    def add_user_to_namespace_group(
        self,
        gitlab_group_id: int,
        rms_id: str,
    ) -> None: ...

    @abstractmethod
    def remove_user_from_namespace_group(
        self,
        gitlab_group_id: int,
        rms_id: str,
    ) -> None: ...

    @abstractmethod
    def check_project_exists(
        self,
        project_name: str,
        project_group: str,
    ) -> bool: ...

    @abstractmethod
    def check_user_has_repo_access(
        self,
        rms_user_id: str,
        project_name: str,
        project_group: str,
    ) -> bool: ...

    @abstractmethod
    def create_project(
        self,
        rms_user: RmsUser,
        course_students_group: str,
        course_public_repo: str,
        ci_config_path: str,
        protected_branches: list[ProtectedBranchSettings],
    ) -> None: ...

    @abstractmethod
    def list_group_projects(self, group_path: str) -> list[str]: ...

    @abstractmethod
    def ensure_project_settings(
        self,
        project: Any,
        ci_config_path: str,
        protected_branches: list[ProtectedBranchSettings],
    ) -> bool:
        """Apply ci_config_path/protected_branches to a project, writing only what differs.

        :param project: project path (str) or an already-fetched RMS project object
        :returns: whether anything was changed
        """
        ...

    @abstractmethod
    def get_url_for_task_base(self, course_public_repo: str, default_branch: str) -> str: ...

    @abstractmethod
    def get_url_for_repo(
        self,
        username: str,
        course_students_group: str,
    ) -> str: ...

    @abstractmethod
    def get_url_for_piplines(
        self,
        username: str,
        course_students_group: str,
    ) -> str: ...

    @abstractmethod
    def get_rms_user_by_id(
        self,
        user_id: str,
    ) -> RmsUser: ...

    @abstractmethod
    def get_rms_user_by_username(
        self,
        username: str,
    ) -> RmsUser: ...

    @abstractmethod
    def create_course_group(
        self,
        parent_group_id: int | None,
        course_name: str,
        course_slug: str,
    ) -> int:
        """
        :returns: course_group_id
        """
        ...

    @abstractmethod
    def delete_group(self, group_id: int) -> None: ...

    @abstractmethod
    def delete_project(self, project_id: int) -> None: ...

    @abstractmethod
    def get_group_path_by_id(self, group_id: int) -> str | None: ...


@dataclass
class AuthenticatedUser:
    id: int
    username: str

    def __repr__(self) -> str:
        return f"AuthenticatedUser(username={self.username})"


@dataclass
class ClientProfile:
    rms_id: str
    username: str

    def __repr__(self) -> str:
        return f"ClientProfile(rms_id={self.rms_id}, username={self.username})"


class AuthApi(ABC):
    @abstractmethod
    def check_user_is_authenticated(
        self,
        oauth: OAuth,
        oauth_access_token: str,
        oauth_refresh_token: str,
    ) -> bool: ...

    @abstractmethod
    def get_authenticated_user(
        self,
        oauth_access_token: str,
    ) -> AuthenticatedUser: ...
