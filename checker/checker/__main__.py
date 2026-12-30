from __future__ import annotations

import json
import math
import os
import shutil
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import click

from .configs import (
    CheckerConfig,
    CheckerTaskFileConfig,
    CheckerTasksFileConfig,
    ManytaskConfig,
)
from .course import Course, FileSystemTask
from .exceptions import CheckerException, CheckerValidationError, TestingError
from .exporter import Exporter
from .tester import Tester
from .utils import print_ascii_tag, print_info

ClickReadableFile = click.Path(
    exists=True, file_okay=True, readable=True, path_type=Path
)
ClickReadableDirectory = click.Path(
    exists=True, file_okay=False, readable=True, path_type=Path
)
ClickWritableDirectory = click.Path(file_okay=False, writable=True, path_type=Path)

CHECKER_CONFIG = ".checker.yml"
MANYTASK_CONFIG = ".manytask.yml"


@click.group(context_settings={"show_default": True})
@click.version_option(package_name="manytask-checker")
@click.pass_context
def cli(
    ctx: click.Context,
) -> None:
    """Manytask checker - automated tests for students' assignments."""
    print_ascii_tag()  # TODO: print version

    ctx.ensure_object(dict)


@cli.command()
@click.argument("root", type=ClickReadableDirectory, default=".")
@click.option(
    "-v/-s", "--verbose/--silent", is_flag=True, default=True, help="Verbose output"
)
@click.pass_context
def validate(
    ctx: click.Context,
    root: Path,
    verbose: bool,
) -> None:
    """Validate the configuration files, plugins and tasks.

    1. Validate the configuration files content.
    2. Validate mentioned plugins.
    3. Check all tasks are valid and consistent with the manytask.
    """
    # get configs paths
    course_config_path = root / CHECKER_CONFIG
    manytask_config_path = root / MANYTASK_CONFIG

    print_info("Validating configuration files...")
    try:
        checker_config = CheckerConfig.from_yaml(course_config_path)
        manytask_config = ManytaskConfig.from_yaml(manytask_config_path)
    except CheckerValidationError as e:
        print_info("Configuration Failed", color="red")
        print_info(e)
        sys.exit(1)
    print_info("Ok", color="green")

    print_info("Validating Course Structure (and tasks configs)...")
    try:
        course = Course(manytask_config, root)
        course.validate()
    except CheckerValidationError as e:
        print_info("Course Validation Failed", color="red")
        print_info(e)
        sys.exit(1)
    print_info("Ok", color="green")

    print_info("Validating Exporter...")
    try:
        exporter = Exporter(
            course,
            checker_config.structure,
            checker_config.export,
            verbose=True,
            dry_run=True,
        )
        exporter.validate()
    except CheckerValidationError as e:
        print_info("Exporter Validation Failed", color="red")
        print_info(e)
        sys.exit(1)
    print_info("Ok", color="green")

    print_info("Validating tester...")
    try:
        tester = Tester(course, checker_config, verbose=verbose)
        tester.validate()
    except CheckerValidationError as e:
        print_info("Tester Validation Failed", color="red")
        print_info(e)
        sys.exit(1)
    print_info("Ok", color="green")


def _select_tasks(
    course: Course,
    tasks: list[str] | tuple[str, ...] | None,
    groups: list[str] | tuple[str, ...] | None,
) -> dict[str, FileSystemTask]:
    """Resolve task and group names to filesystem tasks.

    Only enabled tasks (present both in the filesystem and in the manytask config) are
    considered. Exits with code 1 if any of the requested names can not be resolved.

    :param course: course to look the names up in
    :param tasks: task names to select
    :param groups: group names to select, all their tasks are selected
    :return: mapping of task name to task, empty if no names were requested
    """
    selected: dict[str, FileSystemTask] = dict()

    if not tasks and not groups:
        return selected

    # tasks enabled in the manytask config and present in the filesystem;
    # groups on the filesystem also contain disabled tasks, so they must be filtered
    enabled_tasks = {
        filesystem_task.name: filesystem_task
        for filesystem_task in course.get_tasks(enabled=True)
    }

    if tasks:
        task_dict = dict.fromkeys(tasks)
        for task_name in list(task_dict.keys()):
            if task_name in enabled_tasks:
                selected[task_name] = enabled_tasks[task_name]
                del task_dict[task_name]
        if task_dict:
            print_info(f"Can't find the tasks: {list(task_dict.keys())}", color="red")
            sys.exit(1)

    if groups:
        group_dict = dict.fromkeys(groups)
        for filesystem_group in course.get_groups(enabled=True):
            if filesystem_group.name in group_dict:
                for filesystem_task in filesystem_group.tasks:
                    if filesystem_task.name in enabled_tasks:
                        selected[filesystem_task.name] = enabled_tasks[
                            filesystem_task.name
                        ]
                del group_dict[filesystem_group.name]
        if group_dict:
            print_info(f"Can't find the groups: {list(group_dict.keys())}", color="red")
            sys.exit(1)

    return selected


