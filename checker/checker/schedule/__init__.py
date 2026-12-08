"""Course schedule rules used by the checker and the gradebook."""

from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Self
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator


class ManytaskDeadlinesType(Enum):
    HARD = "hard"
    INTERPOLATE = "interpolate"


class DeadlineSchedule(BaseModel):
    start: datetime
    steps: dict[float, datetime | timedelta] = Field(default_factory=dict)
    end: datetime | timedelta

    def get_deadline(self, value: datetime | timedelta) -> datetime:
        return self.start + value if isinstance(value, timedelta) else value

    def get_current_percent_multiplier(
        self, now: datetime, deadlines_type: ManytaskDeadlinesType
    ) -> float:
        if now.tzinfo is None:
            now = now.replace(tzinfo=self.start.tzinfo)
        if now.tzinfo is not None:
            now = now.astimezone(UTC)
        if now < self.start or now >= self.get_deadline(self.end):
            return 0.0

        previous_date, previous_percent = self.start, 1.0
        for percent, value in self.steps.items():
            date = self.get_deadline(value)
            if now < date:
                if deadlines_type == ManytaskDeadlinesType.HARD:
                    return previous_percent
                # Measure elapsed time across changes in the course's UTC offset.
                if previous_date.tzinfo is not None:
                    previous_date = previous_date.astimezone(UTC)
                elapsed = (now - previous_date).total_seconds()
                fraction = elapsed / (date - previous_date).total_seconds()
                return previous_percent * (1 - fraction) + percent * fraction
            previous_date, previous_percent = date, percent
        return previous_percent

    def replace_timezone(self, timezone: ZoneInfo) -> None:
        self.start = self.start.replace(tzinfo=timezone)
        self.end = (
            self.end.replace(tzinfo=timezone)
            if isinstance(self.end, datetime)
            else self.end
        )
        self.steps = {
            percent: value.replace(tzinfo=timezone)
            if isinstance(value, datetime)
            else value
            for percent, value in self.steps.items()
        }

    @model_validator(mode="after")
    def check_dates(self) -> Self:
        # check end
        if isinstance(self.end, timedelta) and self.end < timedelta():
            raise ValueError(f"end timedelta <{self.end}> should be positive")
        if isinstance(self.end, datetime) and self.end < self.start:
            raise ValueError(
                f"end datetime <{self.end}> should be after the start <{self.start}>"
            )

        # check steps
        last_step_date_or_delta: datetime | timedelta = self.start
        for _, date_or_delta in self.steps.items():
            step_date = (
                self.start + date_or_delta
                if isinstance(date_or_delta, timedelta)
                else date_or_delta
            )
            last_step_date = (
                self.start + last_step_date_or_delta
                if isinstance(last_step_date_or_delta, timedelta)
                else last_step_date_or_delta
            )

            if isinstance(date_or_delta, timedelta) and date_or_delta < timedelta():
                raise ValueError(f"step timedelta <{date_or_delta}> should be positive")
            if isinstance(date_or_delta, datetime) and date_or_delta <= self.start:
                raise ValueError(
                    f"step datetime <{date_or_delta}> should be after the start {self.start}"
                )

            if step_date <= last_step_date:
                raise ValueError(
                    f"step datetime/timedelta <{date_or_delta}> "
                    f"should be after the last step <{last_step_date_or_delta}>"
                )
            last_step_date_or_delta = date_or_delta

        return self


class DeadlineMode(BaseModel):
    deadlines: ManytaskDeadlinesType = ManytaskDeadlinesType.HARD
    window: int | None = (
        None  # Accepted for compatibility with older interpolated schedules.
    )

    @field_validator("window")
    @classmethod
    def check_valid_window(cls, window: int | None) -> int | None:
        if window is not None and window <= 0:
            raise ValueError("window should be positive")
        return window

    @model_validator(mode="after")
    def check_valid_deadline(self) -> Self:
        if (
            self.window is not None
            and self.deadlines != ManytaskDeadlinesType.INTERPOLATE
        ):
            raise ValueError(
                "window can be applied only with interpolate deadline type"
            )
        return self
