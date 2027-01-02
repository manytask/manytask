# API and Testing Script Interface 

## Checker script 

Please refer to Manytask plugin if you are using Checker (look for `plugins/manytask.py` in Checker folder).

## Custom script 

However, you can implement your own checker just use the Manytask api. Note that all the endpoints require `Authorization: Bearer <token>` or `Authorization: <token>` (deprecated) header contain `MANYTASK_COURSE_TOKEN`, to validate it's authorized checker. The `<course_name>` is the unique name of the course.
  
| method | api endpoint                | description                                       | required in body                                                          | optional in body                                                                                                      | return                                                               |
|--------|-----------------------------|---------------------------------------------------|---------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------|
| POST   | `/api/<course_name>/report`               | report a check result and update the student's score on success | `task`, either `username` or `user_id` | `verdict`, `score`, `check_deadline`, `allow_reduction` (required to persist a negative score), `submit_time` (`%Y-%m-%d %H:%M:%S%z`), `commit_time` (deprecated), multipart/form-data source files | `user_id`, `username`, `task`, `verdict`, `score`, `commit_time`, `submit_time` |
| GET    | `/api/<course_name>/score`                | get student's score                               | `task`, `username`, `user_id` (deprecated)                                | -                                                                                                                     | `user_id`, `username`, `task`, `score`                               |
| POST   | `/api/<course_name>/update_config`        | update course to sent `config`                    | \*config yaml file\* (see examples)                                       | -                                                                                                                     | -                                                                    |
| GET    | `/api/<course_name>/ping`                 | validate course-token without side effects        | -                                                                         | -                                                                                                                     | `course`, `ok`                                                       |
| GET    | `/api/<course_name>/is_admin`             | check whether RMS user is a course admin          | `rms_username` (query string, RMS/GitLab login)                           | -                                                                                                                     | `rms_username`, `is_admin`                                           |
| GET    | `/api/<course_name>/deadlines`            | machine-readable list of tasks with deadlines     | -                                                                         | -                                                                                                                     | `course`, `tasks` (list of `{task_name, group, deadline, score, is_bonus, is_large}`) |

The `/report` form accepts `OK` and `FAIL` verdicts. An omitted verdict defaults to `OK`.
An `OK` report without a score uses the task maximum. A `FAIL` report keeps the existing
score and grade and returns the existing task score, or zero when no score exists.

Accepted reports are stored with their verdict and submission and receipt times.
Successful reports save the task score together with the history row. Reports require an existing enrollment.

For version 1 reports, the server compares the verdict and the original score input on retries.
For `OK`, an integer such as `1` means one point, a multiplier such as `1.0` means the full task
score, and omitting `score` requests the default maximum. These three inputs are distinct.
Equivalent multipliers such as `0.5` and `0.50` match even if the maximum changes.
Older records without the original input still use the stored points for comparison.

To use version 1, send the form fields `contract_version=1` and `run_id`. The ID refers to a run
registered by the trusted provider adapter. Each push and rerun has its own identity.
A repeat of the same result for a run and task returns the original score and submission time.
Conflicting results return HTTP 409. Legacy forms omit both fields and create a row for each accepted report.