@cli.command()
@click.argument("root", type=ClickReadableDirectory, default=".")
@click.argument("reference_root", type=ClickReadableDirectory, default=".")
@click.option(
    "-t",
    "--task",
    type=str,
    multiple=True,
    default=None,
    help="Task name to check (multiple possible)",
)
@click.option(
    "-g",
    "--group",
    type=str,
    multiple=True,
    default=None,
    help="Group name to check (multiple possible)",
)
@click.option(
    "-p",
    "--parallelize",
    is_flag=True,
    default=True,
    help="Execute parallel checking of tasks",
)
@click.option(
    "-n",
    "--num-processes",
    type=int,
    default=os.cpu_count(),
    help="Num of processes parallel checking",
)
@click.option("--no-clean", is_flag=True, help="Clean or not check tmp folders")
@click.option("--verbose-copy", is_flag=True, help="Show each file copied or skipped")
@click.option(
    "-v/-s",
    "--verbose/--silent",
    is_flag=True,
    default=True,
    help="Verbose tests output",
)
@click.option(
    "--dry-run", is_flag=True, help="Do not execute anything, only log actions"
)
@click.pass_context
def check(  # noqa: PLR0913
    ctx: click.Context,
    root: Path,
    reference_root: Path,
    task: list[str] | None,
    group: list[str] | None,
    parallelize: bool,
    num_processes: int,
    no_clean: bool,
    verbose_copy: bool,
    verbose: bool,
    dry_run: bool,
) -> None:
    """Check private repository: run tests, lint etc. First forces validation.

    1. Run `validate` command.
    2. Export tasks to temporary directory for testing.
    3. Run pipelines: global, tasks and (dry-run) report.
    4. Cleanup temporary directory.
    """
    # validate first
    ctx.invoke(validate, root=root, verbose=verbose)  # TODO: check verbose level

    # get configs paths
    course_config_path = root / CHECKER_CONFIG
    manytask_config_path = root / MANYTASK_CONFIG

    # load configs
    checker_config = CheckerConfig.from_yaml(course_config_path)
    manytask_config = ManytaskConfig.from_yaml(manytask_config_path)

    # read filesystem, check existing tasks
    course = Course(manytask_config, root, reference_root)

    # create exporter and export files for testing
    exporter = Exporter(
        course,
        checker_config.structure,
        checker_config.export,
        verbose=verbose_copy,
        cleanup=not no_clean,
        dry_run=dry_run,
    )
    exporter.export_for_testing(exporter.temporary_dir)

    # validate tasks and groups if passed
    filesystem_tasks = _select_tasks(course, task, group)
    if filesystem_tasks:
        print_info(f"Checking tasks: {', '.join(filesystem_tasks.keys())}")

    # create tester to... to test =)
    tester = Tester(course, checker_config, verbose=verbose, dry_run=dry_run)

    # run tests
    # TODO: progressbar on parallelize
    try:
        tester.run(
            exporter.temporary_dir,
            tasks=list(filesystem_tasks.values()) if filesystem_tasks else None,
            report=False,
        )
    except TestingError as e:
        print_info("TESTING FAILED", color="red")
        print_info(e)
        sys.exit(1)
    except Exception as e:
        print_info("UNEXPECTED ERROR", color="red")
        print_info(e)
        raise e
        sys.exit(1)
    print_info("TESTING PASSED", color="green")


