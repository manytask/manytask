"""Private CLI tests with only the sandbox boundary replaced."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner, Result

from checker.__main__ import cli
from checker.exceptions import PluginExecutionFailed
from checker.pipeline import PipelineRunner
from checker.plugins.base import PluginOutput
from checker.plugins.cpp_run_benchmarks import CppRunBenchmarksPlugin
from checker.plugins.firejail import SafeRunScriptPlugin


@pytest.fixture
def course(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    source = tmp_path / "course"
    build = tmp_path / "ref/build-relwithdebinfo"
    build.mkdir(parents=True)
    (build / "build.ninja").touch()
    source.mkdir()
    (source / ".manytask.yml").write_text("""
version: 1
settings:
  course_name: benchmarks
  gitlab_base_url: https://example.com
  public_repo: public
  students_group: students
ui:
  task_url_template: https://example.com/$GROUP_NAME/$TASK_NAME
deadlines:
  timezone: UTC
  schedule:
    - group: basics
      start: 2020-01-01 00:00:00
      end: 10000d
      tasks:
        - {task: first, score: 1}
        - {task: second, score: 1}
        - {task: plain, score: 1}
        - {task: disabled, score: 1, enabled: false}
    - group: later
      start: 2090-01-01 00:00:00
      end: 30d
      tasks:
        - {task: future, score: 1}
""")
    (source / ".checker.yml").write_text("""
version: 1
structure: {}
export:
  destination: https://example.com/public
default_parameters:
  benchmark: null
  benchmark_values: ["case", "1"]
  allow_change: ["answer.cpp"]
  args: ["--benchmark-samples", "5"]
testing:
  global_pipeline: [{name: Setup, run: run_script}]
  report_pipeline: [{name: Report, run: report_score_manytask}]
  tasks_pipeline:
    - {name: Tests, run: cpp_run_tests}
    - name: Bench
      run: cpp_run_benchmarks
      run_if: ${{ parameters.benchmark is not none }}
      args:
        root: ${{ global.ref_dir }}
        benchmark: ${{ parameters.benchmark }}
        timeout: ${{ parameters.timeout }}
        benchmark_values: ${{ parameters.benchmark_values }}
        args: ${{ parameters.args }}
        env_whitelist: ["DEVICE"]
