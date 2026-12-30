"""Private calibration of the course's C++ benchmark stages."""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path

from .course import FileSystemTask
from .exceptions import BadConfig, CheckerException, PluginExecutionFailed, TestingError
from .pipeline import GlobalPipelineVariables
from .plugins.cpp_build import CppBuildPlugin
from .plugins.cpp_run_benchmarks import CppRunBenchmarksPlugin
from .tester import Tester
from .utils import print_info


class BenchmarkRunner(Tester):
    """Use grading's task configuration without running any scoring stages."""

    def _benchmarks(
        self, task: FileSystemTask, variables: GlobalPipelineVariables
    ) -> list[CppRunBenchmarksPlugin.Args]:
        runner = self._get_task_pipeline_runner(task)
        context = self._build_task_context(
            variables,
            {},
            task,
            self._get_task_pipeline_parameters(
                task, self._get_task_score_percent(task.name)
            ),
        )
        resolve = runner.parameters_resolver.resolve
        targets = []
        for stage in runner.pipeline:
            if stage.run != CppRunBenchmarksPlugin.name:
                continue
            if stage.run_if is not None:
                enabled = resolve(stage.run_if, context)
                if not isinstance(enabled, bool):
                    raise BadConfig(f"Invalid run_if for {stage.name}")
                if not enabled:
                    continue
            args = CppRunBenchmarksPlugin.Args.model_validate(
                resolve(stage.args, context)
            )
            if not args.benchmark or args.root.resolve() != Path(variables.ref_dir):
                raise BadConfig(
                    f"{stage.name} needs a benchmark target in REFERENCE_ROOT"
                )
            targets.append(args)
        return targets

    def _copy_golden(self, task: FileSystemTask, reference: Path) -> None:
        params = self.get_task_parameters(task)
        patterns = task.config.get_editable_patterns(params)
        if patterns is None:
            patterns = params.get("allow_change", [])
        if not isinstance(patterns, list) or not all(
            isinstance(p, str) and p for p in patterns
        ):
            raise BadConfig("Expected a list of file patterns in allow_change")
        source = self.repository_dir / task.relative_path
        # A manual calibration may change assertions in the Catch2 driver.
        if (source / "run.cpp").is_file():
            patterns = [*patterns, "run.cpp"]
        if not patterns:
            raise BadConfig("Specify golden source files in allow_change")
        for pattern in dict.fromkeys(patterns):
            if Path(pattern).is_absolute():
                raise BadConfig("Expected relative golden source patterns")
            files = [path for path in source.glob(pattern) if path.is_file()]
            if not files:
                raise BadConfig(f"No golden files match {task.relative_path}/{pattern}")
            for path in files:
                # Single-task folders can legitimately refer to sibling sources.
                relative = path.relative_to(self.repository_dir)
                dest = reference / relative
                if not path.resolve().is_relative_to(
                    self.repository_dir
                ) or not dest.resolve().is_relative_to(reference):
                    raise BadConfig(f"File outside course tree: {relative}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)

    @staticmethod
    def _run_targets(
        targets: list[CppRunBenchmarksPlugin.Args], margin: Decimal
    ) -> None:
        failures = []
        plugin = CppRunBenchmarksPlugin(margin=margin)
        for target in targets:
            try:
                CppBuildPlugin().run(
                    {"root": target.root, "benchmark": target.benchmark, "tests": []}
                )
                plugin.run(target.model_dump())
            except (
                CheckerException,
                OSError,
                ValueError,
                RuntimeError,
                ET.ParseError,
            ) as exc:
                if isinstance(exc, PluginExecutionFailed) and exc.output:
                    print_info(exc.output)
                if str(exc):
                    print_info(str(exc), color="red")
                failures.append(str(target.benchmark))
        if failures:
            raise TestingError(f"Failed targets {', '.join(failures)}")

    def calibrate(
        self, reference: Path, names: tuple[str, ...], margin: Decimal
    ) -> None:
        tasks = self.course.get_tasks(enabled=True, started=True)
        if names:
            tasks = [task for task in tasks if task.name in names]
            missing = set(names) - {task.name for task in tasks}
            if missing:
                raise BadConfig(f"Unknown or unopened tasks: {sorted(missing)}")

        # Read configs from the private checkout even when the image is older.
        variables = self._get_global_pipeline_parameters(reference, tasks)
        variables.ref_dir = str(reference)
        failed = []
        passed = 0
        for task in tasks:
            try:
                targets = self._benchmarks(task, variables)
                if not targets:
                    if names:
                        raise BadConfig("No active cpp_run_benchmarks stage")
                    continue
                print_info(f"Golden benchmark {task.name} ({task.relative_path})")
                self._copy_golden(task, reference)
                self._run_targets(targets, margin)
            except (CheckerException, OSError, ValueError, RuntimeError) as exc:
                failed.append(task.name)
                print_info(f"FAIL {task.name} {exc}", color="red")
            else:
                passed += 1
                print_info(f"PASS {task.name}", color="green")

        if not passed and not failed:
            raise TestingError("No active C++ benchmarks in enabled, started tasks")
        print_info(f"{passed}/{passed + len(failed)} benchmark tasks passed")
        if failed:
            raise TestingError(f"Failed benchmark tasks: {', '.join(failed)}")
