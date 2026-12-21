---
name: manytask-private-repo
description: Populate a Manytask private repository (private repo) in a local folder using course-template as a reference. Use for requests such as "populate the XXX folder with the Manytask private repo with a Python hello world task"; prepare tasks, checker configuration, Docker and CI, including GitLab or SourceCraft CI and manual access setup.
---

# Populate a Manytask private repository

Work in an existing local clone of the private course repository. Confirm where
the private, assignment and student repositories live and which RMS the Manytask
instance uses. Both routes share the course content and local export checks.

- **SourceCraft** uses the [SourceCraft course setup](references/sourcecraft.md)
  for integration inputs, service connections, image publication, dispatch and
  private grading. Read it before choosing CI files or asking for credentials.
- **GitLab** uses the questions and manual CI settings below and the
  [GitLab setup guide](references/usage.md).

## Recognize the request

"Private repository" or "private repo" is the standard Manytask name for the
course repository containing configuration, reference solutions and hidden tests.
A request such as "populate the XXX folder with the Manytask private repo with
a Python hello world task" belongs to this skill, without requiring the user
to say "teacher repository" or name the skill explicitly.

Given a local clone path, language and task requirements, prepare the local
course content using `course-template`. Missing integration URLs or credentials
can remain pending while local preparation proceeds.

## Inputs

Obtain the private repository URL supplied by the user, the local clone path,
course content or chosen language, and the path to a Manytask checkout containing
`course-template/`. Never infer the target repository from the template or a
previous example; the user fills in `<PRIVATE_REPOSITORY_URL>` in the guide.

Full integration needs the Manytask URL, course name, assignment and student
repository locations, default branches, and the intended runner and image path.
For SourceCraft, confirm the organization and student repository prefix. For
GitLab, confirm the assignment/student GitLab and students group. Continue
local task preparation with missing integration settings recorded as pending.

## Ask for missing settings with suggestions

Before configuring integration, **ask the user about missing or conflicting
settings**. Do not merely leave placeholders without asking. Reuse information
already supplied in the conversation or existing course files; do not ask again
for known values. Treat values copied from `course-template` as examples, not
confirmed settings for this course.

Use the available question/input tool with suggested options and custom input;
otherwise ask a concise numbered set in chat. Ask up to three related questions
per round. Give concrete proposed values from the known context and an option
to decide later. Suggestions are not answers: do not select them silently.

