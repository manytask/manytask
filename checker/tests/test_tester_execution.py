from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from checker.configs import CheckerConfig, CheckerSubConfig
from checker.configs.manytask import ManytaskDeadlinesType
from checker.course import Course, FileSystemTask
from checker.exceptions import TestingError
from checker.pipeline import (
    PipelineContext,
    PipelineResult,
    PipelineRunner,
    PipelineStageResult,
)
from checker.tester import Tester


TIMESTAMP = datetime(2025, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "failures, report_after_failure, report, dry_run, expected_error, expected_events",
    [
        (
            set(),
            True,
            True,
            False,
            None,
            ["global", "task:first", "report:first", "task:second", "report:second"],
        ),
        (
            {"task:first"},
            True,
            True,
            False,
            "Task pipelines failed",
            ["global", "task:first", "report:first", "task:second", "report:second"],
        ),
        (
            {"report:first"},
            True,
            True,
            False,
            "Reporting score failed",
            ["global", "task:first", "report:first", "task:second", "report:second"],
        ),
        (
            {"report:first"},
            True,
            False,
            False,
            None,
            ["global", "task:first", "report:first", "task:second", "report:second"],
        ),
        (
            set(),
            True,
            True,
            True,
            None,
            ["global", "task:first", "report:first", "task:second", "report:second"],
        ),
        (
            {"global"},
            True,
            True,
            False,
            "Global pipeline failed",
            ["global", "report:first", "report:second"],
        ),
        (
            {"task:first"},
            False,
            True,
            False,
            "Task pipelines failed",
            ["global", "task:first", "task:second", "report:second"],
        ),
        ({"global"}, False, True, False, "Global pipeline failed", ["global"]),
    ],
)
def test_pipeline_execution_order_and_reporting(
    mocker: MockerFixture,
    tmp_path: Path,
    failures: set[str],
    report_after_failure: bool,
    report: bool,
    dry_run: bool,
    expected_error: str | None,
    expected_events: list[str],
) -> None:
    tasks = [
        FileSystemTask(name, name, CheckerSubConfig.default())
        for name in ("first", "second")
    ]
    course = mocker.Mock(spec=Course)
    course.repository_root = course.reference_root = tmp_path
    course.manytask_config = mocker.Mock()
    course.get_tasks.return_value = tasks
    course.get_task_parameters.return_value = {}
    course.get_group_for_task.return_value = None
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
            "testing": {"report_after_failure": True} if report_after_failure else {},
        }
    )
    mocker.patch("checker.tester.load_plugins", return_value={})
    tester = Tester(course, config, dry_run=dry_run)
    events: list[str] = []

    def runner(stage: str, task_name: str = "") -> MagicMock:
        label = f"{stage}:{task_name}" if task_name else stage

        def run(context: PipelineContext, *, dry_run: bool) -> PipelineResult:
            events.append(label)
            assert dry_run == (tester.dry_run or (stage == "report" and not report))
            if stage != "global":
                assert "global" in context["outputs"]
                assert context["task"].task_name == task_name
                assert context["task"].task_score_percent == 1.0
            if stage == "report":
                if "global" not in failures:
                    assert context["outputs"]["task"].name == task_name
                expected_verdict = (
                    "FAIL"
                    if "global" in failures or f"task:{task_name}" in failures
                    else "OK"
                )
                assert context["task"].verdict == expected_verdict
            context["outputs"][stage] = PipelineStageResult(task_name, False, False)
            return PipelineResult(label in failures, [])

        pipeline = mocker.MagicMock(spec=PipelineRunner)
        pipeline.__len__.return_value = 1
        pipeline.run.side_effect = run
        return pipeline

    tester.global_pipeline = runner("global")
    mocker.patch.object(
        tester,
        "_get_task_pipeline_runner",
        side_effect=lambda task: runner("task", task.name),
    )
    mocker.patch.object(
        tester,
        "_get_task_report_pipeline_runner",
        side_effect=lambda task: runner("report", task.name),
    )
    if expected_error:
        with pytest.raises(TestingError, match=expected_error):
            tester.run(tmp_path, report=report, timestamp=TIMESTAMP)
    else:
        tester.run(tmp_path, report=report, timestamp=TIMESTAMP)
    assert events == expected_events


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    "allowed_patterns, prepared",
    [({"a": None, "b": None}, False), ({"a": None, "b": ["x"]}, True)],
)
def test_task_workspaces_are_prepared_only_for_restricted_tasks(
    mocker: MockerFixture,
    tmp_path: Path,
    dry_run: bool,
    allowed_patterns: dict[str, list[str] | None],
    prepared: bool,
) -> None:
    exporter_class = mocker.patch("checker.tester.Exporter")
    tester = Tester.__new__(Tester)
    tester.course = mocker.Mock(spec=Course)
    tester.checker_config = mocker.Mock()
    tester.structure_config = mocker.Mock()
    tester.verbose = True
    tester.dry_run = dry_run
    tasks = [FileSystemTask(name, name, CheckerSubConfig.default()) for name in allowed_patterns]

    tester._prepare_task_workspaces(tmp_path, tasks, allowed_patterns)

    if not prepared:
        exporter_class.assert_not_called()
        return
    exporter_class.assert_called_once_with(
        tester.course,
        tester.structure_config,
        tester.checker_config.export,
        verbose=True,
        dry_run=dry_run,
    )
    exporter_class.return_value.prepare_tasks_for_testing.assert_called_once_with(
        tmp_path, tasks, allowed_patterns
    )
