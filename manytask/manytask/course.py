from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
DEFAULT_TIMEZONE = ZoneInfo("Europe/Moscow")


class CourseStatus(Enum):
    CREATED = "created"
    HIDDEN = "hidden"
    IN_PROGRESS = "in_progress"
    ALL_TASKS_ISSUED = "all_tasks_issued"
    DORESHKA = "doreshka"
    FINISHED = "finished"


def get_current_time(tz: ZoneInfo = DEFAULT_TIMEZONE) -> datetime:
    return datetime.now(tz=tz)


class ManytaskDeadlinesType(Enum):
    HARD = "hard"
    INTERPOLATE = "interpolate"


@dataclass
class ProtectedBranchSettings:
    """Desired GitLab protected-branch state for a single branch."""

    name: str
    push_access_level: str  # "no_access" | "developer" | "maintainer"
    merge_access_level: str  # "no_access" | "developer" | "maintainer"
    allow_force_push: bool


def resolve_effective_ci_config_path(configured: Optional[str], course_public_repo: str) -> str:
    return configured if configured else f".gitlab-ci.yml@{course_public_repo}"


def resolve_effective_protected_branches(
    configured: Optional[list[ProtectedBranchSettings]], default_branch: str
) -> list[ProtectedBranchSettings]:
    if configured:
        return configured
    return [
        ProtectedBranchSettings(
            name=default_branch,
            push_access_level="developer",
            merge_access_level="developer",
            allow_force_push=True,
        )
    ]


@dataclass(frozen=True)
class CourseRepository:
    id: str
    path: str
    url: str


@dataclass(frozen=True)
class CourseProvisioning:
    parent_group_id: int | None
    course_slug: str
    private_repo_path: str | None
    template_language: str | None
    operation_id: str
    resources: dict[str, str] = field(default_factory=dict)
    provider: str = "gitlab"
    owner_rms_ids: list[str] = field(default_factory=list)

    @property
    def next_step(self) -> str:
        if self.provider == "sourcecraft":
            return "public template" if "public repository" in self.resources else "public repository"
        stages = ["course group", "public repository", "students group"]
        if self.private_repo_path is not None:
            stages.append("private repository")
        return next((stage for stage in stages if stage not in self.resources), "CI variables")


@dataclass
class CourseConfig:
    """Configuration for Course settings."""

    course_name: str
    namespace_id: Optional[int]

    gitlab_course_group: str
    gitlab_course_public_repo: str
    gitlab_course_students_group: str
    gitlab_default_branch: str

    registration_secret: str
    token: str
    show_allscores: bool

    status: CourseStatus = CourseStatus.CREATED

    task_url_template: str = ""
    links: dict[str, str] = field(default_factory=dict)
    deadlines_type: ManytaskDeadlinesType = ManytaskDeadlinesType.HARD

    ci_config_path: Optional[str] = None
    protected_branches: Optional[list[ProtectedBranchSettings]] = None
    private_repo: CourseRepository | None = None
    provisioning: CourseProvisioning | None = None
    owner_rms_ids: list[str] = field(default_factory=list)


class Course:
    def __init__(
        self,
        config: CourseConfig,
    ):
        """Initialize Course with configuration.

        :param config: CourseConfig instance containing all necessary settings
        """

        self.course_name = config.course_name
        self.namespace_id = config.namespace_id

        self.__gitlab_course_group = config.gitlab_course_group
        self.__gitlab_course_public_repo = config.gitlab_course_public_repo
        self.__gitlab_course_students_group = config.gitlab_course_students_group
        self.__gitlab_default_branch = config.gitlab_default_branch

        self.registration_secret = config.registration_secret
        self.token = config.token
        self.show_allscores = config.show_allscores
        self.deadlines_type = config.deadlines_type

        self.status = config.status

        self.task_url_template = config.task_url_template
        self.links = config.links
        self.private_repo = config.private_repo
        self.provisioning = config.provisioning

        self.__ci_config_path = config.ci_config_path
        self.__protected_branches = config.protected_branches

    @property
    def ci_config_path(self) -> str:
        return resolve_effective_ci_config_path(self.__ci_config_path, self.gitlab_course_public_repo)

    @property
    def protected_branches(self) -> list[ProtectedBranchSettings]:
        return resolve_effective_protected_branches(self.__protected_branches, self.gitlab_default_branch)

    @property
    def gitlab_course_group(self) -> str:
        return self.__gitlab_course_group

    @property
    def gitlab_course_public_repo(self) -> str:
        return self.__gitlab_course_public_repo

    @property
    def gitlab_course_students_group(self) -> str:
        return self.__gitlab_course_students_group

    @property
    def gitlab_default_branch(self) -> str:
        return self.__gitlab_default_branch
