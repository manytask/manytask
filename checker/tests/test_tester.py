import typing
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from pytest_mock import MockerFixture

from checker.configs import ManytaskConfig
from checker.configs.checker import (
    CheckerParametersConfig,
    CheckerSubConfig,
    CheckerTestingConfig,
    PipelineStageConfig,
)
from checker.course import Course, FileSystemGroup, FileSystemTask
from checker.pipeline import ParametersResolver
from checker.tester import Tester

TEST_MANYTASK_CONFIG = ManytaskConfig(
    version=1,
    settings={
        "course_name": "test",
        "gitlab_base_url": "https://google.com",
        "public_repo": "public",
        "students_group": "students",
    },
    ui={"task_url_template": "https://example.com/$GROUP_NAME/$TASK_NAME"},
    deadlines={
        "timezone": "Europe/Moscow",
        "deadlines": "interpolate",
        "window": 7,
        "schedule": [
            {
                "group": "group1",
                "start": "2025-02-16 00:00:00",
                "end": "2025-04-01 00:00:00",
                "enabled": True,
                "tasks": [
                    {"task": "task1_1", "score": 100},
                ],
                "steps": {
                    0.5: "2025-03-01 00:00:00",
                    0.3: "2025-03-16 00:00:00",
                },
            },
        ],
    },
)


class PipelineRunnerMock:
    def __init__(self, *args, **kwargs):
        pass


class CourseMock:
    def __init__(self):
        self.repository_root = ""
        self.reference_root = ""
        self.manytask_config = TEST_MANYTASK_CONFIG


class CheckerConfigMock:
    def __init__(self):
        pass

    @property
    def structure(self):
        return {}

    @property
    def default_parameters(self):
        return {}

    @property
    def testing(self):
        return CheckerTestingConfig()


