from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

import pytest
import requests
from pytest_mock import MockerFixture
from requests_mock import Mocker

from checker.configs import CheckerConfig, CheckerSubConfig, PipelineStageConfig
from checker.configs.manytask import ManytaskDeadlinesType
from checker.course import Course, FileSystemTask
from checker.exceptions import TestingError
from checker.plugins.manytask import ManytaskPlugin
from checker.plugins.scripts import RunScriptPlugin
from checker.tester import Tester


REPORT_URL = "https://example.com/report"
TIMESTAMP = datetime(2025, 1, 1, tzinfo=timezone.utc)


def _create_tester(
    tmp_path: Path,
    mocker: MockerFixture,
    failed_tasks: set[str],
    *,
    report_identity: dict[str, str] | None = None,
) -> Tester:
    tasks = [
        FileSystemTask(name, name, CheckerSubConfig.default())
        for name in ("first", "second")
    ]
    for task in tasks:
        (tmp_path / task.relative_path).mkdir()
    course = mocker.Mock(spec=Course)
    course.repository_root = course.reference_root = tmp_path
    course.get_tasks.return_value = tasks
    course.get_group_for_task.return_value = None
    course.get_task_parameters.return_value = {}
    course.manytask_config = mocker.Mock()
    group = mocker.Mock()
    group.tasks = tasks
    group.get_percents_before_deadline.return_value = {
        1.0: TIMESTAMP + timedelta(days=1)
    }
    course.manytask_config.deadlines.get_groups.return_value = [group]
    course.manytask_config.deadlines.deadlines = ManytaskDeadlinesType.HARD
    course.manytask_config.deadlines.window = 0
    config = CheckerConfig.model_validate(
        {
            "version": 1,
            "structure": {},
            "export": {"destination": "https://example.com/public"},
            "testing": {
                "report_after_failure": True,
                "tasks_pipeline": [
                    {
                        "name": "Test task",
                        "run": "run_script",
                        "args": {
                            "origin": "${{ global.temp_dir }}/${{ task.task_sub_path }}",
                            "script": [
                                sys.executable,
                                "-c",
                                "import sys; sys.exit(sys.argv[1] in sys.argv[2:])",
                                "${{ task.task_name }}",
                                *sorted(failed_tasks),
                            ],
                        },
                    }
                ],
                "report_pipeline": [
                    {
                        "name": "Report score",
                        "run": "report_score_manytask",
                        "args": {
                            **(report_identity or {"username": "student"}),
                            "task_name": "${{ task.task_name }}",
                            "verdict": "${{ task.verdict }}",
                            "score": "${{ task.task_score_percent }}",
                            "report_url": REPORT_URL,
                            "report_token": "test-token",
                            "check_deadline": True,
                        },
                    }
                ],
            },
        }
    )
    mocker.patch(
        "checker.tester.load_plugins",
        return_value={
            "run_script": RunScriptPlugin,
            "report_score_manytask": ManytaskPlugin,
        },
    )
    return Tester(course, config)


