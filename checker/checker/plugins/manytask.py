from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import IO, Any, Optional, Self

import requests
import requests.adapters
import urllib3
from pydantic import AnyUrl, ConfigDict, field_validator, model_validator

from checker.exceptions import PluginExecutionFailed
from checker.verdict import SubmissionVerdict

from .base import PluginABC, PluginOutput

HTTP_ERROR_STATUS_CODE = 400


class ManytaskPlugin(PluginABC):
    """Given score report it to the manytask.
    Datetime format in args should be: '%Y-%m-%dT%H:%M:%S.%f%z'"""

    DEFAULT_TIME_FORMAT = "%Y-%m-%d %H:%M:%S%z"

    name = "report_score_manytask"

    class Args(PluginABC.Args):
        model_config = ConfigDict(hide_input_in_errors=True)

        origin: Optional[str] = (
            None  # as pydantic does not support | in older python versions
        )
        patterns: list[str] = ["*"]
        username: str | None = None
        user_id: str | None = None
        task_name: str
        verdict: SubmissionVerdict = SubmissionVerdict.OK
        score: (
            int | float | None
        )  # TODO: validate score is in [0, 1] (bonus score is higher than 1)
        report_url: AnyUrl
        report_token: str
        check_deadline: bool
        allow_reduction: bool = False
        send_time: datetime = datetime.now().astimezone()

        @field_validator("username", "user_id")
        @classmethod
        def empty_identifier_as_none(cls, value: str | None) -> str | None:
            return value if value and value.strip() else None

        @model_validator(mode="after")
        def validate_identifier(self) -> Self:
            if (self.username is None) == (self.user_id is None):
                raise ValueError(
                    "Provide exactly one non-empty identifier (username or user_id)"
                )
            return self

    def _run(self, args: Args, *, verbose: bool = False) -> PluginOutput:  # type: ignore[override]
        output: list[str] = []

        if not args.send_time.tzinfo:
            output.append(
                "Warning: No timezone provided for send_time, possible time miscalculations"
            )
        try:
            send_time_formatted = args.send_time.strftime(self.DEFAULT_TIME_FORMAT)
        except ValueError as e:
            raise PluginExecutionFailed(f"Failed to format send_time: {e}")

        identifier_field, identifier = (
            ("username", args.username)
            if args.username is not None
            else ("user_id", args.user_id)
        )

        # Older servers ignore verdict: a missing score awards full points and a
        # numeric score updates the grade. They reject this marker before writing.
        score = args.score if args.verdict is SubmissionVerdict.OK else "unavailable"
        data = {
            "token": args.report_token,
            "task": args.task_name,
            "verdict": args.verdict.value,
            identifier_field: identifier,
            "score": score,
            "check_deadline": args.check_deadline,
            "allow_reduction": args.allow_reduction,
            "submit_time": send_time_formatted,
        }

        files = None
        if args.origin is not None:
            files = self._collect_files_to_send(args.origin, args.patterns)

        if verbose:
            output.append(str(files))

        response = self._post_with_retries(args.report_url, data, files)

        try:
            result = response.json()
            output.append(
                f"Report for task '{args.task_name}' for user '{identifier}', "
                f"verdict: {args.verdict}, requested score: {score}, result score: {result['score']}"
            )
            return PluginOutput(output="\n".join(output))
        except (json.JSONDecodeError, KeyError):
            raise PluginExecutionFailed("Unable to decode response")

    @staticmethod
    def _post_with_retries(
        report_url: AnyUrl,
        data: dict[str, Any],
        files: dict[str, tuple[str, IO[bytes]]] | None,
    ) -> requests.Response:
        retry_strategy = urllib3.Retry(
            total=3, backoff_factor=1, status_forcelist=[408, 500, 502, 503, 504]
        )
        adapter = requests.adapters.HTTPAdapter(max_retries=retry_strategy)
        session = requests.Session()
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        try:
            response = session.post(url=f"{report_url}", data=data, files=files)
        except requests.RequestException as e:
            raise PluginExecutionFailed(
                "Unable to send score to Manytask",
                output=f"Unable to send score to Manytask: {e}",
            ) from e

        if response.status_code >= HTTP_ERROR_STATUS_CODE:
            # Put the full response body into `output` so the pipeline prints it
            # unconditionally (pipeline.py prints `error.output` always, but `message`
            # only in verbose mode).
            raise PluginExecutionFailed(
                f"{response.status_code}: {response.text}",
                output=f"Manytask returned HTTP {response.status_code}:\n{response.text}",
            )

        return response

    @staticmethod
    def _collect_files_to_send(
        origin: str, patterns: list[str]
    ) -> dict[str, tuple[str, IO[bytes]]]:
        source_dir = Path(origin)
        return {
            path.name: (str(path.relative_to(source_dir)), open(path, "rb"))
            for pattern in patterns
            for path in source_dir.glob(pattern)
            if path.is_file()
        }
