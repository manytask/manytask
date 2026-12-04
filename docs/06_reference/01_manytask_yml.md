# `.manytask.yml` Reference

The `.manytask.yml` file is the primary course configuration file. It is stored in the course's private repository and pushed to the Manytask server to update course settings, deadlines, and grading rules. It is also used by `checker export` command to export only tasks that are started.  Additionally, it is used by `checker validate` to ensure integrity of the deadlines and local files

## Top-level structure

```yaml
version: 1
status: in_progress   # optional

ui:
  ...

deadlines:
  ...

grades:               # optional
  ...

rms:                  # optional
  ...

mr_review:            # optional
  ...
```

| Field | Type | Required | Description |
|---|---|---|---|
| `version` | integer | yes | Config format version. Currently only `1` is supported. |
| `status` | string | no | Course lifecycle status. See [Course Statuses](#status). |
| `ui` | object | yes | UI display settings. See [`ui`](#ui). |
| `deadlines` | object | yes | Deadline schedule and submission rules. See [`deadlines`](#deadlines). |
| `grades` | object | no | Final grade computation rules. See [`grades`](#grades). |
| `rms` | object | no | GitLab CI config path and protected-branch settings applied to every student repository. See [`rms`](#rms). |
| `mr_review` | object | no | Merge-request review bot settings. See [`mr_review`](#mr_review). |


## `status`

Controls the course lifecycle stage. When omitted, the status is not changed on update.

| Value | Description |
|---|---|
| `created` | Course was just created; no tasks yet; students cannot access it. |
| `hidden` | Course has tasks but is hidden from students; teachers have full access. |
| `in_progress` | Course is active and running. |
| `all_tasks_issued` | No more tasks will be added; maximum possible grade is finalized. |
| `doreshka` | Post-course upsolving period allowing students to earn additional points, which only satisfactory (3 out of 5) grade is possible. |
| `finished` | Course is fully completed; no longer shown on the student main page. |

Status can also be changed through the admin panel without modifying the config file.


## `ui`

Controls how the course is displayed in the Manytask web interface.

```yaml
ui:
  task_url_template: https://rms.example.com/course/students/$USER_NAME/$GROUP_NAME/$TASK_NAME
  links:
    "TG Channel": https://t.me/joinchat/example
    "LMS": https://lms.example.com/
```

| Field | Type | Required | Description |
|---|---|---|---|
| `task_url_template` | string | yes | URL template for linking to individual tasks in Repository Management System (RMS, e.g. GitLab). Must start with `http://` or `https://`. |
| `links` | dict[string, string] | no | Named links shown in the course UI (e.g. Telegram, LMS). Any number of entries. |

### `task_url_template` macros

The following placeholders are substituted at render time:

| Macro | Replaced with |
|---|---|
| `$GROUP_NAME` | The task group name (e.g. `week_1`) |
| `$TASK_NAME` | The task name (e.g. `task_1_1`) |
| `$USER_NAME` | The student's username in the RMS |


## `deadlines`

Defines the timezone, submission policy, and the full schedule of task groups.

```yaml
deadlines:
  timezone: Europe/Moscow
  deadlines: hard
  max_submissions: 10       # optional
  submission_penalty: 0.1   # optional

  schedule:
    - group: week_1
      ...
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `timezone` | string | yes | — | Timezone name applied to all naive datetimes in the schedule (e.g. `Europe/Moscow`, `Europe/Berlin`, `UTC`). Should be in [IANA Time Zone Database](https://www.iana.org/time-zones) format. |
| `deadlines` | string | no | `hard` | Deadline scoring mode. `hard` or `interpolate`. See [Deadline modes](#deadline-modes). |
| `max_submissions` | integer | no | unlimited | Maximum number of submissions allowed per task. Must be a positive integer. |
| `submission_penalty` | float | no | `0` | Score penalty applied per extra submission beyond the limit. Must be non-negative. |
| `schedule` | list | yes | — | Ordered list of task groups. See [`schedule` group](#schedule-group). |

### Deadline modes

| Mode | Behaviour |
|---|---|
| `hard` | Each step's multiplier takes effect at its exact timestamp and holds until the next boundary. |
| `interpolate` | The multiplier changes linearly from 100% at `start` to the first step, then between consecutive steps. The checker accepts the legacy `window` setting and uses the scheduled intervals for scoring. |

Both modes award zero before `start` and from `end` onward. After the last step, its
multiplier holds until `end`. A group without steps awards full credit from
`start` (inclusive) to `end` (exclusive).


## `schedule` group {#schedule-group}

Each entry in `schedule` represents a logical group of tasks (e.g. a week, a topic, a homework set).

```yaml
schedule:
  - group: week_1
    start: 2025-01-01 10:00
    steps:
      0.5: 2025-01-08 23:59
    end: 2025-01-15 23:59
    enabled: true
    tasks:
      - task: task_1_1
        score: 10
      - task: task_1_2
        score: 10
        is_bonus: true
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `group` | string | yes | — | Unique group identifier. Must be unique across all groups in the schedule. |
| `start` | datetime | yes | — | When the group opens. Format: `YYYY-MM-DD HH:MM`. Timezone from `deadlines.timezone` is applied. |
| `end` | datetime or timedelta | **yes** | — | Deadline after which score drops to zero. See [Date and timedelta formats](#date-and-timedelta-formats). Must be after `start`. |
| `steps` | dict[float, datetime or timedelta] | no | `{}` | Intermediate score multiplier cutoffs. Keys are multipliers (0–1); values are dates or timedeltas. See [Steps](#steps). |
| `enabled` | boolean | no | `true` | Whether the group is visible and active. Set to `false` to hide the group from students. |
| `tasks` | list | no | `[]` | Tasks belonging to this group. See [`task`](#task). |

### Steps

`steps` is a mapping from a **score multiplier** (float between 0 and 1, exclusive) to a **deadline** (datetime or timedelta from `start`).

```yaml
steps:
  0.5: 2025-01-08 23:59   # after this date, max score is 50%
  0.3: 13d 05:00:00       # 13 days and 5 hours after start, max score drops to 30%
```

- Steps must be in **chronological order** (each step deadline must be after the previous one).
- All step deadlines must be after `start` and before `end`.
- In `hard` mode: each step is a hard cutoff — the multiplier drops instantly at the step deadline.
- In `interpolate` mode: score is linearly interpolated between consecutive step boundaries.

If a course previously uploaded steps given as durations, upload its `.manytask.yml`
again after upgrading the server to restore those steps in the stored schedule.

### Date and timedelta formats

| Format | Example | Description |
|---|---|---|
| Absolute datetime | `2025-01-15 23:59` | Parsed as `YYYY-MM-DD HH:MM`; timezone from `deadlines.timezone` is applied. |
| Timedelta | `13d 05:00:00` | Duration relative to the group's `start`. Format: `Dd HH:MM:SS`. |


## `task`

Each task entry inside a group's `tasks` list.

```yaml
tasks:
  - task: task_1_1
    score: 10
    enabled: true
    is_bonus: false
    is_large: false
    is_special: false
    min_score: 0
    url: https://example.com/task-description
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `task` | string | yes | — | Unique task identifier. Must be unique across **all** tasks in the entire schedule. |
| `score` | integer | yes | — | Maximum score awarded for this task. |
| `enabled` | boolean | no | `true` | Whether the task is active. Disabled tasks are hidden from students and checker export. |
| `is_bonus` | boolean | no | `false` | Marks the task as a bonus task. Bonus scores are counted separately and do not affect the base percentage. |
| `is_large` | boolean | no | `false` | Marks the task as a large (major) task. Used in grade computation via `large_count`. |
| `is_special` | boolean | no | `false` | Marks the task as special. Special tasks are displayed differently in the UI. |
| `min_score` | integer | no | `0` | Threshold for automatically marking a large task as solved when its score changes to a positive value at or above this threshold. See [task completion](#task-completion). |
| `url` | string | no | `null` | Optional direct URL to the task description. Overrides the `task_url_template` for this task. Must be a valid HTTP/HTTPS URL. |

### Task completion {#task-completion}

Completion is stored separately from the score as `is_solved`. For a large task, a score change
to a positive value at or above `min_score` automatically marks it as solved. Raising `min_score`
or a later automatic score reduction does not revoke an earned completion flag.

Course administrators can explicitly set or clear **Is solved** in the score table's edit dialog,
including without changing the score. `large_count` counts enabled, started large tasks whose
saved completion flag is true; it does not compare their scores with the current threshold.


## `grades`

Optional section that defines how a final grade is computed from a student's accumulated scores.

```yaml
grades:
  grades:
    5:
      - { "percent": 90, "large_count": 1 }
      - { "percent": 80, "large_count": 2 }
    4:
      - { "percent": 80, "large_count": 1 }
      - { "percent": 70, "large_count": 2 }
    3:
      - { "percent": 60 }
    2:
      - { "": 0 }
```

| Field | Type | Required | Description |
|---|---|---|---|
| `grades` | dict[integer, list[dict]] | **yes** (if section present) | Mapping from grade value to a list of condition sets. |

### Grade evaluation logic

Grades are evaluated from **highest to lowest**. The first grade whose conditions are satisfied is assigned to the student.

Each grade value maps to a **list of condition sets** (disjunctive normal form):

- A student satisfies a grade if they satisfy **at least one** condition set in the list (logical OR).
- A condition set is satisfied if **all** key-value pairs in the dict are met (logical AND).
- Each key is a **path** into the student's score data; each value is the **minimum** required value.

### Built-in score paths

| Path | Type | Description |
|---|---|---|
| `percent` | float | Percentage of total non-bonus score earned (0–100). |
| `total_score` | integer | Raw total score earned. |
| `large_count` | integer | Number of enabled, started large tasks (`is_large: true`) marked as solved. See [task completion](#task-completion). |
| `scores/<task_name>` | integer | Score for a specific task, e.g. `scores/task_1_1`. |

### Catch-all (lowest grade)

Use an empty key `""` with value `0` to create a condition that always matches — useful for the lowest grade:

```yaml
2:
  - { "": 0 }
```

## `rms`

Optional section controlling two GitLab settings applied to every student repository of the course: the CI config path (which pipeline definition the student's fork runs) and protected-branch rules.

```yaml
rms:
  ci_config_path: .gitlab-ci.yml@caos-ami/public-2026   # optional
  protected_branches:                                    # optional
    - name: main
      push_access_level: developer      # no_access | developer | maintainer
      merge_access_level: developer     # no_access | developer | maintainer
      allow_force_push: true
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `ci_config_path` | string | no | `.gitlab-ci.yml@<gitlab_course_public_repo>` | External CI config path (GitLab's `ci_config_path` project setting), e.g. `.gitlab-ci.yml@group/public-repo`. |
| `protected_branches` | list | no | a single entry for the course's default branch, `developer`/`developer`, `allow_force_push: true` | Branches to protect on every student repository. See [`rms` protected branch](#rms-protected-branch). |

### `rms` protected branch {#rms-protected-branch}

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `name` | string | yes | — | Branch name. Must be non-empty and unique within `protected_branches`. GitLab allows protecting a branch that does not exist yet, so this does not have to be created in advance. |
| `push_access_level` | string | no | `developer` | Minimum role allowed to push directly to the branch: `no_access`, `developer`, or `maintainer`. |
| `merge_access_level` | string | no | `developer` | Minimum role allowed to accept merge requests into the branch: `no_access`, `developer`, or `maintainer`. |
| `allow_force_push` | boolean | no | `true` | Whether force-pushes are allowed on the branch. |

### Applying `rms` settings

`rms` settings are applied to a student's GitLab repository:

- when their repository is first created (enrollment / `create_project`);
- when they are re-enrolled on an already-created repository;
- to **every** existing student repository of the course, in the background, whenever the `rms` section's effective (defaults-resolved) value changes on a config push (`update_config`). The HTTP response does not wait for this pass; it runs in a background thread and is idempotent (it only writes settings that differ from the desired state).

If the background pass fails for some repositories (e.g. a transient GitLab error), it is retried on the next `update_config` call for the course — even if the `rms` section itself did not change — or by running the manual script:

```bash
python -m manytask.scripts.reconcile_student_repos <course_name>
```

This script applies the course's current `rms` settings to every student repository synchronously, prints a per-repository summary, and exits non-zero if any repository failed.


## `mr_review`

Optional section consumed by the **mr-reviewer bot**, not by the Manytask web app. When a course opts into manual code review through merge requests, the bot reads this subsection from the same `.manytask.yml` (delivered by the `deploy-mr-review` CI job). If the section is absent, the bot does not scan the course.

```yaml
mr_review:
  gitlab_group: my-course/students-2026
  score_comment_pattern: "Score: {score}"
  tasks:
    - name: compgraph
      manual_review: true
      checklist:
        - type: pipeline_passed
        - type: forbidden_files
          extensions: [csv, json, txt]
        - type: folder_structure
          required_path: "week_1/compgraph"
```

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `gitlab_group` | string | yes | — | GitLab group path the bot scans for open student merge requests. |
| `score_comment_pattern` | string | no | `Score: {score}` | Template a teacher's grade comment must match. Must contain exactly one `{score}` placeholder. |
| `tasks` | list | yes | — | Tasks the bot handles. See [`mr_review` task](#mr_review-task). |

### `mr_review` task {#mr_review-task}

Each entry ties a task (by name) to the checklist run on its merge requests. The task `name` must match the label put on the MR.

| Field | Type | Required | Default | Description |
|---|---|---|---|---|
| `name` | string | yes | — | Task identifier; also the GitLab label that routes an MR to this task's checklist. |
| `manual_review` | boolean | no | `true` | Whether the polling worker processes this task. Set `false` to skip it. |
| `checklist` | list | yes | — | Ordered checklist steps. See [checklist steps](#checklist-steps). |

### Checklist steps

Each step is a mapping discriminated by `type`. Steps run in order and the summary is posted back to the MR as a single bot comment.

| `type` | Extra fields | Description |
|---|---|---|
| `pipeline_passed` | — | The MR head pipeline must be `success`. |
| `forbidden_files` | `extensions: [str]` (≥1) | The MR must not add files with any of these extensions. |
| `folder_structure` | `required_path: str` | Every change in the MR must live under this path. |
| `run` | `command: str` | Runs `<command>` in a sandboxed shallow checkout of the MR. **Trusted code** — only enable for staff you trust. |

## Validation rules

- `version` must be `1`.
- `task_url_template` must start with `http://` or `https://`.
- `timezone` must be a valid IANA timezone name.
- `max_submissions` must be a positive integer if specified.
- `submission_penalty` must be non-negative.
- All `group` names must be unique within the schedule.
- All `task` names must be unique across the entire schedule (not just within a group).
- `end` must be after `start`.
- Each `step` deadline must be strictly after the previous step (or `start`) and before `end`.
- Step timedeltas must be positive.
- `score` and `min_score` are integers; `min_score` defaults to `0`.
- `url` on a task must be a valid HTTP/HTTPS URL if specified.


## Complete example

```yaml
version: 1
status: in_progress

ui:
  task_url_template: https://rms.example.com/course/students/$USER_NAME/$GROUP_NAME/$TASK_NAME
  links:
    "TG Channel": https://t.me/joinchat/example
    "TG Chat": https://t.me/joinchat/example2
    "LMS": https://lms.example.com/

deadlines:
  timezone: Europe/Moscow
  deadlines: hard
  max_submissions: 10
  submission_penalty: 0.1

  schedule:
    - group: week_1
      start: 2025-01-01 10:00
      steps:
        0.5: 2025-01-08 23:59
      end: 2025-01-15 23:59
      enabled: true
      tasks:
        - task: task_1_1
          score: 10
        - task: task_1_2
          score: 10
        - task: task_1_3
          score: 20
          is_large: true
          min_score: 10

    - group: week_2
      start: 2025-01-08 10:00
      steps:
        0.5: 2025-01-15 23:59
        0.3: 13d 05:00:00
      end: 13d 05:59:59
      enabled: true
      tasks:
        - task: task_2_1
          score: 15
        - task: task_2_2
          score: 15
          is_bonus: true
          url: https://example.com/task-2-2-description

grades:
  grades:
    5:
      - { "percent": 90, "large_count": 1 }
      - { "percent": 80, "large_count": 2 }
    4:
      - { "percent": 75, "large_count": 1 }
      - { "percent": 65, "large_count": 2 }
    3:
      - { "percent": 60 }
    2:
      - { "": 0 }
```
