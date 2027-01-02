# Checker configuration (`.checker.yml`)

The `.checker.yml` file lives in the root of your **private** repository and answers three
questions:

1. **What do students see?** — which files are exported to the public repository.
2. **What are students allowed to change?** — which of their files survive into the grading tree,
   and which ones are silently replaced by your originals.
3. **How is a solution graded?** — the pipelines and plugins that run for each task.

This page is a step-by-step guide for writing that file. For the exhaustive field-by-field
description see the [`.checker.yml` reference](../06_reference/02_checker_yml.md).

The examples below use a small Python course. The same rules apply to any language — the
[course template](03_course_template.md) ships equivalent C++, Go, Rust and Bash groups.

---

## The file classification model

Everything in `.checker.yml` starts with `structure`. Every file in the private repository falls
into exactly one of **four** classes, which determine export and the default grading merge.

```yaml
structure:
  ignore_patterns: [".git", "__pycache__", ".venv", "*.pyc"]
  public_patterns: [".gitignore", ".gitlab-ci.yml", ".task.yml", ".tasks.yml", ".group.yml"]
  private_patterns: [".*", "*private*"]
```

| Class | Matched by | Exported to public repo? | At grading time the file comes from |
|---|---|---|---|
| **ignored** | `ignore_patterns` | no | nowhere — never copied |
| **public** | `public_patterns` | yes | the **private** repo (student edits discarded) |
| **private** | `private_patterns` | no | the **private** repo (student never had it) |
| **other** | nothing above | yes | the **student's** repo |

> **By default, the "other" class is the student-editable set.** This is the main consequence
> of the model: you do not list the files a
> student may change — you list the files they may *not* change, and everything left over is
> theirs.

