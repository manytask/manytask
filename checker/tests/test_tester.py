import typing
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pytest_mock import MockerFixture

from checker.configs import ManytaskConfig
from checker.configs.checker import (
    CheckerParametersConfig,
    CheckerSubConfig,
    CheckerTestingConfig,
    PipelineStageConfig,
)
from checker.course import Course, FileSystemGroup, FileSystemTask
from checker.pipeline import ParametersResolver, PipelineRunner
from checker.plugins.scripts import RunScriptPlugin
from checker.tester import Tester

# Test constants
FULL_SCORE_PERCENT = 100
HALF_SCORE_PERCENT = 50
SCORE_075 = 0.75
SCORE_05 = 0.5
SCORE_04 = 0.4
SCORE_03 = 0.3
TASK_STAGE = PipelineStageConfig(name="task", run="run_script")
GROUP_STAGE = PipelineStageConfig(name="group", run="run_script")
COURSE_STAGE = PipelineStageConfig(name="course", run="run_script")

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


def _get_timestamp(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo("Europe/Moscow"))


class TestTester:
    @typing.no_type_check
    def test_task_score_percent(self, mocker):
        mock_load_plugins = mocker.patch("pkgutil.iter_modules")  # disable load_plugins typecheck
        mock_load_plugins.return_value = []
        tester = Tester(CourseMock(), CheckerConfigMock())
        assert 1 == tester._get_task_score_percent("task1_1", _get_timestamp("2025-02-16 00:00:00"))  # start
        assert 1 == tester._get_task_score_percent("task1_1", _get_timestamp("2025-02-20 00:00:00"))  # before 1st step
        assert 1 == tester._get_task_score_percent("task1_1", _get_timestamp("2025-03-01 00:00:00"))  # 1st step
        score_str = tester._get_task_score_percent(
            "task1_1", _get_timestamp("2025-03-01 00:01:00")
        )  # don't count 1 minute
        assert FULL_SCORE_PERCENT == round(float(score_str) * 100)
        assert SCORE_075 == tester._get_task_score_percent("task1_1", _get_timestamp("2025-03-04 12:00:00"))  # linear
        assert SCORE_05 == tester._get_task_score_percent(
            "task1_1", _get_timestamp("2025-03-08 00:00:00")
        )  # before 2nd step
        assert SCORE_05 == tester._get_task_score_percent("task1_1", _get_timestamp("2025-03-16 00:00:00"))  # 2nd step
        score_str = tester._get_task_score_percent(
            "task1_1", _get_timestamp("2025-03-16 00:01:00")
        )  # don't count 1 minute
        assert HALF_SCORE_PERCENT == round(float(score_str) * 100)
        assert SCORE_04 == tester._get_task_score_percent("task1_1", _get_timestamp("2025-03-19 12:00:00"))  # linear
        assert SCORE_03 == tester._get_task_score_percent("task1_1", _get_timestamp("2025-03-24 00:00:00"))
        assert SCORE_03 == tester._get_task_score_percent("task1_1", _get_timestamp("2025-04-01 00:00:00"))
        assert 0 == tester._get_task_score_percent("task1_1", _get_timestamp("2025-04-01 00:01:00"))

    def test_task_override_reaches_pipeline_context(
        self, mocker: MockerFixture, tmp_path: Path
    ) -> None:
        mocker.patch("checker.tester.load_plugins", return_value={})
        tester = Tester(Course(TEST_MANYTASK_CONFIG, tmp_path), CheckerConfigMock())
        tester.default_params = CheckerParametersConfig(root={"timeout": 30})
        task = FileSystemTask(
            name="task1_1",
            relative_path="group1/task1_1",
            config=CheckerSubConfig(
                version=1, parameters=CheckerParametersConfig(root={"timeout": 10})
            ),
        )
        global_variables = tester._get_global_pipeline_parameters(tmp_path, [task])
        task_variables = tester._get_task_pipeline_parameters(task, 1.0)

        context = tester._build_task_context(global_variables, {}, task, task_variables)

        assert context["parameters"] == {"timeout": 10}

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

    @pytest.mark.parametrize(
        "get_runner, config_attr, course_attr",
        [
            pytest.param(
                Tester._get_task_pipeline_runner,
                "task_pipeline",
                "tasks_pipeline",
                id="grading",
            ),
            pytest.param(
                Tester._get_task_report_pipeline_runner,
                "report_pipeline",
                "report_pipeline",
                id="reporting",
            ),
        ],
    )
    @pytest.mark.parametrize(
        "task_pipeline, group_pipeline, expected_stages",
        [
            pytest.param(
                [TASK_STAGE],
                [GROUP_STAGE],
                ["task"],
                id="task-overrides-group-and-course",
            ),
            pytest.param(None, [GROUP_STAGE], ["group"], id="inherits-group"),
            pytest.param(None, None, ["course"], id="inherits-course"),
            pytest.param([], [GROUP_STAGE], [], id="task-disables-inheritance"),
            pytest.param(None, [], [], id="group-disables-inheritance"),
        ],
    )
    def test_pipeline_resolution_hierarchy(
        self,
        mocker: MockerFixture,
        tmp_path: Path,
        get_runner: Callable[[Tester, FileSystemTask], PipelineRunner],
        config_attr: str,
        course_attr: str,
        task_pipeline: list[PipelineStageConfig] | None,
        group_pipeline: list[PipelineStageConfig] | None,
        expected_stages: list[str],
    ) -> None:
        mocker.patch(
            "checker.tester.load_plugins", return_value={"run_script": RunScriptPlugin}
        )
        course = Course(TEST_MANYTASK_CONFIG, tmp_path)
        tester = Tester(course, CheckerConfigMock())
        setattr(tester.testing_config, course_attr, [COURSE_STAGE])
        task_config = CheckerSubConfig(version=1, **{config_attr: task_pipeline})
        task = FileSystemTask(
            name="task1_1", relative_path="group1/task1_1", config=task_config
        )
        group_config = CheckerSubConfig(version=1, **{config_attr: group_pipeline})
        mocker.patch.object(
            course,
            "get_group_for_task",
            return_value=FileSystemGroup("group1", "group1", group_config, [task]),
        )

        runner = get_runner(tester, task)

        assert [stage.name for stage in runner.pipeline] == expected_stages
