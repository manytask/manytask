# Prepare a Manytask course on SourceCraft

## Identify the course and repositories

Confirm the **SourceCraft-backed Manytask instance** and course slug, the
SourceCraft organization, private repository, public assignment repository,
student repository prefix, and branch names. Obtain the actual clone URLs and
registry path. Course name, repository slugs, and service connection name can
all differ. Here “public” means the assignment repository that students can
access, with visibility controlled in SourceCraft. Ask for unresolved values
that affect integration and continue local task preparation in parallel.

| File or setting | Use for a SourceCraft course |
| --- | --- |
| `.manytask.yml` | Use the registered `settings.course_name`. On the Advent-compatible schema, `settings.gitlab_base_url` is the SourceCraft web URL, `public_repo` is the organization-relative assignment slug, and `students_group` is the student repository prefix. Confirm these legacy field names against the deployed Manytask version. The SourceCraft RMS creates repositories named `<prefix>-<normalized-username>`. |
| `.manytask.yml` → `ui.task_url_template` | [Link tasks to student repositories](#link-tasks-to-student-repositories) using the exported layout. Use the assignment repository when the course explicitly targets public statements. Check the link with a real student account. |
| `.checker.yml` | Use the assignment Git clone URL (`https://git.sourcecraft.dev/<org>/<public-repo>.git` for SourceCraft HTTPS), actual export branch and template mode. Remove provider-specific push options inherited from GitLab. Add `last_commit_changes` and `skip_unchanged_tasks: allow_change` when grading changed solutions. The grader gets the trusted configuration from the private reference. |
| `.sourcecraft/ci.yaml` | Private verification, image build, export, config upload and shared grading. Use `MANYTASK_API_URL=https://<manytask-host>/api/<course-slug>` to derive `/update_config` and `/report`. |
| `.sourcecraft.public/ci.yaml` | Source of the small dispatcher installed by the release job as `.sourcecraft/ci.yaml` in the assignment repository. If requested, export a separate student-facing `AGENTS.md` that tutors with hints and debugging help. Use the Advent course as an example and install it after the export. |

Use the actual `course-template/` for the shared course structure and its two
SourceCraft CI files when available. If the checkout predates those files,
use a working SourceCraft course and the SourceCraft documentation for CI syntax.
If the Advent course is available, compare its two CI files, `.checker.yml`, `base.docker`,
`testenv.docker` and `private-guide.md` against the new course's settings. Replace
course-specific names and settings. Pin a compatible checker release in the
image and use the same release for local acceptance. Advent used 26.2.1, with
`checker grade --base-ref`, `skip_unchanged_tasks` and `run_pytest`.

## Link tasks to student repositories

For a task folder directly inside a group, set one template under the
top-level `ui` key in `.manytask.yml`. Keep any existing `ui.links`.

```yaml
ui:
  task_url_template: https://sourcecraft.dev/<org>/<prefix>-$USER_NAME/browse/$GROUP_NAME/$TASK_NAME?rev=<branch>
```

Fill in the SourceCraft organization, student repository prefix
(`settings.students_group`) and student branch. Leave `$USER_NAME`,
`$GROUP_NAME` and `$TASK_NAME` literal for Manytask. For SourceCraft, Manytask
normalizes the username for the repository slug and takes the group and task
names from `group` and `task` in `deadlines.schedule`. Use a quoted heredoc
when writing YAML from a shell so it preserves the dollar signs.

Choose the path after `/browse/` from the assignment export. Keep the
`?rev=<branch>` suffix in each case.

| Exported statement | Path in the template |
| --- | --- |
| `01_basics/01_sum/README.md` | `$GROUP_NAME/$TASK_NAME` |
| `01_basics/tasks/01_sum/README.md` | `$GROUP_NAME/tasks/$TASK_NAME` |
| `problems/01_basics/01_sum.md` | `problems/$GROUP_NAME/$TASK_NAME.md` |

For links to public statements, replace `<prefix>-$USER_NAME` with the
assignment slug and use its branch. When migrating an existing course,
review each task's `url` before removing it. Manytask uses an explicit
`url` as written, without substituting template variables. Keep it for
intentional exceptions such as several tasks sharing one folder.

## Configure the service connection, registry and course secret

1. In the private project, open **Repository settings → Service connections**.
   Select or create a connection for the intended Yandex Cloud folder and
   service account. Copy the account ID from **Yandex Cloud settings** and
   `service_connection` plus `scope` from **CI/CD service connection usage**.
   Use the generated scope and check that the connection covers the workflow
   refs. A repository connection can use `scope: repo` while the service
   account has access to other repositories. Its IAM role bindings determine
   that access.
   Declare it in `tokens:` and pass its `id_token` and `service_account_id` as
   `ID_TOKEN` and `YC_SA_ID` to `cr.yandex/sourcecraft/yc-iam:latest`. Read the
   IAM token from the cube's `outputs.IAM_TOKEN` in private jobs that need Git
   access. [Service connection setup](https://sourcecraft.dev/portal/docs/en/sourcecraft/operations/service-connections)
2. In **Yandex Identity Hub → the organization that owns the SourceCraft
   repositories → Access bindings (Права доступа) → Service accounts**, look up
   that exact ID. In **Security Deck → Access Analyzer**, check both the role
   and its resource. A folder-scoped `src.repositories.*` binding does not
   establish access to a SourceCraft repository. Check effective assignments
   on the target repository and inherited project or organization roles. The
   account needs read access to student repositories and read/write access to
   the assignment export branch. Use `src.repositories.developer` for a normal
   export branch and check protected-branch permissions separately. For an
   authorized organization-wide grant, select the organization as the resource
   in **Assign roles** and verify the binding there. It applies across the
   organization's repositories. [Inspect access bindings](https://yandex.cloud/ru/docs/organization/operations/view-subject-access-bindings) · [Assign a role](https://yandex.cloud/en/docs/iam/operations/sa/assign-role-for-sa) · [SourceCraft roles](https://sourcecraft.dev/portal/docs/ru/sourcecraft/security/)
3. In the organization open **Home → Registries → Docker registry → Connect
   repository**, then select the private repo. Check **Repository settings →
   Registries**. The build jobs need a worker with Docker and access to
   `pkg.sourcecraft.tech/cr/<org>/<registry-id>/<image>:<tag>`. Log in to
   `pkg.sourcecraft.tech` as `iam` with the predefined `SOURCECRAFT_TOKEN` via
   `--password-stdin`. For private task images, use `image.name` as a literal
   registry reference with `username: iam` and `password: ${{ env.SOURCECRAFT_TOKEN }}`.
   SourceCraft rejected YAML aliases in that field during Advent setup. Keep
   literal image names and the build/push variables in sync. [Connect a registry](https://sourcecraft.dev/portal/docs/ru/sourcecraft/operations/connect-registry) · [Worker types](https://sourcecraft.dev/portal/docs/ru/sourcecraft/concepts/workers)
4. Copy the existing **Manytask → Edit course → Course Token** into **private
   repository → Repository settings → Secrets** as `MANYTASK_TOKEN`. The private
   release job reads it for `/update_config`. Keep the token in the release job
   and, if enabled, isolated score reporting. The student dispatcher needs no
   course secret, IAM token or access to the private image. [SourceCraft secrets](https://sourcecraft.dev/portal/docs/ru/sourcecraft/operations/secrets)

## Route push events

For an automatic release, explicitly select the release workflow and the
private default branch. For example, with `main` as the default:

```yaml
on:
  push:
    - workflows: release
      filter:
        branches: [main]
```

SourceCraft defaults to push for all workflows when no triggers are declared.
Keep shared `grade` and any manual diagnostics out of the private push workflow
list. The exported dispatcher handles student pushes and supplies the grade
inputs. [SourceCraft triggers](https://sourcecraft.dev/portal/docs/ru/sourcecraft/ci-cd-ref/on)

## Build and publish from trusted course revisions

- **Tooling image.** Build from `base.docker` with the pinned checker and course
  tools installed in a virtual environment on `PATH`. Verify the tools and run
  `checker validate`, `checker check . .` and the reference solution's test suite
  with reporting disabled. A manual build-only workflow is useful for
  bootstrapping a registry whose images do not yet exist.
- **Private grading image.** Use a multi-stage `testenv.docker`. In the first
  stage copy the teacher checkout and run `checker export-private /build /opt/course`.
  In the final stage copy only `/opt/course` from that stage. Check the build
  context exclusions and the resulting image for course secrets, Git metadata,
  or unintended files. Keep this image restricted to private grading because
  the reference includes hidden tests and teacher-only files. With Advent's
  checker 26.2.1 and `templates: search`, the private export contained stubs
  for the 14 templated tasks alongside the private tests. Grade against the
  prepared reference with native checker plugins so each submission can reuse
  the prebuilt tools and reference. Use a distinct grade tag and record the
  source revision on both images. Test the final image offline with a solved
  student fixture as the first argument and `/opt/course` as the second.
- **Assignment export.** After verification and image publication, clone the
  configured destination branch into a temporary directory, run `checker export`
  there, and install the dispatcher **after** export, which clears the destination
  except `.git`. Keep the private `.sourcecraft` and the dispatcher source folder
  out of checker export. Remove an inherited `.gitlab-ci.yml` from a SourceCraft-only
  assignment export. Commit and push only if the export changed. Authenticate Git
  over HTTPS with the short-lived IAM token as password for username `git` and
  pass credentials through a temporary host-scoped header or helper. Keep the
  remote URL credential-free and disable Git and shell tracing.
- **Manytask config.** After the assignment export, send `.manytask.yml` as YAML
  to `/update_config` with `Authorization: Bearer` and the course token. Check
  that the updated course and task links appear in Manytask. Export uses the
  calendar and time zone in `.manytask.yml`. Checker 26.2.1 can exclude unopened
  task directories from both exports. Arrange a release after opening time and
  rebuild the grading image if it lacks the newly open tasks. If only publication
  or config upload failed, retry the relevant manual workflow. Compare against
  the actual course config when documenting dates.

## Dispatch and grade student submissions

- Export a student workflow triggered by pushes. Its first cube sets
  `WORKFLOW_VALUES` in `$SOURCECRAFT_ENV` as JSON entries `{name, value}` for
  `CLONE_URL` (`SOURCECRAFT_REPO_URL`), `REF_NAME` (`SOURCECRAFT_COMMIT_REF_NAME`),
  `COMMIT_SHA` (`SOURCECRAFT_COMMIT_SHA`), and `BASE_SHA` (`SOURCECRAFT_BASE_SHA`).
  The next cube uses `cr.yandex/sourcecraft/cubes/shared-workflows:latest`, with
  `ORG_SLUG`, `REPO_SLUG`, `WORKFLOW_NAME`, `TASK_NAME` and `CUBE_NAME` pointing at
  the private grade cube, and `ARTIFACT_LOCAL_PATH: output.txt` to retrieve its
  student-facing log. The private workflow declares matching inputs and
  `settings.shared: true`. Check that the publisher of the private CI definition
  has rights to enable shared workflows. A workflow published with a time-limited
  PAT can become unavailable at token expiry. [Shared workflows](https://sourcecraft.dev/portal/docs/ru/sourcecraft/concepts/public-workflows)
- In the private workflow derive the student identity from trusted SourceCraft
  caller metadata. Compare it to the repository URL using the same username
  normalization as the deployed Manytask RMS. In Advent this was
  `SOURCECRAFT_CALLER_NAME` and `<prefix>-<normalized-username>`. Canonicalize
  the expected HTTPS `git@` form, skip pushes from the assignment template, and
  reject any other host, organization or student's repo before Git authentication.
  Validate the branch and full SHAs. Fetch the named branch with enough history,
  confirm the submitted commit belongs to it, and check out that specific SHA.
  Run `checker grade --base-ref "$BASE_SHA" "$student_checkout" /opt/course`.
  Check first pushes, multi-commit pushes and updates from public. Checker
  26.2.1 falls back to `HEAD~1` when a base is missing or all zeros, and skips
  untouched stubs when `skip_unchanged_tasks` is configured.
- The sample workflow returns results in CI. To post scores to Manytask, configure
  a single `report_score_manytask` step in the trusted report pipeline, in a grading
  environment that isolates reporting from student code. Pass the verified
  username, task name, full `/report` URL, private token and a timezone-aware submission time with
  `check_deadline: true`. For pass/fail tasks, `score: null` lets Manytask use the
  configured task maximum before applying deadline rules. For partial-credit
  tasks, pass the score or fraction produced by the configured scoring pipeline.
  Decide where the time comes from. Advent captured UTC at grade start, so queue
  delay can affect a submission around a deadline. Use a trusted event timestamp
  if deadline policy requires push time. Verify the posted score in Manytask.
- Keep Git credentials scoped to checkout and reporting credentials out of the
  student test environment. Use the checker's filtered subprocess environment and
  isolate student execution from the reporting process and sensitive files. Verify
  this boundary on the intended runner before grading untrusted code. Publish
  only student-facing output in `output.txt`.

## Verify in order

1. **Local export.** Give `checker export` and `checker export-private` separate
   disposable directories outside the source checkout. A prior export inside the
   source can be discovered as duplicate task definitions. Apply the same
   dispatcher overlay as release.
   For example, from a SourceCraft-only private clone with checker on `PATH`:

   ```bash
   preview=$(mktemp -d)
   checker export . "$preview"
   rm -f "$preview/.gitlab-ci.yml"
   mkdir -p "$preview/.sourcecraft"
   cp .sourcecraft.public/ci.yaml "$preview/.sourcecraft/ci.yaml"
   ```

   Render each exported task's link with a sample normalized username and
   the scheduled group and task names. Check the repository slug, branch
   and target folder or file against the export. Flag unexpected per-task
   `url` overrides and verify intentional exceptions separately.

   Inspect the actual assignment tree for statements, stubs, fixtures, public
   tests and local instructions. Compare task modules with their `.template`
   files and check ordinary helper modules for embedded solutions. Advent caught
   a helper that duplicated solved operations; the integrated task tests now
   inject test operations. Check that the export contains neither hidden tests
   nor private CI. Use `checker grade --all-tasks "$solved_student" "$reference"`
   with reporting disabled to exercise the exported grading reference. Prepare
   `solved_student` from the assignment export and known working solutions. Use
   `--dry-run` to check wiring and a real local run to execute the tests.
2. **Private CI and authorization.** In the repository's **CI/CD** run list,
   find the expected commit and workflow. An `Active` configuration card
   only confirms that SourceCraft has a CI definition. Verify the build's
   image revision and the subsequent image pull. A failure before a private
   task starts points to its image reference, registry attachment or pull
   authorization.
   If IAM exchange fails with 401 `No matching federated credentials`, check the
   generated connection scope, service-account ID, federation and allowed refs.
   For a 403 at `git clone`, use the template's `diagnose-auth` workflow if
   available. Check `git ls-remote` against the exact assignment HTTPS URL
   using the same IAM token and credential setup as deploy. A developer's
   SSH clone only checks the repository path and their own access. Use
   `GET https://api.sourcecraft.tech/user` with that IAM token if the CI identity
   is unclear. Check that the expected branch exists once the repository is
   readable. Log needed IDs and status codes only. Verify write access with
   the next authorized export push. [Run a workflow manually](https://sourcecraft.dev/portal/docs/ru/sourcecraft/operations/run-workflow-manually)
3. **Published assignment and course.** Verify that the expected assignment
   revision includes the dispatcher and released tasks, and that Manytask shows
   the applied configuration. Onboarding should cover **My Repo**, the invitation
   under [SourceCraft organizations](https://sourcecraft.dev/me/organizations),
   adding the assignment repo as `upstream`, and merging updates. If the first
   merge reports unrelated histories, verify the upstream URL and use
   `--allow-unrelated-histories` only for that initial merge when necessary.
4. **Student acceptance.** With an authorized test student on an open task,
   enroll, accept the organization invitation if required, open the personal
   repository and task link. Commit only files allowed by `allow_change` when
   pushing a known solution to that test student's repository. Verify the private grade
   was invoked for that commit and the student can download `output.txt` in **CI/CD**.
   If reporting is enabled, verify the expected task score in Manytask. Also check that an upstream
   sync of unchanged stubs awards no score. Use an open test course if production
   tasks have yet to open. Report each verified stage and any live checks still
   pending. Local work alone stops after the local checks.
