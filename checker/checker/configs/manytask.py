from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from checker.schedule import DeadlineMode, DeadlineSchedule
from checker.schedule import ManytaskDeadlinesType as ManytaskDeadlinesType
from pydantic import AnyUrl, Field, field_validator, model_validator

from .utils import CustomBaseModel, YamlLoaderMixin


class ManytaskSettingsConfig(CustomBaseModel):
    """Manytask settings."""

    course_name: str
    gitlab_base_url: AnyUrl
    public_repo: str
    students_group: str


class ManytaskUiConfig(CustomBaseModel):
    task_url_template: str  # $GROUP_NAME $TASK_NAME vars are available
    links: dict[str, str] = Field(default_factory=dict)

    @field_validator("task_url_template")
    @classmethod
    def check_task_url_template(cls, data: str | None) -> str | None:
        if data is not None and (
            not data.startswith("http://") and not data.startswith("https://")
        ):
            raise ValueError("task_url_template should be http or https")
        # if data is not None and "$GROUP_NAME" not in data and "$TASK_NAME" not in data:
        #     raise ValueError("task_url should contain at least one of $GROUP_NAME and $TASK_NAME vars")
        return data


class ManytaskTaskConfig(CustomBaseModel):
    task: str

    enabled: bool = True

    score: int
    # Minimum (threshold) score to consider large task completed
    min_score: int = 0
    special: int = 0

    is_bonus: bool = False
    is_large: bool = False
    is_special: bool = False

    # Note: use Optional/Union[...] instead of ... | None as pydantic does not support | in older python versions
    url: Optional[AnyUrl] = None

    @property
    def name(self) -> str:
        return self.task


class ManytaskGroupConfig(DeadlineSchedule, CustomBaseModel):
    group: str

    enabled: bool = True

    tasks: list[ManytaskTaskConfig] = Field(default_factory=list)

    @property
    def name(self) -> str:
        return self.group

    def get_percents_before_deadline(self) -> dict[float, datetime]:
        return {
            percent: self.get_deadline(date_or_delta)
            for percent, date_or_delta in zip(
                [1.0, *self.steps.keys()], [*self.steps.values(), self.end]
            )
        }


class ManytaskDeadlinesConfig(DeadlineMode, CustomBaseModel):
    timezone: str

    # Note: use Optional/Union[...] instead of ... | None as pydantic does not support | in older python versions
    max_submissions: Optional[int] = None
    submission_penalty: float = 0

    schedule: list[ManytaskGroupConfig]  # list of groups with tasks

    def get_now_with_timezone(self) -> datetime:
        return datetime.now(tz=ZoneInfo(self.timezone))

    @field_validator("max_submissions")
    @classmethod
    def check_max_submissions(cls, data: int | None) -> int | None:
        if data is not None and data <= 0:
            raise ValueError("max_submissions should be positive")
        return data

    @field_validator("submission_penalty")
    @classmethod
    def check_submission_penalty(cls, data: float) -> float:
        if data < 0:
            raise ValueError("submission_penalty should be non-negative")
        return data

    @field_validator("timezone")
    @classmethod
    def check_valid_timezone(cls, timezone: str) -> str:
        try:
            ZoneInfo(timezone)
        except ZoneInfoNotFoundError as e:
            raise ValueError(str(e))
        except IsADirectoryError as e:
            raise ValueError(str(e))
        return timezone

    @field_validator("schedule")
    @classmethod
    def check_group_task_names_unique(
        cls, data: list[ManytaskGroupConfig]
    ) -> list[ManytaskGroupConfig]:
        group_names = [group.name for group in data]
        tasks_names = [task.name for group in data for task in group.tasks]

        # group names unique
        group_names_duplicates = [
            name for name in group_names if group_names.count(name) > 1
        ]
        if group_names_duplicates:
            raise ValueError(
                f"Group names should be unique, duplicates: {group_names_duplicates}"
            )

        # task names unique
        tasks_names_duplicates = [
            name for name in tasks_names if tasks_names.count(name) > 1
        ]
        if tasks_names_duplicates:
            raise ValueError(
                f"Task names should be unique, duplicates: {tasks_names_duplicates}"
            )

        # # group names and task names not intersect (except single task in a group with the same name)
        # no_single_task_groups = [group for group in data if not (len(group.tasks) == 1
        # and group.name == group.tasks[0].name)]

        return data

    @model_validator(mode="after")
    def set_timezone(self) -> "ManytaskDeadlinesConfig":
        timezone = ZoneInfo(self.timezone)
        for group in self.schedule:
            group.replace_timezone(timezone)
        return self

    def get_groups(
        self,
        enabled: bool | None = None,
        started: bool | None = None,
        *,
        now: datetime | None = None,
    ) -> list[ManytaskGroupConfig]:
        if now is None:
            now = self.get_now_with_timezone()

        groups = [group for group in self.schedule]

        if enabled is not None:
            groups = [group for group in groups if group.enabled == enabled]

        if started is not None:
            if started:
                groups = [group for group in groups if group.start <= now]
            else:
                groups = [group for group in groups if group.start > now]

        return groups

    def get_tasks(
        self,
        enabled: bool | None = None,
        started: bool | None = None,
        is_bonus: bool | None = None,
        *,
        now: datetime | None = None,
    ) -> list[ManytaskTaskConfig]:
        # TODO: refactor
        if now is None:
            now = self.get_now_with_timezone()

        groups = self.get_groups(started=started, now=now)

        if enabled is True:
            groups = [group for group in groups if group.enabled]
            extra_tasks = []
        elif enabled is False:
            groups = groups
            extra_tasks = [
                task for group in groups for task in group.tasks if not group.enabled
            ]
        else:  # None
            groups = groups
            extra_tasks = []

        tasks = [task for group in groups for task in group.tasks]

        if enabled is not None:
            tasks = [task for task in tasks if task.enabled == enabled]

        for extra_task in extra_tasks:
            if extra_task not in tasks:
                tasks.append(extra_task)

        if is_bonus is not None:
            tasks = [task for task in tasks if task.is_bonus == is_bonus]

        return tasks


class ManytaskConfig(CustomBaseModel, YamlLoaderMixin["ManytaskConfig"]):
    """Manytask configuration."""

    version: int  # if config exists, version is always present

    settings: ManytaskSettingsConfig
    ui: ManytaskUiConfig
    deadlines: ManytaskDeadlinesConfig
    grades: Optional[Dict[str, Any]] = Field(default=None, exclude=True)

    def get_groups(
        self,
        enabled: bool | None = None,
        started: bool | None = None,
        *,
        now: datetime | None = None,
    ) -> list[ManytaskGroupConfig]:
        return self.deadlines.get_groups(enabled=enabled, started=started, now=now)

    def get_tasks(
        self,
        enabled: bool | None = None,
        started: bool | None = None,
        *,
        now: datetime | None = None,
    ) -> list[ManytaskTaskConfig]:
        return self.deadlines.get_tasks(enabled=enabled, started=started, now=now)

    @field_validator("version")
    @classmethod
    def check_version(cls, data: int) -> int:
        if data != 1:
            raise ValueError(f"Only version 1 is supported for {cls.__name__}")
        return data
