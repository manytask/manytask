# Code map and contracts

## Web app

Implementation lives in `manytask/manytask/` and tests in `manytask/tests/`.

| Concern | Implementation | Tests in the component |
| --- | --- | --- |
| App factory, OAuth, and backend selection | `main.py`, `local_config.py`, `yandex_id.py` | `tests/test_main.py`, `tests/test_auth.py` |
| HTML routes, authorization, and browser behavior | `web.py`, `auth.py`, `utils/flask.py`, `templates/`, `static/` | `tests/test_web.py`, `tests/test_auth.py`, `tests/js/` |
| Course configuration and score API | `api.py`, `course.py`, `config.py`, `database.py` | `tests/test_api.py`, `tests/test_course.py`, `tests/test_db_api.py` |
| Namespace and course administration | `api.py`, `database.py`, `models.py` | `tests/test_namespace_api.py`, `tests/test_course_api.py` |
| Schema and migrations | `models.py`, `database.py`, `migrations/` | `tests/test_models.py`, `tests/test_database.py`, `tests/conftest.py` |
| Repository providers | `abstract.py`, `glab.py`, `sourcecraft.py`, `mock_rms.py` | `tests/test_abstract.py`, `tests/test_glab.py`, `tests/test_sourcecraft.py`, `tests/test_mock_rms.py` |

- Keep Manytask database IDs, RMS user IDs, RMS usernames, and authentication
  identities distinct. Reuse authorization helpers and verify the intended
  instance, namespace, and course roles at the normal API or web entry point.
- Keep the RMS interface, GitLab, SourceCraft, and the mock in sync. SourceCraft
  uses Yandex ID for authentication and has its own provider capabilities. Check
  the actual implementation and caller when changing an unsupported operation.
  For membership and provisioning, follow provider calls and database commits
  to verify failure handling and retries.
- The legacy score report uses form or multipart data. Read the producer before
  changing the contract. Score reduction is opt-in. Preserve deadline handling,
  completion flags separate from numeric scores, and manual grade overrides
  when changing persistence or scoreboard behavior.
- Reuse fixtures in `tests/helpers.py` and `tests/conftest.py`. The latter runs
  tests against PostgreSQL and exercises Alembic migrations.

## Checker and course template

Implementation lives in `checker/checker/` and tests in `checker/tests/`.

| Concern | Implementation | Tests in the component |
| --- | --- | --- |
| CLI, task discovery, and change detection | `__main__.py`, `course.py` | `tests/test_cli.py`, `tests/test_course.py` |
| Public and private exports | `exporter.py`, `configs/checker.py` | `tests/test_exporter.py`, `tests/test_export_destination.py` |
| Execution and configuration | `tester.py`, `pipeline.py`, `configs/manytask.py` | `tests/test_tester.py`, `tests/test_pipeline.py`, `tests/configs/` |
| Score reporting | `plugins/manytask.py`, `checker_reporter.py` | `tests/plugins/` |

- Compare the checker model in `checker/checker/configs/manytask.py` with
  `manytask/manytask/config.py` for course-format changes. Also check
  `common.example.yml`, `course-template/`, and affected docs or clients.
- `grade` reads configuration from its reference root. Explicit `--task`,
  `--group`, and `--all-tasks` suppress reports unless `--submit-score` is set.
  Test task selection with the same base-ref and editable patterns that CI uses.
- A folder can define a single task in `.task.yml` or several named tasks in
  `.tasks.yml`. Preserve shared-folder selection, folder-local `allow_change`,
  and publication when a shared folder contains both published and disabled tasks.
- Export classification applies ignore, public, private, then other. Public
  export copies ordinary “other” files too. Preserve private tests, reference
  solutions replaced by `.template` files, solution markers, and hidden config.
  A wildcard in `public_patterns` can override private classification.
  `.github/workflows/course-template.yml` validates the published template.

## MR reviewer

Implementation lives in `mr-reviewer/app/` and tests in `mr-reviewer/tests/`.

| Concern | Implementation | Tests in the component |
| --- | --- | --- |
| Polling and score comments | `worker/loop.py`, `worker/score.py`, `worker/score_pattern.py` | `tests/test_worker_loop.py`, `tests/test_worker_score.py`, `tests/test_worker_e2e.py` |
| Course config and comment state | `api/courses.py`, `models/course_config.py`, `storage/` | `tests/test_api_courses.py`, `tests/test_storage_course_store.py`, `tests/test_storage_processed_store.py` |
| Hosting and Manytask clients | `hosting/protocol.py`, `hosting/gitlab_adapter.py`, `hosting/factory.py`, `manytask/client.py` | `tests/test_hosting_gitlab_adapter.py`, `tests/test_worker_e2e.py` |
| Checklist execution and publication | `checklist/` | `tests/test_checklist_*.py` |

- The polling worker loads course registrations, finds open MRs for manual
  review tasks, runs checklists, then processes score comments. Verify timeouts
  and cancellation at the worker boundary. The hosting factory wires GitLab.
- Verify author administration before score reporting and ignore bot comments.
  Successful or terminal results are marked processed. Transient errors can
  remain retryable. Test ordered comments with different scores when changing
  retries so a late retry cannot silently replace a newer score.
- Keep registered course schema versions and comment retention in view when
  changing persistence. Tests use fakeredis, fake hosting, and mocked HTTP.
  For checklist subprocess changes, verify bounded output, credential
  redaction, and process cleanup on timeout and cancellation.
