# `.checker.yml` Reference Guide

This document is a complete reference for the `.checker.yml` configuration file used by the [checker](https://github.com/manytask/checker) tool.

The `.checker.yml` file lives at the root of your **private** (reference) course repository and controls:
- How the repository structure is validated and exported to the public student repo
- Default parameters shared across all tasks
- How the testing pipelines are assembled and executed

For sub-folder overrides see [task and group sub-configs](#taskymltaskgroupyml-sub-configs) at the bottom of this page.

---

## Top-level structure

```yaml
version: 1                  # required

default_parameters: ...     # optional

structure: ...              # required
export: ...                 # required
testing: ...                # required
```

| Field | Type | Required | Description |
|---|---|---|---|
| [`version`](#version) | `int` | yes | Config schema version. Must be `1`. |
| [`default_parameters`](#default_parameters) | object | no | Key/value pairs available as `${{ parameters.<key> }}` in all pipeline templates. |
| [`structure`](#structure) | object | yes | Glob patterns describing which files are public, private, or ignored. |
| [`export`](#export) | object | yes | Settings for the `checker export` command. |
| [`testing`](#testing) | object | yes | Settings for the `checker grade` command — pipelines, plugins, change detection. |


## `version`

```yaml
version: 1
```

The only currently supported value is `1`. The checker will raise a validation error for any other value.


## `default_parameters`

A flat key/value map of parameters available in all pipeline stage templates as `${{ parameters.<key> }}`.
Values can be `bool`, `int`, `float`, `str`, a list of scalars, or `null`. Example:

```yaml
default_parameters:
  run_testing: true
  timeout: 10
  run_linting: false
  allowed_imports: ["os", "sys"]
```

These defaults can be overridden per-task or per-group in task config / `.group.yml` files, more parameters can be added for task groups or individual tasks (see [sub-configs](#taskymltaskgroupyml-sub-configs)).

Parameters are substituted into stage `args` and `run_if`; `testing.skip_unchanged_tasks` can
also name a parameter to read. See [`parameters.allow_change`](#allow_change) for the optional
file-pattern list available in either task format.



## `structure`

This section controls which files are copied, hidden, or ignored when exporting to the public student repository and when preparing the testing workspace.

```yaml
structure:
  ignore_patterns: [".git", ".idea", "__pycache__", "*.pyc"]
  # List only the specific dotfiles students need — do NOT use a bare "*".
  public_patterns: [".gitignore", ".gitlab-ci-students.yml", ".task.yml", ".tasks.yml", ".group.yml"]
  private_patterns: [".*", "*private*", "data_private"]
```

| Field | Type | Required | Description |
|---|---|---|---|
| `ignore_patterns` | `list[str]` | no | Glob patterns for files/dirs to **exclude entirely** — not exported, not copied during testing. |
| `public_patterns` | `list[str]` | no | Glob patterns for files/dirs to **include in the public export** and overwrite during testing. |
| `private_patterns` | `list[str]` | no | Glob patterns for files/dirs to **keep private** (excluded from export, overwritten from reference during testing). |

### The fourth, implicit class: student-editable files

A file that matches **none** of the three lists belongs to an unnamed fourth class — "other" —
and is taken from the student during the default structure-based merge. Solution files should
belong to this class. Shared-folder tasks can additionally use
[automatic workspace preparation](../03_teachers/05_checker_configuration.md#shared-folder-preparation).

| Class | Exported to public repo? | At grading time taken from |
|---|---|---|
| ignored | no | nowhere |
| public | yes | the **reference** (private) repo |
| private | no | the **reference** (private) repo |
| **other** | yes | the **student's** repo |

`checker check` / `checker grade` never test the student checkout in place. They build a merged
tree in two passes ([`Exporter.export_for_testing`](../../checker/checker/exporter.py)):

```text
pass 1 — student repo:    other files only        → the solution
pass 2 — reference repo:  public + private files  → overwrite pass 1
```

For this structure-based merge:

- Marking a file public or private is what makes it **tamper-proof** — pass 2 overwrites the
  student's copy. A visible test that is *not* listed in `public_patterns` is an "other" file, so
  the student's edited version is what runs. Export and tamper-protection are separate concerns:
  ordinary files are exported without being listed, but only listed files are restored.
- Listing a solution file in `public_patterns` means every student is graded against **your**
  reference solution.
- Reference solutions do not leak into the merged tree: on export they are replaced via
  [`templates`](#templates-strategies), and during grading the solution path is an "other" file
  taken from the student.

### Directories match as a whole

When a **directory** matches `public_patterns` or `private_patterns`, it is copied entirely and the
pattern lists are not re-applied to its contents. `public_patterns: ["tools"]` therefore publishes
`tools/test_private.py` as well. Match individual files when a folder holds a mix.

> **Warning:** `**` (double-star recursive glob) is **not supported in `structure` patterns**.
> These patterns are applied at each directory level individually. Editable-file patterns have
> [separate matching rules](../03_teachers/05_checker_configuration.md#explicit-editable-files).

> **Warning — never put a bare `"*"` in `public_patterns`.** The exporter
> classifies a file as *public* before it considers `private_patterns`, and a
> public match permanently disables private classification for that file
> (`is_private = not is_public and ...` in
> [`exporter.py`](../../checker/checker/exporter.py) `_should_skip_path`). Python's
> `Path.match("*")` matches **every** file — including `test_private.py` and even
> dotfiles — so `public_patterns: ["*"]` marks your private tests as public and
> **leaks them into the student repository**.
>
> You don't need `"*"` to publish ordinary files: during a public export the
> checker runs with `copy_other=True`, which already copies any file that isn't
> matched by `public_patterns` or `private_patterns`. So `public_patterns` only
> needs to list the specific **dotfiles** students require (dotfiles are private
> by default via the `".*"` rule), and `private_patterns` can safely use
> `"*private*"` to hide every language's hidden tests. See
> [`course-template/.checker.yml`](https://github.com/manytask/manytask/blob/main/course-template/.checker.yml) for a
> worked example.

Pattern precedence: `ignore_patterns` > `public_patterns` > `private_patterns`


## Export {#export}

Settings used by the `checker export` command to publish tasks to the public student repository. Example%

```yaml
export:
  destination: https://git.example.com/course/public-repo
  default_branch: main
  commit_message: "chore(auto): export new tasks"
  templates: search
  push_options: ["ci.skip"]
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `destination` | `AnyUrl` | yes | — | URL of the public (student) Git repository to push exported tasks to. |
| `default_branch` | `str` | no  | `"main"` | Branch name to push to in the destination repository. |
| `commit_message` | `str` | no  | `"chore(auto): export new tasks"` | Commit message used when pushing exported tasks. |
| `templates` | `str` | no  | `"search"` | Template strategy for generating student-facing task files. One of `search`, `create`, `search_or_create`. |
| `push_options` | `list[str]` | no | `["ci.skip"]` | Push options passed to `git push` as `-o <option>` flags on export. The default `"ci.skip"` tells GitLab to skip pipelines for the auto-export commit. Set to `[]` for git servers that do not support push options (e.g. SourceCraft), or override with any other list of options understood by the destination server. |

A folder shared by several tasks is exported once any task in it is enabled and has started
(and its group is released). Normal public/private/ignore patterns apply to the whole folder.
A later sibling's start date does not hide that sibling's files within an already published folder.

### Template strategies {#templates-strategies}

| Value | Description |
|---|---|
| `search` | Look for files named `some_file.template` and replace `some_file` with their content. An empty `.template` file deletes the original. Every task **must** have at least one `.template` file. |
| `create` | Scan all files for `# SOLUTION BEGIN` / `# SOLUTION END` comment pairs and strip the code between them, replacing it with `# TODO: Your solution`. Files that become empty are deleted. Every task **must** have at least one such pair. |
| `search_or_create` | Try `search` first; fall back to `create` if no `.template` files are found. |

`create` template example:

```python
# private repo (reference solution)
def add(a, b):
    # SOLUTION BEGIN
    return a + b
    # SOLUTION END
```

becomes in the public repo:

```python
def add(a, b):
    # TODO: Your solution
```


## Testing {#testing}

This section controlls how the checker runs tests, the general structure is:

```yaml
testing:
  changes_detection: last_commit_changes
  search_plugins: ["tools/plugins"]
  skip_unchanged_tasks: allow_change

  global_pipeline:
    - ...

  tasks_pipeline:
    - ...

  report_pipeline:
    - ...
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `changes_detection` | `str` | ➖ | `last_commit_changes` | Strategy for detecting which tasks changed. The full list of options are `branch_name`, `branch_name_or_commit_message`, `commit_message`, `last_commit_changes`, `files_changed`. See details [below](#changes_detection). |
| `search_plugins` | `list[str]` | ➖ | `[]` | Paths (relative to repo root) to search for custom plugin Python files. |
| `skip_unchanged_tasks` | `str` | ➖ | `null` | Name of the task parameter holding globs for the published-version comparison, such as `allow_change` or `check_on_change`. If set, `checker grade` skips any detected task whose matching files are byte-identical to the published version. `null` disables the check. See details [below](#skip_unchanged_tasks). |
| `global_pipeline` | `list[stage]` | ➖ | `[]` | Pipeline executed **once** per checker run, before any task pipeline. |
| `tasks_pipeline` | `list[stage]` | ➖ | `[]` | Pipeline executed **once per task**. Can be overridden in `.task.yml` or `.tasks.yml`. |
| `report_pipeline` | `list[stage]` | ➖ | `[]` | Reporting stages for each selected task. See [reporting stages](#reporting-stages) for overrides and behavior on failure. |
| `report_after_failure` | `bool` | ➖ | `false` | Also evaluate the reporting pipeline after a task pipeline failure or for each selected task after a global pipeline failure. |

### Reporting stages

When score reporting is enabled, the checker uses the first defined `report_pipeline` in this order.

1. The task config in `.task.yml` or a named entry in `.tasks.yml`.
2. The group config in `.group.yml`.
3. The course config in `.checker.yml`.

An explicit empty list overrides inherited stages. The checker sets `task.verdict` before it
evaluates reporting stages.

| Grading outcome | `task.verdict` |
| --- | --- |
| The task pipeline succeeds. | `OK` |
| The task pipeline fails. | `FAIL` |
| The global pipeline fails, so the selected task is skipped. | `FAIL` |

The [`fail` policy](#pipeline-stages) controls whether a stage error fails its pipeline. A task can
have an `OK` verdict even if a test stage encountered an error that the checker ignores because
of `fail: never` or partial scoring.

By default, the checker evaluates the reporting pipeline for `OK` verdicts. With
`testing.report_after_failure: true`, it also evaluates it for `FAIL` verdicts. All configured
stages follow the usual [stage rules](#pipeline-stages). Use `run_if` to choose which verdicts
a stage handles. For example, `run_if: ${{ task.verdict == "OK" }}` limits a stage to successful tasks.
The runner checks the condition before resolving the stage's arguments.

Before enabling `report_after_failure` on an existing course, review the conditions on its reporting
stages, including group and task overrides. To report failed submissions to Manytask, pass
`verdict: ${{ task.verdict }}` to the reporting plugin and guard any score expression that reads
test outputs. See [the reporting plugin example](03_checker_plugins.md#report_score_manytask).

A reporting pipeline can fail after the grading verdict has already been computed. For example,
the checker can compute `OK` and then report an HTTP error when sending it.

### `changes_detection`

Determines which tasks are selected for grading when running `checker grade`.

| Value | Description |
|---|---|
| `branch_name` | Selects the single task/group whose name matches the current Git branch name. |
| `branch_name_or_commit_message` | On a branch other than `main` or `master`, selects the task/group matching its name. If none is selected, or the branch is `main`, `master`, or detached, selects tasks/groups named in commit messages since the base commit. If both sources select different nonempty sets of tasks, grading fails with an ambiguity error. |
| `commit_message` | Selects tasks/groups named in any commit message since the base commit (`--base-ref`, see below). Within each message, matching groups take precedence over individual tasks. |
| `last_commit_changes` | Selects all tasks that have files changed since the base commit (`--base-ref`, see below), or in the last commit if there is no base. *(default)* |
| `files_changed` | *(Not yet implemented)* Compares current state against the previous commit. |

For `last_commit_changes`, `commit_message`, and the message part of `branch_name_or_commit_message`,
the base commit is taken from `checker grade --base-ref <sha>`, or from the
`CI_MERGE_REQUEST_DIFF_BASE_SHA` / `CI_COMMIT_BEFORE_SHA` GitLab CI variables. So when several commits
are pushed at once, the tasks from all of them are graded, not only from the last one. If the base is a
null sha, unknown or equal to `HEAD`, `HEAD~1` is used; after a force-push the merge-base is used; in a
shallow clone the history is deepened once to find the base.

Message detection excludes the base commit itself and combines selections from all later commits.
Each selected task is graded once using the final checkout, not each intermediate revision.
Without a base, the range defaults to `HEAD~1..HEAD` (just `HEAD` for a root commit).
New-branch pushes with a null base also use this fallback; the checker cannot infer their push range.
The course CI template uses `GIT_DEPTH: "0"` so long pushes do not lose earlier messages to a shallow clone.
Branch-only detection always uses the current branch name, regardless of the number of pushed commits.

When tasks defined in `.tasks.yml` share a folder, `last_commit_changes` uses
[`parameters.check_on_change`](#check_on_change) to match changed files. If the effective
value is omitted or `null`, it uses `parameters.allow_change`. A changed file that matches
patterns for several tasks selects all of them.

When selection falls back to `allow_change` and that list is empty or absent, any change beneath
the folder selects the task. Single-task folders also use folder-based detection.
Branch-name and commit-message selection use logical task names from the `tasks` mapping in
`.tasks.yml`. The `--task <name>` option also selects by that logical name.

### `skip_unchanged_tasks`

When a student pulls newly published tasks from the public repo, all of them show up as "changed" to
`changes_detection`: the untouched task is graded and reported as a failed submission, charging a penalty
for a task the student hasn't even started.

Set `skip_unchanged_tasks` to the name of the task parameter whose patterns should be compared against
the published files, typically `allow_change`. For each task `changes_detection` picks up,
`checker grade` then compares every file matching those patterns against the file the export would publish at
that path (its `.template` counterpart, or the reference file with `SOLUTION BEGIN`/`SOLUTION END` blocks
replaced, depending on `export.templates`; see [`templates` strategies](#templates-strategies)) - a task where every such file is
byte-identical to the published version is skipped entirely without a test run, grade report, or penalty.
A task with no patterns in the configured parameter, or with no matching files, is graded normally.

This check happens after commit selection and compares against the published version, not the
commit's base. It can skip newly pulled templates; it does not select tasks or rerun older solutions.

Set `testing.skip_unchanged_tasks: allow_change` to read the optional file list from either
task format:

```yaml
# .checker.yml
testing:
  changes_detection: last_commit_changes
  skip_unchanged_tasks: allow_change
```

```yaml
# .task.yml
version: 1
parameters:
  allow_change: ["solution.c"]
```

This is what makes `git pull`-ing newly published tasks safe: the student's `solution.c` is still byte-identical
to the `solution.c.template` that was exported, so `checker grade` skips the task instead of grading the
untouched template and reporting a failed (penalized) submission for it.

### `search_plugins`

List of directory paths (relative to the repository root) where the checker will look for custom plugin Python files.

```yaml
testing:
  search_plugins:
    - "tools/plugins"
    - "scripts/checker_plugins"
```

Each `.py` file in those directories is imported and any class inheriting from `PluginABC` with a `name` attribute is registered automatically.

### Pipeline stages

Each entry in `global_pipeline`, `tasks_pipeline`, or `report_pipeline` is a **pipeline stage** — a single plugin invocation.

```yaml
- name: "Run pytest"
  run: "run_pytest"
  fail: fast
  run_if: ${{ parameters.run_testing }}
  register_output: test_result
  args:
    origin: "${{ global.temp_dir }}/${{ task.task_sub_path }}"
    target: "${{ task.task_sub_path }}"
    timeout: ${{ parameters.timeout }}
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `name` | `str` | yes | — | Human-readable label shown in logs. |
| `run` | `str` | yes | — | Plugin key name to execute (built-in or custom). |
| `args` | `dict` | no | `{}` | Arguments passed to the plugin. Validated by the plugin's `Args` model. Supports [templating](#templating). |
| `fail` | `str` | no | `fast` | Failure handling strategy. One of `fast`, `after_all`, `never`. See below. |
| `run_if` | `bool` or template | no | `null` (no condition) | At runtime, the checker evaluates this before resolving the stage's arguments. If false, the stage is skipped. Supports [templating](#templating). |
| `register_output` | `str` | no | `null` | If set, stores the stage result in `outputs.<key>` for use by later stages. Here `<key>` is the value this field is set to. |

#### `fail` values

| Value | Behaviour |
|---|---|
| `fast` | *(default)* Stop the pipeline immediately and mark the task as failed. |
| `after_all` | Continue running remaining stages, but mark the task as failed at the end. |
| `never` | Ignore the failure; the pipeline continues and the task is not marked as failed. |

---

## Templating

Pipeline `args` values and `run_if` conditions support [Jinja2](https://jinja.palletsprojects.com/en/3.0.x/) templating using `${{ ... }}` syntax. Expressions are evaluated just before the plugin is executed.

```yaml
args:
  origin: "${{ global.temp_dir }}/${{ task.task_sub_path }}"
  username: ${{ env.GITLAB_USER_LOGIN }}
  score: ${{ outputs.test_result.percentage }}
  run_linting: ${{ parameters.run_linting }}
```

### Available template variables

#### `global` — [`GlobalPipelineVariables`](../../checker/checker/pipeline.py) {#global}

Available in all three pipeline types.

| Variable | Type | Description |
|---|---|---|
| `global.ref_dir` | `str` | Absolute path to the reference (private) repository root. |
| `global.repo_dir` | `str` | Absolute path to the student repository root. |
| `global.temp_dir` | `str` | Absolute path to the temporary working directory prepared for testing. |
| `global.task_names` | `list[str]` | Names of all tasks being tested in this run. |
| `global.task_sub_paths` | `list[str]` | Relative paths of all tasks being tested in this run. |

#### `task` — [`TaskPipelineVariables`](../../checker/checker/pipeline.py) {#task}

Available only in `tasks_pipeline` and `report_pipeline` (not in `global_pipeline`).

| Variable | Type | Description |
|---|---|---|
| `task.task_name` | `str` | Name of the current task (e.g. `"hello_world"`). |
| `task.task_sub_path` | `str` | Relative path to the current task folder (e.g. `"1.FirstGroup/hello_world"`). |
| `task.task_score_percent` | `float` | Deadline-adjusted score multiplier in `[0.0, 1.0]`. |
| `task.verdict` | `str` | `OK` by default; in `report_pipeline`, `OK` for a successful task pipeline or `FAIL` for a failed task/global pipeline. |

#### `parameters`

Key/value pairs from [`default_parameters`](#default_parameters) merged with any overrides from `parameters` section of `.group.yml`, `.task.yml`, or `.tasks.yml`.

```yaml
run_if: ${{ parameters.run_linting }}
args:
  timeout: ${{ parameters.timeout }}
```

#### `env`

Dictionary of all environment variables present when the checker process started.

```yaml
args:
  report_token: ${{ env.MANYTASK_TOKEN }}
```

#### `outputs`

Results of previous pipeline stages that used `register_output` to save their outputs under `<key>`. Each entry is a [`PipelineStageResult`](../../checker/pipeline.py) object.

| Field | Type | Description |
|---|---|---|
| `outputs.<key>.name` | `str` | Stage name. |
| `outputs.<key>.failed` | `bool` | Whether the stage failed. |
| `outputs.<key>.skipped` | `bool` | Whether the stage was skipped. |
| `outputs.<key>.percentage` | `float \| None` | Score percentage returned by the plugin (default `1.0` on success). |
| `outputs.<key>.elapsed_time` | `float \| None` | Wall-clock time in seconds. |
| `outputs.<key>.output` | `str` | Text output from the plugin. |

Example:

```yaml
- name: "Run tests"
  run: "run_pytest"
  register_output: test_result
  args: ...

- name: "Report score"
  run: "report_score_manytask"
  args:
    score: ${{ outputs.test_result.percentage }}
    ...
```


## Task and group sub-configs {#taskymltaskgroupyml-sub-configs}

Place `.group.yml` in a group folder. Use `.task.yml` for one task named after its folder;
this file may be empty or contain only `version: 1`. Use `.tasks.yml` for several named tasks
sharing one folder. Only one of `.task.yml` and `.tasks.yml` may exist in a folder.

The `.tasks.yml` format requires a nonempty `tasks` mapping whose keys are logical task names.
A `tasks` mapping in `.task.yml` is rejected with a request to rename the file. Each entry is
an object of task overrides, or `{}` to inherit all defaults. The mapping creates only those named tasks; it does not also create a task named after the folder. Task names
must be unique across the course, including folder-derived names. Each logical task is listed
separately in `.manytask.yml`.

`checker schema <output_folder>` generates `schema-task.json` for `.task.yml` and
`schema-tasks.json` for `.tasks.yml`, alongside the root configuration schemas.

Example:

```yaml
# .task.yml
version: 1

structure:           # optional — overrides inherited structure for this folder
  ignore_patterns: ["*.pyc"]
  public_patterns: ["README.md", ".task.yml", ".tasks.yml"]
  private_patterns: ["tests/", ".*"]

parameters:          # optional — merged on top of default_parameters
  allow_change: ["solution.py"]
  timeout: 60
  run_linting: false

task_pipeline:       # optional — replaces testing.tasks_pipeline for this task
  - name: "Run tests"
    run: "run_pytest"
    args:
      origin: ${{ global.temp_dir }}
      target: ${{ task.task_sub_path }}

report_pipeline:     # optional — replaces testing.report_pipeline for this task
  - name: "Report score"
    run: "report_score_manytask"
    args: ...
```

| Field | Type | Description |
|---|---|---|
| `version` | `int` | Must be `1`. File-level only, not repeated in `tasks` entries. |
| `structure` | object | Same fields as root [`structure`](#structure). Each supplied list replaces the inherited list for this folder. File-level only: shared by every task in the folder. |
| `tasks` | `map[str, object]` | Required in `.tasks.yml`; not accepted in `.task.yml`. Nonempty mapping of logical task names to overrides; entries may contain `parameters`, `task_pipeline`, and `report_pipeline`. |
| `parameters` | `object \| null` | Merged per key on top of inherited parameters. A task entry takes precedence over file-level defaults; `null` in an entry clears the file-level defaults while retaining group/root parameters. |
| `task_pipeline` | `list[stage] \| null` | Replaces the inherited task pipeline. Note "task", not "tasks". `[]` disables the pipeline; `null` in an entry uses the group/root pipeline instead of the file-level default. |
| `report_pipeline` | `list[stage] \| null` | Replaces the inherited report pipeline. `[]` disables the pipeline; `null` in an entry uses the group/root pipeline instead of the file-level default. |

> **`structure` replaces, `parameters` merge.** Each `structure` list you set in a sub-config
> discards the root list for that folder — if you override `private_patterns`, repeat every entry
> you still need, including `".*"`. Parameters, by contrast, are merged
> (`default_parameters` < `.group.yml` < task-file defaults < the `.tasks.yml` entry), so an override
> can set a single key. Pattern lists and pipelines replace their inherited values.

Task config files are discovered and validated regardless of whether the task is enabled or
listed in `.manytask.yml`. Scheduling still determines which tasks are graded or exported.

If the pipeline is defined for the smaller scope, this definition overrides larger scope. The priority is then:

1. The individual entry in `.tasks.yml`'s `tasks` mapping
2. Top-level `.tasks.yml` defaults, or the single-task `.task.yml` config
3. `.group.yml` in the parent group folder
4. Root `testing.tasks_pipeline` / `testing.report_pipeline`

### `parameters.allow_change` {#allow_change}

Optional file-pattern list, inherited like other parameters and supported in both task formats.
See [Explicit editable files](../03_teachers/05_checker_configuration.md#explicit-editable-files) for the format comparison,
plugin usage, and shared-folder examples.

For `.task.yml`, plugins and [`skip_unchanged_tasks`](#skip_unchanged_tasks) can consume the list;
file merging continues to follow `structure`. For `.tasks.yml`, the list also controls automatic
workspace preparation. Its patterns must be nonempty relative `Path.glob` patterns without `..`
components. A more specific list replaces the inherited list, including an explicit empty list.

In `.tasks.yml`, a missing or `null` effective list keeps the structure-based merge for the folder; `[]`
contributes no student files. All selected tasks share one prepared workspace using their combined
lists. See the [preparation rules](../03_teachers/05_checker_configuration.md#shared-folder-preparation) for ordering,
student deletions, and the effect of an unrestricted task.

### `parameters.check_on_change` {#check_on_change}

Optional list of folder-relative glob patterns for `last_commit_changes` in folders shared by
multiple `.tasks.yml` entries. Use the same pattern syntax and inheritance as `allow_change`.
Omit the parameter or set it to `null` to use `allow_change` for selection. Set it to `[]` to disable
selection by file changes for that task. Workspace preparation uses `allow_change`, so include any required student
dependencies there. See the [shared-folder example](../03_teachers/05_checker_configuration.md#several-tasks-in-one-folder).

To compare only these files against the published templates after selecting a task, set
`testing.skip_unchanged_tasks: check_on_change`. This comparison reads the named parameter directly.

## Complete example of the file

```yaml
# .checker.yml
version: 1

structure:
  ignore_patterns:
    - ".git"
    - ".idea"
    - ".vscode"
    - "__pycache__"
    - ".venv"
    - ".*_cache"
    - "*.pyc"
  public_patterns:
    # Only the dotfiles students need — never a bare "*" (see structure section).
    - ".gitignore"
    - ".gitlab-ci-students.yml"
  private_patterns:
    - ".*"
    - "*private*"

default_parameters:
  run_testing: true
  run_linting: true
  timeout: 10

export:
  destination: https://gitlab.example.com/course/public-repo
  default_branch: main
  commit_message: "chore(auto): export new tasks"
  templates: search

testing:
  changes_detection: last_commit_changes
  search_plugins: ["tools/plugins"]

  global_pipeline:
    - name: "Install requirements"
      run: "run_script"
      args:
        origin: ${{ global.temp_dir }}
        script: "pip install -r requirements.txt"
        timeout: 120

  tasks_pipeline:
    - name: "Check forbidden patterns"
      fail: fast
      run: "check_regexps"
      args:
        origin: "${{ global.temp_dir }}/${{ task.task_sub_path }}"
        patterns: ["**/*.py"]
        regexps: ["exit\\(0\\)"]

    - name: "Run linter"
      run_if: ${{ parameters.run_linting }}
      fail: after_all
      run: "run_script"
      args:
        origin: ${{ global.temp_dir }}
        script: "python -m ruff check ${{ task.task_sub_path }}"

    - name: "Run tests"
      run_if: ${{ parameters.run_testing }}
      fail: fast
      run: "run_pytest"
      register_output: test_result
      args:
        origin: ${{ global.temp_dir }}
        target: ${{ task.task_sub_path }}
        timeout: ${{ parameters.timeout }}
        report_percentage: true

  report_pipeline:
    - name: "Report score"
      run: "report_score_manytask"
      args:
        username: ${{ env.GITLAB_USER_LOGIN }}
        task_name: ${{ task.task_name }}
        score: ${{ outputs.test_result.percentage }}
        report_url: https://manytask.example.com/api/course-name/report
        report_token: ${{ env.MANYTASK_TOKEN }}
        check_deadline: true
```