Tasks can also provide optional [`allow_change` patterns](#explicit-editable-files) to select
files for plugins or, in `.tasks.yml`, automatic workspace preparation. Export always follows `structure`.

Precedence when a file matches several lists is `ignore_patterns` > `public_patterns` >
`private_patterns`. A public match wins over a private one, which is why an over-broad
`public_patterns` entry is dangerous — see [Rules for writing patterns](#rules-for-writing-patterns).

## Where student edits actually go

`checker check` and `checker grade` never run tests in the student's checkout. Their default
**structure-based merge** builds a fresh tree in a temporary directory, in two passes:

```text
pass 1 — from the STUDENT repository:   "other" files only      → the solution
pass 2 — from the PRIVATE repository:   public + private files  → overwrites pass 1
```

```mermaid
flowchart LR
    S["student repo<br/>add.py, test_public.py*"] -->|other files only| M["merged tree<br/>used for grading"]
    P["private repo<br/>test_public.py, test_private.py, .task.yml"] -->|public + private, overwrite| M
```

So if a student "fixes" a test to make it pass, pass 2 puts your version back on top and the edit
has no effect — **but only if that test is classified as public or private.** A visible test that
matches no pattern list is an "other" file, so pass 1 takes the student's edited copy and pass 2
never overwrites it.

> **Visible does not mean protected.** `test_public.py` is exported to students whether or not you
> list it, because ordinary files are exported by default. Being exported is *not* what protects
> it. If you want the student's edits to it discarded at grading time, you must put it in
> `public_patterns` explicitly.

With this merge, gold solutions never enter the merged tree: export replaces them
with their `.template` counterparts (see [Templates](#templates)), and grading takes `add.py`
from the student because it is an "other" file. Shared-folder tasks can additionally use
[`allow_change` preparation](#shared-folder-preparation), described below.

## Procedure: designing `structure` for a course

**Step 1 — decide what students must never touch.** Tests, task metadata and CI definitions. Make
them public (visible, still tamper-proof) or private (invisible). Listing them is what makes them
tamper-proof — leaving a visible test unlisted means the student's version is the one that runs.

**Step 2 — leave the solution files unmatched.** They must be "other" so the student's version is
the one that gets graded. If you accidentally list `add.py` in `public_patterns`, every student is
graded against *your* reference solution and everyone passes.

**Step 3 — hide every secret behind `".*"`.** Dotfiles are private by default with the `".*"` rule,
so a stray `.env` cannot leak. Then allow-list only the dotfiles students genuinely need.

**Step 4 — check the result** with a dry export before pointing it at a real repository:

```bash
checker validate
checker export . ./export-preview
```

Then inspect `./export-preview` and confirm no private test or secret is present.

A configuration following these steps:

```yaml
version: 1

structure:
  ignore_patterns:
    - ".git"
    - "__pycache__"
    - ".venv"
    - "*.pyc"

  # Two jobs here: (1) allow-list the dotfiles students need, since ".*" below makes
  # every dotfile private; (2) pin the visible files students must not change.
  public_patterns:
    - ".gitignore"
    - ".gitlab-ci.yml"    # CI that runs in the student repository
    - ".checker.yml"      # `checker grade` reads it in the student checkout
    - ".manytask.yml"     # deadlines and scores
    - ".task.yml"         # defines one task named after its folder
    - ".tasks.yml"        # defines several named tasks in one folder
    - ".group.yml"        # marks a group folder
    - "test_public.py"    # visible to students, but restored from here at grading time

  private_patterns:
    - ".*"                # every dotfile not allow-listed above
    - "*private*"         # test_private.py, test_private.cpp, ... in one rule
```

`test_public.py` is listed even though it would be exported anyway: the entry is there to make it
**tamper-proof**, not to publish it. `README.md` is absent because a student rewriting their own
copy of the task statement harms nobody. And `add.py` is deliberately absent from every list — that
is what makes it the student's to edit.

> The [course template](03_course_template.md) omits `test_public.py` from `public_patterns`. It
> gets away with it because its private tests are the ones that produce the score, so a tampered
> public test cannot inflate a grade. If any part of your score comes from public tests, list them.

## Rules for writing patterns

Patterns are matched with `Path.match` **at each directory level individually**.

- **`**` is not supported.** Write `"*.py"`, not `"**/*.py"`.
- **Never put a bare `"*"` in `public_patterns`.** `Path.match("*")` matches *every* file including
  dotfiles. Because public wins over private, this marks `test_private.py` as public and leaks it
  into the student repository. You never need it: ordinary files are exported regardless.
- **A directory that matches is copied whole.** If a directory matches `public_patterns` or
  `private_patterns`, everything inside it is copied — `private_patterns` is *not* re-evaluated for
  its contents. So `public_patterns: ["tools"]` publishes every file under `tools/`, including a
  `tools/test_private.py`. Prefer matching files over matching directories when a folder holds a
  mix.
- **Match by convention, not by enumeration.** `"*private*"` covers every language's hidden tests,
  so adding a new language needs no change here.

## Per-group and per-task overrides

A folder becomes a **group** when it contains `.group.yml`. The primary task format is `.task.yml`:
one task per folder, named after that folder. The file may be empty or contain only `version: 1`.
To define several named tasks in one folder, use a `.tasks.yml` file with a
[`tasks` mapping](#several-tasks-in-one-folder). Use only one task-file format per folder.
Both formats can override the root configuration.

```yaml
# python/add/.task.yml
version: 1

structure:            # optional
  private_patterns: [".*", "*private*", "reference_data"]

parameters:           # optional — merged on top of default_parameters
  timeout: 60

task_pipeline:        # optional — replaces testing.tasks_pipeline for this task
  - name: "Run tests"
    run: "run_pytest"
    args:
      origin: ${{ global.temp_dir }}
      target: ${{ task.task_sub_path }}
```

Two different merge behaviors, easy to mix up:

- **`structure` fields replace, they do not merge.** Setting `private_patterns` in a `.task.yml` or `.tasks.yml`
  discards the root list for that folder — repeat the entries you still need, including `".*"`.
- **`parameters` merge**, with the narrower scope winning: `default_parameters` < `.group.yml` <
  task-file defaults < the individual `.tasks.yml` entry.

Pipelines resolve by the same narrowest-wins rule: task config → `.group.yml` → root
`testing.tasks_pipeline`. Note the singular key `task_pipeline` in sub-configs versus the plural
`tasks_pipeline` in the root file.

Task config files are discovered and validated even for tasks absent from the schedule or disabled
there. Only tasks enabled in `.manytask.yml` are selected for grading or publishing.

## Explicit editable files

`parameters.allow_change` is optional in both formats, but has different effects:

- **`.task.yml`:** `structure` determines which files come from the student and which come from
  the reference repository. Plugins can use `allow_change` for copying or checking selected files.
  It can also support [`skip_unchanged_tasks`](../06_reference/02_checker_yml.md#skip_unchanged_tasks) when
  enabled. Defining it alone does not change file merging.
- **`.tasks.yml`:** the checker additionally uses `allow_change` to rebuild the shared folder from
  reference files, then overlay matching student files. It combines the lists of selected tasks
  sharing that folder. If any selected task has no effective list, the folder keeps the normal
  `structure`-based merge.

In both formats, `structure` determines which files are published during export. The list follows
ordinary parameter inheritance: `default_parameters` → `.group.yml` → task-file defaults → the
individual `.tasks.yml` entry. A more specific list replaces the inherited list.

### Using `allow_change` with plugins {#optional-an-explicit-allow-list-with-allow_change}

Plugins read the list through `parameters.allow_change` and interpret its patterns. For example,
a task can select a sibling implementation shared by several subtasks:

```yaml
# clang-dict/.task.yml
version: 1
parameters:
  allow_change:
    - ../clang-fun/checker/*.cpp
    - ../clang-fun/checker/*.h
```

Pass the list as `patterns` to [`copy_files`](../06_reference/03_checker_plugins.md#copy_files) or
[`check_regexps`](../06_reference/03_checker_plugins.md#check_regexps). A task that needs no such file selection can
omit the parameter.

### Automatic workspace preparation for `.tasks.yml` {#shared-folder-preparation}

Preparation finishes **once per selected folder, before the global pipeline**. The checker copies
reference files, including solutions and excluding ignored files, then overlays student files
using the combined patterns. Matching reference files are removed first so student deletions
remain absent. Only selected tasks contribute patterns, and all their pipelines use the same
workspace without resets between tasks.

For this preparation, patterns use Python `Path.glob` relative to the task folder, including
recursive patterns such as `"src/**/*.py"`. They must be nonempty relative paths without `..`
components. After inheritance, a missing or `null` list keeps the structure-based merge for the
whole folder. An empty list (`[]`) contributes no student files; if all selected lists are empty, only
reference files are used. See the [shared-folder example](#several-tasks-in-one-folder) below.

## Several tasks in one folder

For example, keep two implementations and their tests in `python/arithmetic/`:

```text
python/arithmetic/
  .tasks.yml
  add.py
  add.py.template
  multiply.py
  multiply.py.template
  test_private.py
```

```yaml
# python/arithmetic/.tasks.yml
version: 1

parameters:                 # shared defaults
  timeout: 30

tasks:
  add:
    parameters:
      allow_change: ["add.py"]
  multiply:
    parameters:
      allow_change: ["multiply.py", "add.py"]
      check_on_change: ["multiply.py"]
      timeout: 60
```

Selecting `multiply` copies both student implementations into the workspace so it can call the
student's `add`. Selecting only `add` copies the student's `add.py` and uses the reference
`multiply.py`.
Both tasks inherit common top-level settings. Here `add` uses a timeout of
30 seconds and `multiply` uses 60 seconds. A `tasks` entry can override `parameters`,
`task_pipeline` and `report_pipeline`. Set `allow_change` inside `parameters` to choose editable files. Parameters merge per key; pattern
lists and pipelines replace the inherited value, including an explicit empty list.

Keep `version` and `structure` at the top level: one shared folder has one structure for export.
A task entry may be empty (`add: {}`) to inherit all defaults. The `tasks` mapping is required
in `.tasks.yml` and must be nonempty; only its named entries are created, with no extra folder-named
task. `.task.yml` does not accept this mapping: rename a multi-task file to `.tasks.yml`.

Add `add` and `multiply` separately to `.manytask.yml`. Task names must be unique across the
course, including names from flat `.task.yml` files. `checker check --task add` and branch-name
selection address the logical task name; `task.task_sub_path` still points to `python/arithmetic`.
With [`last_commit_changes`](../06_reference/02_checker_yml.md#changes_detection), changing only `add.py`
selects `add`, and changing only `multiply.py` selects `multiply`.
[`check_on_change`](../06_reference/02_checker_yml.md#check_on_change) supplies the selection patterns
for `multiply`. The `add` task uses its `allow_change` list as the default. The
[`skip_unchanged_tasks`](../06_reference/02_checker_yml.md#skip_unchanged_tasks) check can then skip selected
tasks whose solutions still match the published templates.

If `ui.task_url_template` contains `$TASK_NAME`, give each schedule entry a
[`url`](../06_reference/01_manytask_yml.md#task) pointing to the actual shared folder or its statement,
because the logical name is no longer the folder name.

Allow-list both `".task.yml"` and `".tasks.yml"` in `public_patterns` when `private_patterns: [".*", ...]` hides dotfiles.
Once any enabled task in a shared folder has started, the folder is published as a whole under
its normal file patterns. A later sibling's start date does not hide its files; use private
patterns or separate folders for material that must remain unreleased.

## Templates

Students must receive a stub instead of your solution. Two strategies, selected by
`export.templates`:

**`search`** (default) — put the stub in a `.template` file next to the solution:

```python
# python/add/add.py  — reference solution, tested in your CI
def add(a: int, b: int) -> int:
    return a + b
```

```python
# python/add/add.py.template  — exported as add.py
def add(a: int, b: int) -> int:
    raise NotImplementedError("Implement me")
```

An empty `.template` file deletes the original on export. Every task needs at least one
`.template`.

**`create`** — keep one file and mark the part to strip:

```python
def add(a: int, b: int) -> int:
    # SOLUTION BEGIN
    return a + b
    # SOLUTION END
```

is exported as:

```python
def add(a: int, b: int) -> int:
    # TODO: Your solution
```

`search_or_create` allows either strategy per task, but a single task may not use both.

Because your repository holds the *working* solution, `checker check` grades it exactly as a
student submission would be graded — a task whose reference solution fails its own tests is caught
before export.

## Export

```yaml
export:
  destination: https://gitlab.manytask.org/sandbox/public
  default_branch: main
  commit_message: "chore(auto): export new tasks"
  templates: search
  push_options: ["ci.skip"]
```

`push_options` are passed to `git push` as `-o` flags; the default skips CI for the export commit.
Set it to `[]` on servers that do not support push options, such as SourceCraft.

Tasks and groups marked `enabled: false`, or whose `start` date has not arrived, are skipped —
scheduling in `.manytask.yml` doubles as the release mechanism for task text.
For shared folders, any enabled, started task releases the folder; per-task schedules do not
separate the files of sibling tasks.

Run it from the private repository root:

```bash
checker export . ./export --commit
```

## Testing pipelines

```yaml
default_parameters:
  run_testing: true
  timeout: 30

testing:
  changes_detection: last_commit_changes

  tasks_pipeline:
    - name: "Run public tests"
      run_if: ${{ parameters.run_testing }}
      fail: fast
      run: "run_pytest"
      register_output: public_tests
      args:
        origin: "${{ global.temp_dir }}"
        target: "${{ task.task_sub_path }}/test_public.py"
        timeout: ${{ parameters.timeout }}

    - name: "Run private tests"
      run_if: ${{ parameters.run_testing }}
      fail: fast
      run: "run_pytest"
      register_output: private_tests
      args:
        origin: "${{ global.temp_dir }}"
        target: "${{ task.task_sub_path }}/test_private.py"
        timeout: ${{ parameters.timeout }}
        report_percentage: true

  report_after_failure: true
  report_pipeline:
    - name: "Report score to manytask"
      run: "report_score_manytask"
      args:
        origin: "${{ global.temp_dir }}"
        username: ${{ env.GITLAB_USER_LOGIN }}
        task_name: ${{ task.task_name }}
        verdict: ${{ task.verdict }}
        score: ${{ outputs.private_tests.percentage if task.verdict == "OK" else none }}
        report_url: https://app.manytask.org/api/course-name/report
        report_token: ${{ env.MANYTASK_TOKEN }}
        check_deadline: true
```

By default, `checker grade` runs the configured `report_pipeline` after a successful task.
To report both outcomes, pass `task.verdict` to the reporting stage and enable
`testing.report_after_failure` as shown above. The score expression reads the test output only
when the verdict is `OK`. Set `run_if` on any stages that should run for a particular verdict.
If the global pipeline fails, every selected task has verdict `FAIL` for reporting. Manytask
records each accepted `FAIL` report and preserves the student's grade.
Provide the course token through the `MANYTASK_TOKEN` CI variable. Replace
`course-name` in `report_url` with your course slug. The GitLab CI example reads the student's
username from `GITLAB_USER_LOGIN`. For SourceCraft, configure the plugin to read the student's
[user ID from `SOURCECRAFT_CALLER_ID`](../06_reference/03_checker_plugins.md#sourcecraft-score-reporting).

With automatic task detection, `checker grade` enables reporting by default. Selecting tasks
explicitly with `--task`, `--group`, or `--all-tasks` disables reporting unless `--submit-score`
is also passed. `checker check` runs the report pipeline in dry-run mode and never sends scores.

`changes_detection: last_commit_changes` means `checker grade` tests only the tasks touched by the
pushed commits (diff against `CI_COMMIT_BEFORE_SHA` in GitLab CI, or `--base-ref`; `HEAD~1` otherwise).
See the [selection rules](../06_reference/02_checker_yml.md#changes_detection) for shared folders.
`checker check` tests all enabled tasks by default; `--task` and `--group` narrow the selection.

See [Checker pipelines and plugins](08_checker_pipelines_and_plugins.md) and the
[built-in plugin list](../06_reference/03_checker_plugins.md) for the available stages.

## Calibrating C++ benchmarks

Run the golden solutions on the same kind of worker that grades submissions.
Use a fresh grading container with Firejail and a Ninja build configured in
`/opt/course/build-relwithdebinfo`. Mount the private checkout separately.

```bash
checker benchmark . /opt/course --margin 0.30
checker benchmark . /opt/course --task vector_add
```

By default, the command selects enabled tasks whose group has started and whose
task pipeline has an active `cpp_run_benchmarks` stage. Repeat `--task` to select
several by name. The checker reads task files, inherited parameters and stage
arguments from the private checkout. It copies `allow_change` files and the
task's `run.cpp`, when present, into the disposable second directory. Rebuild the
image first if CMake targets or shared dependencies have changed.

The command builds just the benchmark targets with `cpp_build` and runs them
through `cpp_run_benchmarks`. Both `global.ref_dir` and `global.temp_dir` point to
the second directory. Global setup, unrelated task stages and score reporting
are skipped. Benchmark arguments must be resolvable without their outputs.

For example, a golden mean of 0.100 seconds with a limit of 0.110 passes.
The default margin recommends a limit of 0.130 seconds. Suggestions round up
to three significant digits, leave lower bounds alone and never change grading
or edit the checkout. Repeat a slow case across workers before updating
`benchmark_values`. Investigate timeouts and failed correctness checks separately.

Use the command as a required job before publishing. A failed build, failed
benchmark, invalid selection or empty run exits with a nonzero status. The
checker continues through the remaining benchmark tasks and lists failures.

## CI wiring

Two pipelines, one per repository.

**`.releaser-ci.yml`** runs in the *private* repository: it grades your own reference solution and,
if that passes, exports to the public repository.

```yaml
deploy-public:
  stage: deploy
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
  script:
    - git clone https://oauth2:$GITLAB_API_TOKEN@gitlab.manytask.org/sandbox/public ./export
    - cd ./export && git config user.email "ci@manytask.org" && git config user.name "CI Bot" && cd ..
    - checker export . ./export --commit
```

**`.gitlab-ci.yml`** is exported to the students and runs in their repositories. The private
reference is not available there, so it is baked into the test image and passed as the second
argument:

```yaml
grade:
  image: "$TESTENV_IMAGE"
  script:
    - checker grade . /opt/course
```

`checker grade STUDENT_ROOT REFERENCE_ROOT` builds the grading tree from those two roots using
the [merge and preparation rules](#where-student-edits-actually-go) described above.

### Required CI/CD variables

| Variable | Where | Description |
|---|---|---|
| `GITLAB_API_TOKEN` | private repo | Push access to the public repo (`write_repository`, Maintainer) |
| `MANYTASK_TOKEN` | students group | Course token used by `report_score_manytask` |
| `DOCKER_AUTH_CONFIG` | group | Registry credentials so student repos can pull the test image |

## Adding a new task

1. Create `python/new_task/` with `.task.yml` containing `version: 1`.
2. Add the solution `new_task.py`, the stub `new_task.py.template`, `test_public.py` and
   `test_private.py`.
3. Add the task to the schedule in `.manytask.yml` — a task absent from it is never exported or
   graded.
4. Verify locally, then push:

```bash
checker validate
checker check --task new_task
```

## Pre-flight checklist

- [ ] Solution files use the intended [student-file selection rules](#explicit-editable-files):
      unmatched by `structure` for the default merge, or selected by the shared-folder editable lists.
- [ ] Every file that contributes to the score — including visible tests — is in
      `public_patterns` or `private_patterns`. Being exported is not protection.
- [ ] Every task has a `.template` file or a `SOLUTION BEGIN`/`SOLUTION END` pair.
- [ ] `public_patterns` contains no bare `"*"` and no directory holding private files.
- [ ] `private_patterns` starts with `".*"`.
- [ ] `checker validate` passes and `checker check` grades your reference solution green.
- [ ] A trial `checker export . ./export-preview` contains no `*private*` file and no secret.
- [ ] Tamper test: edit a test in a copy of the exported repo, run
      `checker grade <that copy> .`, and confirm the edit had no effect on the result.