@cli.command()
@click.argument("root", type=ClickReadableDirectory)
@click.argument("reference_root", type=ClickReadableDirectory)
@click.option("-t", "--task", multiple=True, help="Limit to a task name. Repeatable.")
@click.option(
    "--margin",
    type=float,
    default=0.30,
    help="Extra runtime fraction for suggested upper limits. Does not affect grading.",
)
def benchmark(
    root: Path, reference_root: Path, task: tuple[str, ...], margin: float
) -> None:
    """Run golden C++ benchmarks from ROOT in a disposable REFERENCE_ROOT.

    Requires a configured build-relwithdebinfo Ninja tree. Copies golden
    sources into it, skips tests and reporting, and leaves ROOT unchanged.
    """
    from .benchmark import BenchmarkRunner

    if not math.isfinite(margin) or margin < 0:
        raise click.BadParameter(
            "must be finite and nonnegative", param_hint="--margin"
        )
    root, reference_root = root.resolve(), reference_root.resolve()
    if root.is_relative_to(reference_root) or reference_root.is_relative_to(root):
        raise click.UsageError("Use separate, non-overlapping source and build trees.")
    if not (reference_root / "build-relwithdebinfo/build.ninja").is_file():
        raise click.UsageError(
            "Configure REFERENCE_ROOT/build-relwithdebinfo with Ninja first."
        )

    try:
        course = Course(ManytaskConfig.from_yaml(root / MANYTASK_CONFIG), root)
        config = CheckerConfig.from_yaml(root / CHECKER_CONFIG)
        BenchmarkRunner(course, config).calibrate(
            reference_root, task, Decimal(str(margin))
        )
    except CheckerException as exc:
        raise click.ClickException(str(exc)) from exc


def _parse_timestamp(
    ctx: click.Context,
    param: click.Parameter,
    value: Optional[str],
) -> datetime:
    if value is None:
        # runtime default
        return datetime.now(tz=ZoneInfo("Europe/Moscow"))
    try:
        return datetime.fromisoformat(value)
    except ValueError as e:
        raise click.BadParameter(
            "Use ISO 8601, e.g. 2025-09-08T13:39:13 or 2025-09-08T13:39:13Z"
        ) from e