For SourceCraft, use the inputs in the [SourceCraft guide](references/sourcecraft.md#identify-the-course-and-repositories).
For GitLab, cover these settings when they are unresolved:

| Ask about | Suggested answers to offer |
| --- | --- |
| Public assignment repository URL | A public-repo URL already present in course configuration; `https://gitlab.manytask.org/<COURSE_GROUP>/public` with the user's group filled in when known; a custom URL; decide later. Ask for the repository URL, not access to student projects |
| Course identity and API base URL | The known deployment plus confirmed course slug, such as `https://app.manytask.org/api/<COURSE_NAME>`; an existing custom Manytask deployment; decide later. Ask for the course slug if unknown; do not derive it from the generic folder name `private` |
| Students group and default branch | A sibling `<COURSE_GROUP>/students` on the public repository's GitLab; a custom group. Suggest the existing configured branch or `main` for an empty repository |
| Registry host and image namespace/path | Reuse an existing confirmed image path. Otherwise suggest the GitLab Container Registry attached to the public assignment repository (the usual setup), with its project path as the image namespace; any other Docker-compatible registry; decide later. Confirm the actual host and path rather than assuming them from the private repository |
| Runner and image-pull access | A runner that supports rootless BuildKit; an existing course-specific build runner; not configured yet. Ask whether student jobs already have registry pull access before proposing another credential |
| Scope and course-specific requirements | Local preparation only; also configure integration. For unspecified task behavior, scores or deadlines that matter, offer explicit defaults rather than inventing requirements |

Record the chosen URLs and paths, their corresponding configuration fields,
and anything the user deferred. A **course API base URL** is
`<MANYTASK_BASE_URL>/api/<COURSE_NAME>`; derive `/update_config` and `/report`
from it. Distinguish that base from the site URL and a complete endpoint, and
avoid duplicating the scheme or `/api/<COURSE_NAME>` in the current template's
`MANYTASK_URL`/`MANYTASK_API` settings. See the
[questionnaire examples](references/usage.md#questions-and-suggested-answers).

Ask early while continuing independent local task preparation. Await an answer
before applying dependent integration settings. If the user defers a setting,
keep it visibly unresolved and report the limited readiness. Ask how credentials
will be supplied, never for secret values in the questionnaire.

For GitLab integration, distinguish the GitLab hosting the private repository (for example gitlab.com), the assignment/student
GitLab (RMS), the container registry, and Manytask. Any Docker-compatible registry
can be used; normally suggest the GitLab Container Registry attached to the
public assignment repository. Never infer its host or credentials from the source
repository. Do not switch the entire
Manytask instance's RMS to accommodate a private repository on another host.

## Populate the local clone

1. Read applicable AGENTS.md files. Check `git status`, the current branch and
   remotes without exposing credentials. An empty clone may have no HEAD yet;
   this is normal. Preserve `.git`, origin, existing files and the user's changes.
   Do not reinitialize the clone, replace origin or force-push.
2. **Read the actual `course-template/` example in Manytask.** Inspect
   `.checker.yml`, `.manytask.yml`, `base.docker`, `testenv.docker`, the language
   config and a sample task in the selected language. For GitLab, read
   `.gitlab-ci.yml` and `.releaser-ci.yml`. For SourceCraft, use the file map and
   CI contracts in its guide. Locate the template in the Manytask checkout or
   ask for its location if unavailable.
3. For a new course, copy the required shared files and selected language profiles
   from the example, then adapt them. Do not copy another repository's `.git`,
   `deploy.sh`, local settings, caches or unnecessary language profiles. For an
   existing course, use the template as a reference rather than replacing working
   files wholesale.
4. Prepare task statements, reference solutions, student `.template` stubs, and
   public/private tests; register tasks in the `.manytask.yml` schedule. Use
   one task config per folder. A `.task.yml` names a single task after the
   folder. A `.tasks.yml` names one or more tasks and, in Checker 26.2.1, uses
   `parameters.allow_change` to overlay only the listed student files onto the
   private reference. Use this form when even a single-file submission should
   run against trusted fixtures. Align the compiler, tests, deadlines and scores.
5. Adapt `.checker.yml` (export, tests and score reporting), `.manytask.yml`
   (RMS, paths, schedule and UI), Dockerfiles and the selected provider's CI.
   Set `ui.task_url_template` once in `.manytask.yml` for tasks that share a
   layout. A task's `url` overrides the template. Omit it for regular tasks
   and preserve intentional exceptions. For SourceCraft, default to the
   [student task folder](references/sourcecraft.md#link-tasks-to-student-repositories)
   unless the course specifies another destination. Verify the rendered links
   against the assignment export.
   Use small examples to check ambiguity in statements and known wrong solutions to
   check that tests catch the intended mistakes. For multi-task projects, test
   tasks individually with controlled dependencies and run the integrated flow
   with the reference solutions. In `.manytask.yml`, put each task's fields on
   separate lines and check the total points, any grade thresholds, and the
   deadline time zone. Derive student-facing dates, scores and late-credit
   rules from that file.
6. For a course based on supplied material, include the requested context and
   citations in the task statements. Exclude private-only source material (such
   as `input/`) from the assignment export. If grading does not use it, exclude
   it from the private export and Docker build context too. Check the actual
   export trees. Add a dedicated README section on updating from `upstream`
   when the course uses that workflow. Say to pull those changes when the
   instructors update the tasks.

For C++ courses, start with the pinned Checker's built-in plugins. A working
example is `manytask-courses/cpp/private-cpp`: read its `.checker.yml`,
`bin-pow/.task.yml`, CMake target and Catch2 test together. Use a matching
build type for the two plugins (for example, `Release` uses `build-release/`).
Build the test target directly when it links the submission. For stdin/stdout
tasks with a reusable Catch2 harness, configure and build the harness in the
grading image if it is independent of student code. At grading time, use
`cpp_build` for the submitted program's Ninja target and `cpp_run_tests` for
the prebuilt Catch2 test that compares output against trusted fixtures. With
`.tasks.yml` and `allow_change`, run both plugins in the task directory under
`global.temp_dir`. That directory already contains the submitted files overlaid
on the private reference. Add `copy_files` only if the build needs staging
beyond that overlay. Reserve custom scripts for behavior the
plugins do not cover. Grade a solution-only submission and a known wrong one
against the private export.

The example is a reference, not a requirement to copy every limitation. In
particular, do not apply course-specific Lean fixes from another session to
unrelated courses. Never use `public_patterns: ["*"]`: public rules override
private rules and would expose hidden tests.

## Prepare manual GitLab CI settings

Read the guide's [variable setup](references/usage.md#add-the-variables-in-gitlab)
before preparing the user's CI handoff. Explain both where each value comes from
and where to save it; listing variable names alone is insufficient:

- **`DOCKER_AUTH_CONFIG`**: follow the [registry credential procedure](references/usage.md#registry-credentials-docker_auth_config).
  Obtain credentials from the chosen registry provider, usually the public
  assignment project's GitLab Container Registry. The user runs `docker login` against
  that remote registry and retrieves the matching `auths` entry from the Docker
  client's local `config.json`. See the guide for config paths and credential
  helper handling. Save single-line JSON as type **Variable**, not File. Release
  jobs need pull/push access to the chosen image namespace. Before adding a student
  variable, check whether its runner can already pull through GitLab-integrated
  `CI_JOB_TOKEN` access, inherited/runner credentials, or public registry access.
  For same-instance job-token access, the triggering user needs at least Reporter
  access to the image project, which must allow the student project/group;
  being in the same group alone is insufficient. Only if existing pull access
  is unavailable, supply separate pull-only credentials to student CI
  (`read_registry` for GitLab; the provider's equivalent elsewhere).
  The `auths` key must match the actual registry's exact `host[:port]`. Do not
  copy unrelated registry credentials into CI.
- **`GITLAB_API_TOKEN`**: follow the [export credential procedure](references/usage.md#export-credentials-gitlab_api_token).
  Create a project access token for the **public assignment repository** with
  `write_repository`, Maintainer access and permission to push to its export
  branch, then save it in the private project's variables. It needs no
  access to student projects or the students group. If a personal token is
  necessary, use a dedicated account restricted to the public repository;
  personal tokens inherit the account's repository access. Do not give the
  export token to students.
- **`MANYTASK_TOKEN`**: follow the [course credential procedure](references/usage.md#course-credentials-manytask_token).
  Use the existing **Edit course → Course Token** value from Manytask, obtained
  by a course administrator. It is neither a GitLab token nor the registration
  secret. Save it in the private project for deployment; verify its
  presence in the students group if score reporting is enabled.

These secrets are not required to populate the local clone. Do not demand a PAT
with `api` scope or a namespace ID merely to edit files. Accept secrets through
environment variables or leave entry in the GitLab UI to the user; do not read
secret files, print values or write them into course files. Check variable names,
type, environment scope and Protected settings without exposing values. Explain
Masked/Hidden and disabled expansion; Protected variables are unavailable on
unprotected refs. Distinguish manually supplied secrets from GitLab's predefined
variables and the [other pipeline values](references/usage.md#other-pipeline-values).

The private project's CI configuration path must be **`.releaser-ci.yml`**.
The `.gitlab-ci.yml` file grades student submissions and is exported to public.
Explain the manual path setting: otherwise the first push may run the wrong
pipeline. Before an authorized push, check CI settings; use `[skip ci]` in the
authorized commit if pipeline execution is not yet intended.

Check that the GitLab release runner supports rootless BuildKit and allows user
namespaces inside the job container. For a registry outside the source project's default,
override `REGISTRY`, `BASE_IMAGE` and the release `TESTENV_IMAGE` in the existing
top-level `variables:` block of the private repository's `.releaser-ci.yml`;
changing `REGISTRY` alone leaves the template's build paths pointing at
`CI_REGISTRY_IMAGE`. Set the full published testenv image URL in the top-level
`variables:` block of `.gitlab-ci.yml` in the same private clone before it is
exported for students. These paths are non-secret YAML configuration;
credentials belong in CI/CD variables. Do not modify predefined `CI_REGISTRY_*`.
GitLab's predefined `CI_REGISTRY_USER`/`CI_REGISTRY_PASSWORD` do not authenticate
to an unrelated GitLab registry. Test image pull under an actual student's job
permissions; add read-only student registry credentials only when needed.

Account for network access: a cloud runner's `localhost` does not reach a local
Manytask instance. Do not expose local services automatically. Anyone able to
pull an image containing `/opt/course` can read it; a private project alone does
not isolate hidden tests. See the guide for details.

## Verify and report

Inspect the diff and executable bits, run `checker validate`, and test reference
solutions in the course environment with score reporting disabled. Export into
a disposable directory and check that student stubs replace reference solutions
and no hidden tests or secrets reach the assignment repository. Export can clear
the destination except `.git`. Read `--help` for the installed checker version
before choosing commands.

The result is prepared files in the local clone plus a list of manual settings.
For SourceCraft, apply the [verification sequence](references/sourcecraft.md#verify-in-order)
within the authorized scope. Commit, push, hosting settings changes and deployment
require authorization within the user's request. After an authorized push,
verify the remote branch SHA. Distinguish local preparation,
checker success and pipeline startup from a course actually delivered to Manytask.
Report the prepared files/tasks, example source, completed checks and remaining
settings or tokens the user must provide manually.
