# Development and verification

Run commands in the component being checked. Each Python component has its
own `.venv`, dependency lock, Makefile, and test settings. Read the current
Makefile and `.github/workflows/test.yml` for the relevant component.

## Set up the environment

Use the component's `make install-deps` to provision its environment. With uv
already installed, the locked commands used by CI are:

| Working directory | Commands |
| --- | --- |
| `manytask/` | `uv sync --locked --all-extras` then `uv pip install -e ../checker` |
| `checker/` | `uv sync --locked --extra dev` |
| `mr-reviewer/` | `uv sync --locked` |

Use `.venv/bin/python` for direct test commands. CI uses Python 3.14 and
Node 24 for web JavaScript tests. Check `pyproject.toml` for local Python
requirements. The editable checker in the web environment exercises the
checker in the same checkout.

## Run the checks

Run `make lint` in each affected Python component. It formats and autofixes
with Ruff, then applies mypy. Component line lengths and mypy scopes differ.

On Linux with a reachable Docker daemon, the Make targets used by CI are:

| Working directory | Commands |
| --- | --- |
| `manytask/` | `make copy-common-config` then `make run-manytask-tests` |
| `checker/` | `make copy-common-config` then `make run-checker-tests` |
| `mr-reviewer/` | `make run-mr-reviewer-tests` |

Web and checker CI use four pytest workers. Checker CI sets `PYTHONPATH=.`
and uses `-c /dev/null --rootdir=. --import-mode=importlib --skip-firejail`.
Keep those flags when reproducing CI. The Makefiles set
`TESTCONTAINERS_RYUK_DISABLED=true` by default. The web target runs
`make run-js-tests` before pytest. Use that target separately if invoking
pytest directly or focusing on templates or static files.

For a macOS workstation using Colima, ensure uv and Colima are on `PATH`
(`"$HOME/.local/bin"` and `/opt/homebrew/bin` are common locations). Before
running Docker-dependent tests, use the socket for the active Colima profile:

```bash
colima status || colima start
export DOCKER_HOST="unix://${HOME}/.colima/default/docker.sock"
export TESTCONTAINERS_RYUK_DISABLED=true
```

In the respective components, run the serial test commands below. The copy
target overwrites the local generated config. Preserve any customized
`.manytask.yml` or `.checker.yml` before using it.

```bash
# manytask/
make copy-common-config
make run-js-tests
.venv/bin/python -m pytest --cov-report term-missing --cov=manytask tests/

# checker/
make copy-common-config
.venv/bin/python -m pytest --cov-report term-missing --cov=checker --skip-firejail tests/

# mr-reviewer/ (Docker independent)
.venv/bin/python -m pytest
```

For a focused Python run, retain the component environment. Web pytest config
adds `tests/` by default. Use `-o addopts=` with explicit pytest flags and a
file or node ID to narrow web tests. The reviewer defaults enforce 90% coverage.
Use `--no-cov` for a focused reviewer run and the default options for the full
suite. Checker runs with `--skip-firejail` leave firejail behavior unverified.

## Migrations and local stack

From `manytask/`, with the intended local database running:

```bash
make makemigrations msg="describe the schema change"
make migrate rev=head
make history
```

Review the upgrade, downgrade, and data assumptions in
`manytask/manytask/migrations/versions/`. Check downgrade with
`make downgrade rev=-1` on a disposable database when relevant.
Alembic prefers `DATABASE_URL_EXTERNAL` over `DATABASE_URL`. Check variable
presence and connection behavior without printing credentials.

Use `docs/05_development/01_local_development.md` and
`manytask/scripts/start_local_dev.sh` for the full local stack. The Compose file
is `manytask/compose/docker-compose.development.yml`. Preserve the two GitLab
address roles in OAuth changes: `GITLAB_OAUTH_URL` is browser-facing (typically
`http://localhost:8929`), and `GITLAB_URL` is for the app container (typically
`http://gitlab:8929`). Local component tests do not require the full stack.

## Check a public course export

Use a fresh destination outside the source tree. `checker export` clears
existing destination contents except `.git` and only commits or pushes when
`--commit` is given. From `checker/` with dependencies installed:

```bash
export_dir="$(mktemp -d)"
.venv/bin/checker export ../course-template "$export_dir" --dry-run --verbose-copy
.venv/bin/checker export ../course-template "$export_dir"
find "$export_dir" -type f | sort
```

Check that published tasks have student stubs, expected public tests, and needed
configuration. Check that private tests, reference implementations and release
credentials stay out of the result. Select exporter and destination tests for
rules affecting template substitutions, unpublished tasks, or cleanup.

## Build documentation

From `docs/`, run `make docs`. It uses npm and Diplodoc's `yfm` CLI, and
writes outside the input tree to `build/docs/`. Check the version in the Makefile
and `.github/workflows/docs.yml` (both use 5.64.0). Add new pages to
`docs/toc.yaml` and inspect edited links and anchors in the generated output.
Read `docs/README.md` for the published documentation layout.