@cli.command()
@click.argument("root", type=ClickReadableDirectory, default=".")
@click.argument("reference_root", type=ClickReadableDirectory, default=".")
@click.option(
    "--submit-score", is_flag=True, help="Submit score to the Manytask server"
)
@click.option(
    "--all-tasks",
    is_flag=True,
    help="Grade all enabled tasks, ignoring changes detection (local grading)",
)
@click.option(
    "-t",
    "--task",
    type=str,
    multiple=True,
    default=None,
    help="Task name to grade, ignoring changes detection (multiple possible)",
)
@click.option(
    "-g",
    "--group",
    type=str,
    multiple=True,
    default=None,
    help="Group name to grade, ignoring changes detection (multiple possible)",
)
@click.option(
    "--timestamp",
    type=str,
    callback=_parse_timestamp,
    default=None,
    show_default="current time in Europe/Moscow",
    help="Timestamp to use for the submission",
)
@click.option(
    "--username", type=str, default=None, help="Username to use for the submission"
)
@click.option(
    "--branch", type=str, default=None, help="Rewrite branch name for the submission"
)
@click.option(
    "--base-ref",
    type=str,
    default=None,
    envvar=["CI_MERGE_REQUEST_DIFF_BASE_SHA", "CI_COMMIT_BEFORE_SHA"],
    show_envvar=True,
    help="Commit to detect file changes and task names in commit messages from, "
    "e.g. branch state before the push; defaults to HEAD~1",
)
@click.option("--no-clean", is_flag=True, help="Clean or not check tmp folders")
@click.option(
    "-v/-s",
    "--verbose/--silent",
    is_flag=True,
    default=False,
    help="Verbose tests output",
)
@click.option(
    "--dry-run", is_flag=True, help="Do not execute anything, only log actions"
)
@click.pass_context
def grade(  # noqa: PLR0913
    ctx: click.Context,
    root: Path,
    reference_root: Path,
    submit_score: bool,
    all_tasks: bool,
    task: list[str] | None,
    group: list[str] | None,
    timestamp: datetime | None,
    username: str | None,
    branch: str | None,
    base_ref: str | None,
    no_clean: bool,
    verbose: bool,
    dry_run: bool,
) -> None:
    """Process the configuration file and grade the tasks.

    1. Detect changes to test (unless the selection is overridden).
    2. Export tasks to temporary directory for testing.
    3. Run pipelines: global, tasks and report.
    4. Cleanup temporary directory.

    By default the tasks to grade are detected from git (see `changes_detection` in
    .checker.yml). Pass --all-tasks to grade every enabled task, or -t/-g to grade
    specific tasks/groups; both skip changes detection, so no git repository is needed.
    Overridden runs do not report scores unless --submit-score is passed.
    """
    if all_tasks and (task or group):
        raise click.UsageError("--all-tasks can not be combined with --task/--group")
    # get configs paths
    course_config_path = reference_root / CHECKER_CONFIG
    manytask_config_path = reference_root / MANYTASK_CONFIG

    # load configs
    checker_config = CheckerConfig.from_yaml(course_config_path)
    manytask_config = ManytaskConfig.from_yaml(manytask_config_path)

    # read filesystem, check existing tasks
    course = Course(
        manytask_config, root, reference_root, branch_name=branch, base_ref=base_ref
    )

    # create exporter and export files for testing
    exporter = Exporter(
        course,
        checker_config.structure,
        checker_config.export,
        verbose=False,
        cleanup=not no_clean,
        dry_run=dry_run,
    )
    exporter.export_for_testing(exporter.temporary_dir)

    # select tasks to test: explicit override or changes detection
    override = all_tasks or bool(task) or bool(group)
    if all_tasks:
        tasks_to_grade = course.get_tasks(enabled=True)
        print_info(
            f"Grading all {len(tasks_to_grade)} enabled tasks "
            f"(changes detection skipped; disabled tasks and tasks missing "
            f"from {MANYTASK_CONFIG} are not graded)",
        )
    elif task or group:
        tasks_to_grade = list(_select_tasks(course, task, group).values())
        print_info(
            f"Grading tasks: {', '.join(t.name for t in tasks_to_grade)} (changes detection skipped)"
        )
    else:
        try:
            tasks_to_grade = course.detect_changes(
                checker_config.testing.changes_detection,
                default_parameters=checker_config.default_parameters.root,
            )
        except Exception as e:
            print_info("DETECT CHANGES FAILED", color="red")
            print_info(e)
            sys.exit(1)

    # create tester to... to test =)
    tester = Tester(course, checker_config, verbose=verbose, dry_run=dry_run)

    # skip tasks whose student-editable files are unchanged since the published version
    # (e.g. a newly pulled task the student has not started yet); only applies to the
    # changes-detection path - an explicit -t/-g/--all-tasks override always grades
    if not override:
        skip_unchanged_param = checker_config.testing.skip_unchanged_tasks
        if skip_unchanged_param:
            remaining_tasks = []
            for changed_task in tasks_to_grade:
                raw_patterns = tester.get_task_parameters(changed_task).get(skip_unchanged_param, [])
                patterns = raw_patterns if isinstance(raw_patterns, list) else []
                patterns = [pattern for pattern in patterns if isinstance(pattern, str)]
                if exporter.is_task_unchanged(changed_task.relative_path, patterns):
                    print_info(
                        f"Skipping <{changed_task.name}>: files matching `{skip_unchanged_param}` "
                        f"are unchanged since the published version",
                        color="grey",
                    )
                    continue
                remaining_tasks.append(changed_task)
            tasks_to_grade = remaining_tasks

    if not tasks_to_grade:
        print_info("No tasks to test", color="orange")
        return

    # never report from an overridden (local) run unless explicitly asked to
    report = submit_score or not override
    print_info(
        "Reporting scores to Manytask"
        if report
        else "Reporting scores disabled (pass --submit-score to enable)",
        color="grey",
    )

    # run tests
    # TODO: progressbar on parallelize
    try:
        tester.run(
            exporter.temporary_dir,
            tasks_to_grade,
            report=report,
            timestamp=timestamp,
        )
    except TestingError as e:
        print_info("TESTING FAILED", color="red")
        print_info(e)
        sys.exit(1)
    except Exception as e:
        print_info("UNEXPECTED ERROR", color="red")
        print_info(e)
        sys.exit(1)
    print_info("TESTING PASSED", color="green")


