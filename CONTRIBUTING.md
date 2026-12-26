# Contributing to manytask

First, thanks for taking the time to contribute! 😍  
It's highly welcomed, and it can help the project to develop and become more usefully and suitable for everyone. 

## How Can I Contribute?

We track our progress using GitHub Projects (https://github.com/orgs/manytask/projects/3). Choose any issue or create a new one, assign it to yourself, and file a PR.

## Setting up a development environment

See the [development guide](docs/05_development/01_local_development.md) for a complete walkthrough of setting up a local environment (Manytask + local GitLab in Docker), configuring OAuth, adding a course, and running the stack.

### Quick start

The fastest way to get a full stack — Manytask + a local GitLab in Docker — running locally is the bundled startup script. From the repository root, run:

```bash
cd manytask
./scripts/start_local_dev.sh
```

It starts the Docker containers, waits for GitLab to become ready, sets up the OAuth application, and wires the resulting credentials into `.env` (creating it from `.env.example` if needed). Once it finishes, Manytask is available at [http://localhost:8081/](http://localhost:8081/) and the local GitLab at [http://localhost:8929/](http://localhost:8929/). See the [development guide](docs/05_development/01_local_development.md) for details and troubleshooting.

### In short

* Dependencies are managed with [`uv`](https://docs.astral.sh/uv/). From `manytask/`, install them with `make install-deps`.
* The project targets **Python 3.12+**.
* Common tasks are wrapped in the [`Makefile`](manytask/Makefile): from `manytask/`, run `make dev` to run the stack, `make lint` to lint/format/type-check, `make test` to run the tests, and `make check` to run everything.
* Database migrations are managed with [Alembic](https://alembic.sqlalchemy.org/): from `manytask/`, use `make makemigrations msg="..."`, `make migrate rev=head`, and `make history`.

### Use the Manytask developer skill

The optional [`manytask-dev` skill](skills/manytask-dev/SKILL.md) helps coding
agents trace changes across components and choose the right tests. It uses the
[Agent Skills format](https://agentskills.io/specification). See the
[setup guide](docs/05_development/01_local_development.md#install-the-developer-skill)
for Codex, Claude Code, and GitHub Copilot.

## Git Commit Messages and PR description

This project uses light version of [conventional commits](https://www.conventionalcommits.org/en/v1.0.0/). 
tl;dr

* Use the present tense ("Add feature" not "Added feature")
* Use the imperative mood ("Move cursor to..." not "Moves cursor to...")
* Limit the first line to 72 characters or less
* Reference issues and pull requests in commit body
* Consider starting the commit message with an applicable tag:
    * `fix` - small bug fix
    * `docs` - docs changes 
    * `feat` - a new feature 
    * `chore` - changes that do not relate to a fix or feature and don't modify src or test files (for example updating dependencies) 
    * `refactor` - code refactor that neither fixes a bug nor adds a feature
    * `style` - changes that do not affect the meaning of the code
    * `perf` - changes that improve performance
    * `test` - including new or correcting previous tests
    * `ci` - continuous integration related

Good:
* `feat: create new api endpoint for student scores reporting`
* `perf: improve performance with lazy load implementation for images`
* `chore: update flask dependency to 2.1 version`

Bad:
* `some fixes`
* `oops`
* `fixed bug on landing page`
* `style changes and update`

Please, write the PR description following these guide and keep it updated as the PR evolves as we take this information as a final commit message when squash-merging into the main branch.

## Code review

Every commit goes through code review from one of the developers and we encourage you to review the pending PRs.

## Merging

To be merged, code should:
* Pass all checks
* Not have unresolved conversations
* Have at least one approval

We usually ask an author to merge their code so they can double-check that the commit message is up to date and describes the change well. Keep an eye on your PR and feel free to press the merge button when everything is ready.

## Python styleguide

All python code should follow [PEP8](https://www.python.org/dev/peps/pep-0008/) and be typed.

The code is formatted and linted with [`ruff`](https://docs.astral.sh/ruff/) (which also handles import sorting) and type checked with [`mypy`](https://mypy-lang.org/). [`pylint`](https://pylint.readthedocs.io/) is used for duplicate-code detection. From `manytask/`, run all of these at once with:

```bash
make lint
```

Before opening a PR, make sure the full check suite passes:

```bash
make check
```

## Release checklist

- [ ] Update `manytask/VERSION` and `checker/VERSION`.
- [ ] Update `CHANGELOG.md`.
- [ ] Change the checker version pinned in `course-template/base.docker` and `course-template/.releaser-ci.yml`.