class TestTester:
    @pytest.mark.parametrize(
        ("mode", "window"),
        [("hard", None), ("interpolate", None), ("interpolate", 7)],
    )
    def test_task_score_percent(
        self, mocker: MockerFixture, mode: str, window: int | None
    ) -> None:
        fixture = Path(__file__).parent / "configs" / "deadline_scoring.yml"
        schedule = yaml.safe_load(fixture.read_text())
        examples = schedule.pop("examples")
        course = CourseMock()
        course.manytask_config = ManytaskConfig.model_validate(
            {
                **TEST_MANYTASK_CONFIG.model_dump(),
                "deadlines": {**schedule, "deadlines": mode, "window": window},
            }
        )
        mocker.patch("checker.tester.load_plugins", return_value={})
        tester = Tester(course, CheckerConfigMock())

        for task, cases in examples.items():
            for timestamp, hard, interpolated in cases:
                expected = hard if mode == "hard" else interpolated
                actual = tester._get_task_score_percent(
                    task, datetime.fromisoformat(timestamp)
                )
                assert actual == expected, (task, timestamp)

        # A CLI timestamp without an offset uses the course timezone.
        local_end = datetime(2025, 4, 2, 12)
        assert tester._get_task_score_percent("homework", local_end) == 0.0

    @typing.no_type_check
    @pytest.mark.parametrize(
        "group_params, task_params, expected",
        [
            ({"b": 10, "c": 3}, {"c": 50, "d": 6}, {"a": 1, "b": 10, "c": 50, "d": 6}),
            (None, {"b": 10, "c": 3}, {"a": 1, "b": 10, "c": 3}),
            ({"b": 10, "c": 3}, None, {"a": 1, "b": 10, "c": 3}),
        ],
    )
    def test_task_context_parameters_merge(
        self, mocker, tmp_path, group_params, task_params, expected
    ):
        mocker.patch("pkgutil.iter_modules", return_value=[])
        tester = Tester(Course(TEST_MANYTASK_CONFIG, tmp_path), CheckerConfigMock())
        tester.default_params = CheckerParametersConfig(root={"a": 1, "b": 2})

        group_config = (
            CheckerSubConfig(version=1, parameters=CheckerParametersConfig(root=group_params)) if group_params else None
        )
        mocker.patch.object(
            tester.course,
            "get_group_for_task",
            return_value=FileSystemGroup("group1", "group1", group_config, [])
            if group_config
            else None,
        )

        task_config = (
            CheckerSubConfig(version=1, parameters=CheckerParametersConfig(root=task_params))
            if task_params
            else CheckerSubConfig(version=1)
        )
        task = FileSystemTask(name="task1_1", relative_path="group1/task1_1", config=task_config)

        context = tester._build_task_context(None, {}, task, None)
        assert context["parameters"] == expected

    @typing.no_type_check
    @pytest.mark.parametrize(
        "group_params, task_params, expected",
        [
            ({"b": 10, "c": 3}, {"c": 50, "d": 6}, {"a": 1, "b": 10, "c": 50, "d": 6}),
            (None, {"b": 10, "c": 3}, {"a": 1, "b": 10, "c": 3}),
            ({"b": 10, "c": 3}, None, {"a": 1, "b": 10, "c": 3}),
        ],
    )
    def test_get_task_parameters_merge(
        self, mocker, tmp_path, group_params, task_params, expected
    ):
        mocker.patch("pkgutil.iter_modules", return_value=[])
        tester = Tester(Course(TEST_MANYTASK_CONFIG, tmp_path), CheckerConfigMock())
        tester.default_params = CheckerParametersConfig(root={"a": 1, "b": 2})

        group_config = (
            CheckerSubConfig(version=1, parameters=CheckerParametersConfig(root=group_params)) if group_params else None
        )
        mocker.patch.object(
            tester.course,
            "get_group_for_task",
            return_value=FileSystemGroup("group1", "group1", group_config, [])
            if group_config
            else None,
        )

        task_config = (
            CheckerSubConfig(version=1, parameters=CheckerParametersConfig(root=task_params))
            if task_params
            else CheckerSubConfig(version=1)
        )
        task = FileSystemTask(name="task1_1", relative_path="group1/task1_1", config=task_config)

        assert tester.get_task_parameters(task) == expected

    @typing.no_type_check
    def test_global_context_has_only_default_parameters(self, mocker):
        mocker.patch("pkgutil.iter_modules", return_value=[])
        tester = Tester(CourseMock(), CheckerConfigMock())
        tester.default_params = CheckerParametersConfig(root={"a": 1, "b": 2})

        context = tester._build_global_context(None, {})
        assert context["parameters"] == {"a": 1, "b": 2}

    @typing.no_type_check
    def test_global_context_env_exposes_environment_variables(self, mocker, monkeypatch):
        """`env` in pipeline context must expose real environment variables so that
        `${{ env.FOO }}` in .checker.yml resolves to the variable value.

        Regression test for `os.environ.__dict__` (which returns internal attrs of
        `os._Environ` like `_data`/`encodekey`) being used instead of `dict(os.environ)`.
        """
        mocker.patch("pkgutil.iter_modules", return_value=[])
        monkeypatch.setenv("CHECKER_TEST_ENV_VAR", "hello")

        tester = Tester(CourseMock(), CheckerConfigMock())
        tester.default_params = CheckerParametersConfig(root={})

        context = tester._build_global_context(None, {})

        # direct check: env is the actual environment, not internals of os._Environ
        assert context["env"].get("CHECKER_TEST_ENV_VAR") == "hello"
        assert "_data" not in context["env"]

        # end-to-end: jinja template `${{ env.CHECKER_TEST_ENV_VAR }}` resolves properly
        resolver = ParametersResolver()
        assert resolver.resolve("${{ env.CHECKER_TEST_ENV_VAR }}", context) == "hello"

    @typing.no_type_check
    @pytest.mark.parametrize(
        "method_name, config_attr, global_attr",
        [
            ("_get_task_pipeline_runner", "task_pipeline", "tasks_pipeline"),
            ("_get_task_report_pipeline_runner", "report_pipeline", "report_pipeline"),
        ],
    )
    @pytest.mark.parametrize("level", ["task", "group", "global"])
    def test_pipeline_resolution_hierarchy(self, mocker, method_name, config_attr, global_attr, level):
        mocker.patch("pkgutil.iter_modules", return_value=[])
        mock_runner = mocker.patch("checker.tester.PipelineRunner")
        tester = Tester(CourseMock(), CheckerConfigMock())

        task_pipeline = [PipelineStageConfig(name="task_stage", run="echo task")]
        group_pipeline = [PipelineStageConfig(name="group_stage", run="echo group")]
        global_pipeline = [PipelineStageConfig(name="global_stage", run="echo global")]

        setattr(tester.testing_config, global_attr, global_pipeline)

        task_config = CheckerSubConfig(version=1, **{config_attr: task_pipeline if level == "task" else None})
        group_config = CheckerSubConfig(version=1, **{config_attr: group_pipeline if level == "group" else None})
        mocker.patch.object(
            tester,
            "_get_group_config",
            return_value=group_config if level != "global" else None,
        )

        task = FileSystemTask(name="task1_1", relative_path="group1/task1_1", config=task_config)
        getattr(tester, method_name)(task)

        if level == "task":
            expected = task_pipeline
        elif level == "group":
            expected = group_pipeline
        else:
            expected = global_pipeline

        assert mock_runner.call_args[0][0] == expected