""")
    group = source / "basics"
    group.mkdir()
    (group / ".group.yml").write_text("version: 1\nparameters: {timeout: 42}\n")
    for name in ("first", "second", "plain", "disabled", "future"):
        folder = group / name
        folder.mkdir()
        (folder / ".task.yml").write_text(
            "version: 1\n"
            + (f"parameters: {{benchmark: bench_{name}}}\n" if name != "plain" else "")
        )
        (folder / "answer.cpp").write_text(f"golden {name}")
        (folder / "run.cpp").write_text("benchmark driver")
    # Running a global, test, or reporting pipeline would violate the CLI contract.
    monkeypatch.setattr(PipelineRunner, "run", Mock(side_effect=AssertionError))
    return source


def invoke(course: Path, *options: str) -> Result:
    return CliRunner().invoke(
        cli, ["benchmark", str(course), str(course.parent / "ref"), *options]
    )


def report(ns: str) -> str:
    return f'<Catch2TestRun><BenchmarkResults name="case"><mean value="{ns}"/></BenchmarkResults></Catch2TestRun>'


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def run(
        self: SafeRunScriptPlugin, args: SafeRunScriptPlugin.Args, *, verbose: bool
    ) -> PluginOutput:
        assert isinstance(args.script, list)
        if args.script[0] == "ninja":
            calls.append(args.script[-1])
        else:
            assert Path(args.script[0]).name == calls[-1]
            assert args.timeout == 42
            assert args.env_whitelist == ["DEVICE"]
            assert args.script[-2:] == ["--benchmark-samples", "5"]
            xml = Path(args.script[2].removeprefix("xml::out="))
            xml.write_text(
                report("1000100000" if calls[-1] == "bench_first" else "800000000")
            )
        return PluginOutput(output="")

    monkeypatch.setattr(SafeRunScriptPlugin, "_run", run)
    return calls


def test_collect_failures_and_suggest_limits(course: Path, sandbox: list[str]) -> None:
    config = course / "basics/first/.task.yml"
    before = config.read_bytes()
    result = invoke(course)
    assert result.exit_code == 1, result.output
    assert sandbox == ["bench_first", "bench_second"], result.output
    assert "mean 1.0001s, limit 1s" in result.output
    assert '"case", "1.31"' in result.output
    assert '"case", "1.04"' in result.output
    assert "1/2 benchmark tasks passed" in result.output
    assert "Failed benchmark tasks: first" in result.output
    assert config.read_bytes() == before
    ref = course.parent / "ref/basics/first"
    assert (ref / "answer.cpp").read_text() == "golden first"
    assert (ref / "run.cpp").read_text() == "benchmark driver"
    assert not (ref / ".task.yml").exists()


@pytest.mark.parametrize(
    ("margin", "suggest"), [("0.3", True), ("0.25", False), ("0", False)]
)
def test_margin_only_changes_advice(
    course: Path, sandbox: list[str], margin: str, suggest: bool
) -> None:
    result = invoke(course, "-t", "second", "--task", "second", "--margin", margin)
    assert result.exit_code == 0, result.output
    assert sandbox == ["bench_second"]
    assert ("suggested" in result.output) is suggest


@pytest.mark.parametrize("name", ["missing", "disabled", "future", "plain"])
def test_invalid_selection_fails_closed(
    course: Path, sandbox: list[str], name: str
) -> None:
    result = invoke(course, "-t", name)
    assert result.exit_code == 1, result.output
    assert name in result.output
    assert not sandbox


@pytest.mark.parametrize("margin", ["-0.1", "nan", "inf"])
def test_invalid_margin(course: Path, sandbox: list[str], margin: str) -> None:
    assert invoke(course, "--margin", margin).exit_code == 2
    assert not sandbox


def test_require_disposable_build_tree(course: Path, sandbox: list[str]) -> None:
    result = CliRunner().invoke(cli, ["benchmark", str(course), str(course)])
    assert result.exit_code == 2
    (course.parent / "ref/build-relwithdebinfo/build.ninja").unlink()
    assert invoke(course).exit_code == 2
    assert not sandbox


def test_no_active_stages_cannot_pass(course: Path, sandbox: list[str]) -> None:
    (course / "basics/.group.yml").write_text("version: 1\ntask_pipeline: []\n")
    result = invoke(course)
    assert result.exit_code == 1
    assert "No active C++ benchmarks" in result.output
    assert not sandbox


def test_missing_source_does_not_grade_a_stale_solution(
    course: Path, sandbox: list[str]
) -> None:
    (course / "basics/first/answer.cpp").unlink()
    result = invoke(course)
    assert result.exit_code == 1
    assert "No golden files match" in result.output
    assert sandbox == ["bench_second"]


def test_timeout_continues(course: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(
        self: SafeRunScriptPlugin, args: SafeRunScriptPlugin.Args, *, verbose: bool
    ) -> PluginOutput:
        if args.script[0] == "ninja":
            return PluginOutput(output="")
        raise PluginExecutionFailed("timed out") from subprocess.TimeoutExpired(
            "bench", 42
        )

    monkeypatch.setattr(SafeRunScriptPlugin, "_run", timeout)
    result = invoke(course)
    assert result.exit_code == 1
    assert "timeout and sample count" in result.output
    assert "Failed benchmark tasks: first, second" in result.output


def test_normal_grading_does_not_print_suggestions(
    sandbox: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sandbox.append("bench_second")
    args = {
        "root": tmp_path,
        "benchmark": "bench_second",
        "timeout": 42,
        "env_whitelist": ["DEVICE"],
        "args": ["--benchmark-samples", "5"],
        "benchmark_values": ["case", "1"],
    }
    assert CppRunBenchmarksPlugin().run(args).output == "Benchmark is passed"
    args["benchmark_values"] = ["case", "0.5"]
    with pytest.raises(PluginExecutionFailed):
        CppRunBenchmarksPlugin().run(args)
    output = capsys.readouterr().err
    assert "case: 0.8 > 0.5" in output
    assert "suggested" not in output


def test_named_task_and_lower_bound(course: Path, sandbox: list[str]) -> None:
    folder = course / "basics/second"
    (folder / ".task.yml").unlink()
    (folder / ".tasks.yml").write_text("""
version: 1
tasks:
  second:
    parameters:
      benchmark: bench_second
      benchmark_values: ["case", "-1"]