@cli.command()
@click.argument("reference_root", type=ClickReadableDirectory, default=".")
@click.argument("export_root", type=ClickWritableDirectory, default="./export")
@click.option(
    "--commit", is_flag=True, help="Commit and push changes to the repository"
)
@click.option(
    "--dry-run", is_flag=True, help="Do not execute anything, only log actions"
)
@click.option("--verbose-copy", is_flag=True, help="Show each file copied or skipped")
@click.pass_context
def export(
    ctx: click.Context,
    reference_root: Path,
    export_root: Path,
    commit: bool,
    dry_run: bool,
    verbose_copy: bool,
) -> None:
    """Export tasks from reference to public repository."""
    source = reference_root.resolve()
    target = export_root.resolve()
    # Directory identity also catches aliases on case-insensitive filesystems.
    if target.exists() and any(
        target.samefile(directory) for directory in (source, *source.parents)
    ):
        raise click.BadParameter(
            "must not be the source directory or one of its parents",
            param_hint="EXPORT_ROOT",
        )

    # get configs paths
    course_config_path = reference_root / CHECKER_CONFIG
    manytask_config_path = reference_root / MANYTASK_CONFIG

    # load configs
    checker_config = CheckerConfig.from_yaml(course_config_path)
    manytask_config = ManytaskConfig.from_yaml(manytask_config_path)

    # read filesystem, check existing tasks
    course = Course(manytask_config, reference_root, excluded_paths=[export_root])

    # if export_root not empty - delete all except git folder
    if export_root.exists() and not dry_run:
        for path in export_root.iterdir():
            if path.name == ".git":
                continue
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()

    # create exporter and export files for public
    exporter = Exporter(
        course,
        checker_config.structure,
        checker_config.export,
        verbose=verbose_copy,
        dry_run=dry_run,
    )
    if not dry_run:
        export_root.mkdir(exist_ok=True, parents=True)
    exporter.export_public(
        export_root, commit=commit, commit_message=checker_config.export.commit_message
    )


@cli.command()
@click.argument("reference_root", type=ClickReadableDirectory, default=".")
@click.argument("export_root", type=ClickWritableDirectory, default="./export")
@click.option(
    "--dry-run", is_flag=True, help="Do not execute anything, only log actions"
)
@click.option("--verbose-copy", is_flag=True, help="Show each file copied or skipped")
@click.pass_context
def export_private(
    ctx: click.Context,
    reference_root: Path,
    export_root: Path,
    dry_run: bool,
    verbose_copy: bool,
) -> None:
    """Export files to testing directory."""
    # get configs paths
    course_config_path = reference_root / CHECKER_CONFIG
    manytask_config_path = reference_root / MANYTASK_CONFIG

    # load configs
    checker_config = CheckerConfig.from_yaml(course_config_path)
    manytask_config = ManytaskConfig.from_yaml(manytask_config_path)

    # read filesystem, check existing tasks
    course = Course(manytask_config, reference_root, excluded_paths=[export_root])

    # create exporter and export files for public
    exporter = Exporter(
        course,
        checker_config.structure,
        checker_config.export,
        verbose=verbose_copy,
        dry_run=dry_run,
    )
    if not dry_run:
        export_root.mkdir(exist_ok=True, parents=True)
    exporter.export_private(export_root)


@cli.command(hidden=True)
@click.argument("output_folder", type=ClickReadableDirectory, default=".")
@click.pass_context
def schema(
    ctx: click.Context,
    output_folder: Path,
) -> None:
    """Generate json schema for the checker configs."""
    checker_schema = CheckerConfig.get_json_schema()
    manytask_schema = ManytaskConfig.get_json_schema()
    task_schema = CheckerTaskFileConfig.get_json_schema()
    tasks_schema = CheckerTasksFileConfig.get_json_schema()

    with open(output_folder / "schema-checker.json", "w") as f:
        json.dump(checker_schema, f, indent=2)
    with open(output_folder / "schema-manytask.json", "w") as f:
        json.dump(manytask_schema, f, indent=2)
    with open(output_folder / "schema-task.json", "w") as f:
        json.dump(task_schema, f, indent=2)
    with open(output_folder / "schema-tasks.json", "w") as f:
        json.dump(tasks_schema, f, indent=2)


if __name__ == "__main__":
    cli()