def test_sourcecraft_report_preserves_caller_id_as_string(
    tmp_path: Path, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOURCECRAFT_CALLER_ID", "000")
    tester = _create_tester(
        tmp_path,
        mocker,
        {"second"},
        report_identity={"user_id": "${{ env.SOURCECRAFT_CALLER_ID | tojson }}"},
    )

    with Mocker() as reports:
        reports.post(REPORT_URL, json={"score": 1.0})
        with pytest.raises(
            TestingError, match=re.escape("Task pipelines failed: ['second']")
        ):
            tester.run(tmp_path, timestamp=TIMESTAMP)

    assert len(reports.request_history) == 2
    for request, expected_verdict in zip(
        reports.request_history, ("OK", "FAIL"), strict=True
    ):
        assert request.text is not None
        fields = parse_qs(request.text, keep_blank_values=True)
        assert fields["user_id"] == ["000"]
        assert "username" not in fields
        assert fields["verdict"] == [expected_verdict]


@pytest.mark.parametrize("failed_tasks", [set(), {"second"}])
def test_report_rejection_names_failed_reports_alongside_task_failures(
    tmp_path: Path,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
    failed_tasks: set[str],
) -> None:
    tester = _create_tester(tmp_path, mocker, failed_tasks)
    expected = "Reporting score failed for: ['first']"
    if failed_tasks:
        expected = "Task pipelines failed: ['second']; " + expected

    with Mocker() as reports:
        reports.post(
            REPORT_URL,
            [
                {"status_code": 403, "text": "Invalid course token"},
                {"json": {"score": 1.0}},
            ],
        )
        with pytest.raises(TestingError, match=f"^{re.escape(expected)}$"):
            tester.run(tmp_path, timestamp=TIMESTAMP)

    output = capsys.readouterr().err
    assert "Manytask returned HTTP 403:\nInvalid course token" in output
    assert len(reports.request_history) == 2
    assert "Report for task 'second'" in output


def test_network_failure_does_not_prevent_later_task_and_report(
    tmp_path: Path, mocker: MockerFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    tester = _create_tester(tmp_path, mocker, set())
    with Mocker() as reports:
        reports.post(
            REPORT_URL,
            [
                {"exc": requests.ConnectionError("connection interrupted")},
                {"json": {"score": 1.0}},
            ],
        )
        with pytest.raises(
            TestingError, match=re.escape("Reporting score failed for: ['first']")
        ):
            tester.run(tmp_path, timestamp=TIMESTAMP)

    assert len(reports.request_history) == 2
    assert reports.request_history[1].text is not None
    assert parse_qs(reports.request_history[1].text)["task"] == ["second"]
    output = capsys.readouterr().err
    assert "Unable to send score to Manytask: connection interrupted" in output
    assert "Run <second> task pipeline:" in output
    assert "Report for task 'second'" in output


@pytest.mark.parametrize("global_failure", [False, True])
@pytest.mark.parametrize("explicit_verdict", [False, True])
def test_failed_submissions_are_reported_without_score_outputs(
    tmp_path: Path, mocker: MockerFixture, global_failure: bool, explicit_verdict: bool
) -> None:
    tester = _create_tester(tmp_path, mocker, {"first", "second"})
    if not explicit_verdict:
        del tester.testing_config.report_pipeline[0].args["verdict"]
    # Simulate compilation failing before the score-producing test stage runs.
    tester.testing_config.report_pipeline[0].args["score"] = (
        '${{ outputs.tests.percentage if task.verdict == "OK" else none }}'
    )
    if global_failure:
        tester.global_pipeline = tester._get_task_pipeline_runner(
            tester.course.get_tasks()[0]
        )
        tester.global_pipeline.pipeline[0].args["origin"] = str(tmp_path)
        tester.global_pipeline.pipeline[0].args["script"] = [
            sys.executable,
            "-c",
            "exit(1)",
        ]
    original_report_args = tester.testing_config.report_pipeline[0].args.copy()

    with Mocker() as reports:
        reports.post(REPORT_URL, json={"score": 80, "verdict": "FAIL"})
        with pytest.raises(
            TestingError,
            match="Global pipeline failed"
            if global_failure
            else "Task pipelines failed",
        ):
            tester.run(tmp_path, timestamp=TIMESTAMP)

    assert len(reports.request_history) == 2
    for request, task_name in zip(reports.request_history, ("first", "second")):
        assert request.text is not None
        data = parse_qs(request.text)
        assert data["task"] == [task_name]
        assert data["verdict"] == ["FAIL"]
        assert data["score"] == ["unavailable"]
    assert tester.testing_config.report_pipeline[0].args == original_report_args


@pytest.mark.parametrize(("stage_verdict", "task_name"), [("OK", "second"), ("FAIL", "first")])
def test_run_if_controls_custom_reporting_stages(
    tmp_path: Path, mocker: MockerFixture, stage_verdict: str, task_name: str
) -> None:
    tester = _create_tester(tmp_path, mocker, {"first"})
    tester.testing_config.report_pipeline.insert(
        0,
        PipelineStageConfig(
            name="Mark reported task",
            run="run_script",
            run_if=f'${{{{ task.verdict == "{stage_verdict}" }}}}',
            args={
                "origin": "${{ global.temp_dir }}/${{ task.task_sub_path }}",
                "script": [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; Path('reported').touch()",
                ],
            },
        ),
    )
    with Mocker() as reports:
        reports.post(REPORT_URL, json={"score": 80})
        with pytest.raises(
            TestingError, match=re.escape("Task pipelines failed: ['first']")
        ):
            tester.run(tmp_path, timestamp=TIMESTAMP)

    assert [path.parent.name for path in tmp_path.glob("*/reported")] == [task_name]
    assert [
        parse_qs(request.text)["verdict"] for request in reports.request_history
    ] == [
        ["FAIL"],
        ["OK"],
    ]


def test_reporting_failure_is_visible_for_a_failed_task(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    tester = _create_tester(tmp_path, mocker, {"first"})
    with Mocker() as reports:
        reports.post(REPORT_URL, [{"status_code": 403}, {"json": {"score": 1.0}}])
        with pytest.raises(
            TestingError,
            match=re.escape(
                "Task pipelines failed: ['first']; Reporting score failed for: ['first']"
            ),
        ):
            tester.run(tmp_path, timestamp=TIMESTAMP)
    assert len(reports.request_history) == 2


@pytest.mark.parametrize("report,dry_run", [(False, False), (True, True)])
def test_failed_submissions_respect_disabled_reporting_and_dry_runs(
    tmp_path: Path, mocker: MockerFixture, report: bool, dry_run: bool
) -> None:
    tester = _create_tester(tmp_path, mocker, {"first"})
    tester.dry_run = dry_run
    with Mocker() as reports:
        if dry_run:
            tester.run(tmp_path, report=report, timestamp=TIMESTAMP)
        else:
            with pytest.raises(TestingError, match="Task pipelines failed"):
                tester.run(tmp_path, report=report, timestamp=TIMESTAMP)
    assert reports.request_history == []