""")
    result = invoke(course, "-t", "second")
    assert result.exit_code == 1, result.output
    assert sandbox == ["bench_second"]
    assert "minimum 1s" in result.output
    assert "suggested" not in result.output


def test_continue_other_stages_in_task(course: Path, sandbox: list[str]) -> None:
    path = course / ".checker.yml"
    text = path.read_text()
    second = text[text.index("    - name: Bench") :].replace(
        "${{ parameters.benchmark }}", "bench_second"
    )
    path.write_text(text + second)
    result = invoke(course, "-t", "first")
    assert result.exit_code == 1
    assert sandbox == ["bench_first", "bench_second"]
    assert "Failed targets bench_first" in result.output


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        (report("nan"), "Invalid mean"),
        (report("0"), "Invalid mean"),
        (report("1").replace("case", "renamed"), "missing measurements"),
        (
            report("1").replace(
                "</Catch2TestRun>",
                '<BenchmarkResults name="case"><mean value="2"/></BenchmarkResults></Catch2TestRun>',
            ),
            "unique Catch2",
        ),
        ("<bad", "unclosed token"),
    ],
)
def test_bad_reports_fail(
    course: Path, monkeypatch: pytest.MonkeyPatch, xml: str, message: str
) -> None:
    def run(
        self: SafeRunScriptPlugin, args: SafeRunScriptPlugin.Args, *, verbose: bool
    ) -> PluginOutput:
        assert isinstance(args.script, list)
        if args.script[0] != "ninja":
            Path(args.script[2].removeprefix("xml::out=")).write_text(xml)
        return PluginOutput(output="")

    monkeypatch.setattr(SafeRunScriptPlugin, "_run", run)
    result = invoke(course, "-t", "first")
    assert result.exit_code == 1
    assert message in result.output


def test_failed_assertions_keep_the_failure(
    course: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(
        self: SafeRunScriptPlugin, args: SafeRunScriptPlugin.Args, *, verbose: bool
    ) -> PluginOutput:
        assert isinstance(args.script, list)
        if args.script[0] == "ninja":
            return PluginOutput(output="")
        Path(args.script[2].removeprefix("xml::out=")).write_text("""
<Catch2TestRun>
  <Failure>hardware_concurrency &lt; 4</Failure>
  <Expression filename="run.cpp" line="12" success="false">
    <Expanded>20 ns &lt; 10 ns</Expanded>
  </Expression>
  <Expression filename="run.cpp" line="12" success="false">
    <Expanded>15 ns &lt; 10 ns</Expanded>
  </Expression>
  <Expression filename="run.cpp" line="13" success="false">
    <Original>num_reads &gt; 200</Original><Expanded>130 &gt; 200</Expanded>
  </Expression>
  <Expression filename="run.cpp" line="14" success="false">
    <Original>result == 2</Original><Expanded>5 == 2</Expanded>
  </Expression>
</Catch2TestRun>""")
        raise PluginExecutionFailed("assertion failed")

    monkeypatch.setattr(SafeRunScriptPlugin, "_run", run)
    result = invoke(course, "-t", "second")
    assert result.exit_code == 1
    assert "assertion failed" in result.output
    assert "at least 4 logical CPUs" in result.output
    assert "run.cpp:12" in result.output and "< 27ns" in result.output
    assert "run.cpp:13" in result.output and "> 99 operations" in result.output
    assert result.output.count("try ") == 2


def test_sibling_patterns_stay_inside_course(course: Path, sandbox: list[str]) -> None:
    config = course / "basics/second/.task.yml"
    config.write_text(
        "version: 1\nparameters: {benchmark: bench_second, allow_change: ['../first/*.cpp']}\n"
    )
    result = invoke(course, "-t", "second")
    assert result.exit_code == 0, result.output
    assert (course.parent / "ref/basics/first/answer.cpp").read_text() == "golden first"

    outside = course.parent / "outside.cpp"
    outside.write_text("outside")
    (course / "basics/first/link.cpp").symlink_to(outside)
    result = invoke(course, "-t", "second")
    assert result.exit_code == 1
    assert "outside course tree" in result.output
    assert not (course.parent / "ref/basics/first/link.cpp").exists()
    assert sandbox == ["bench_second"]


@pytest.mark.parametrize(
    ("cases", "exit_code"), [('<TestCase name="inline"/>', 0), ("", 1)]
)
def test_assertion_only_target_requires_cases(
    course: Path, monkeypatch: pytest.MonkeyPatch, cases: str, exit_code: int
) -> None:
    config = course / "basics/second/.task.yml"
    config.write_text(
        "version: 1\nparameters: {benchmark: bench_second, benchmark_values: []}\n"
    )

    def run(
        self: SafeRunScriptPlugin, args: SafeRunScriptPlugin.Args, *, verbose: bool
    ) -> PluginOutput:
        assert isinstance(args.script, list)
        if args.script[0] != "ninja":
            Path(args.script[2].removeprefix("xml::out=")).write_text(
                f"<Catch2TestRun>{cases}</Catch2TestRun>"
            )
        return PluginOutput(output="")

    monkeypatch.setattr(SafeRunScriptPlugin, "_run", run)
    result = invoke(course, "-t", "second")
    assert result.exit_code == exit_code, result.output
    if exit_code:
        assert "No Catch2 cases ran" in result.output
