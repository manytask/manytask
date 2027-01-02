---
name: manytask-dev
description: Develop and verify changes in the Manytask monorepo. Use for the Flask app and REST API, checker CLI and course export, MR reviewer, course template, Diplodoc documentation, or local development and test failures. Course provisioning and live course administration have separate workflows.
---

# Manytask development

Find the Manytask checkout from the current workspace. Its root contains
`manytask/pyproject.toml`, `checker/pyproject.toml`, and
`mr-reviewer/pyproject.toml`. Read applicable `AGENTS.md` files and root
`CONTRIBUTING.md`. Inspect the current worktree and run development commands
from the affected component directory.

- Use the [code map](references/code-map.md) to find implementation, existing
  tests, and consumers of a contract.
- Use [development and verification](references/development.md) to provision
  the component environment, run checks, generate migrations, or inspect a
  course export.

Interpret paths in the references relative to the Manytask checkout unless
they specify a component. An installed copy of this skill may live outside
the checkout. Verify paths, flags, and support against the checkout's source,
Makefiles, and CI before acting on a reference.

## Trace the change

1. Follow the normal entry point from caller to storage or provider. For a
   change to course configuration, score reporting, or reviewer behavior,
   read the producing and consuming code and preserve existing payloads and
   defaults where compatible.
2. Extend existing fixtures for regressions. Use synthetic data for identity,
   access, scoring, and retries. Changes to `manytask/manytask/models.py` require
   an Alembic migration.
3. Run lint and tests for each affected Python component. Include JavaScript
   checks for web changes, a disposable export for publication rules, and the
   Diplodoc build for documentation edits. Inspect the resulting diff and report
   the checks that completed and any remaining blockers.

For read-only reviews, use check-only tools because `make lint` formats and
autofixes files. For roadmap reviews, verify issue acceptance criteria against
current code, regression tests, and merged history. Record deployment checks
separately from local results.

When asked to commit, follow `CONTRIBUTING.md`. Use a conventional imperative
subject of at most 72 characters and a prose paragraph explaining the behavior
before the change, the problem, and the resulting behavior. Include compatibility
defaults and deferred behavior when they change what users can rely on.
