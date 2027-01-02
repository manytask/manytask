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

Version 1 reports add the form fields `contract_version=1` and `run_id`. The ID refers to a run
registered by the trusted provider adapter. Each push and rerun has its own identity.
A repeat of the same result for a run and task returns the original score and submission time.
Conflicting results return HTTP 409. Legacy forms omit both fields and create a row for each accepted report.

An optional private S3-compatible snapshot archive uses `MANYTASK_SUBMISSION_ARCHIVE_BUCKET` and an
optional HTTPS `MANYTASK_SUBMISSION_ARCHIVE_ENDPOINT`. Use a private bucket with public access blocked
and use the AWS SDK credential chain for the app's restricted read/write identity.
Each push has its own archive state. The app verifies stored bytes against the SHA-256 digest
before marking a snapshot ready. Missing revisions, oversized snapshots and unverified uploads
remain visible to operators for retry.

For GitLab push ingestion, register a Push Hook for the pilot course at
`POST /api/<course_name>/submissions/gitlab/push`. Configure its secret as
`MANYTASK_GITLAB_SUBMISSION_WEBHOOK_TOKEN` and provide a read-only repository credential through
`MANYTASK_GITLAB_SUBMISSION_READ_TOKEN` on the Manytask server.
The server resolves the project and enrollment, saves the GitLab event ID and push range,
and fetches the exact commit into a temporary bare repository for archiving.
Replaying the GitLab event retries an incomplete archive.
