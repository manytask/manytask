# Submit your first assignment

## Get your personal repository

Sign in to Manytask and SourceCraft with the same Yandex ID. Open your course in
Manytask, choose **My Repo**, and accept the invitation to the course organization
if prompted. In SourceCraft choose **Clone** and copy your personal repository's
SSH or HTTPS URL.

```sh
git clone <personal-clone-url> course
cd course
```

`origin` now points to your personal repository. The course assignment repository
publishes new tasks and starter files. Copy its clone URL from your course page
or the `export.destination` field in [the checker configuration](.checker.yml).
If `git remote -v` has no `upstream` entry yet, add one:

```sh
git remote add upstream <assignment-clone-url>
```

## Get new or updated tasks

Commit work you want to keep, then fetch the assignments and merge them into
your working branch. Use the branch named by `export.default_branch` in the
checker configuration (the template uses `main`).

```sh
git fetch upstream
git merge upstream/main
```

If Git reports unrelated histories on the first update, check
`git remote get-url upstream` against the course URL first. Once you have
confirmed the repository, run `git merge --allow-unrelated-histories upstream/main`.
If Git reports conflicts, use `git status` to find the affected files and keep
your solution edits when resolving them. `git merge --abort` cancels a merge
in progress.

## Check and submit a solution

Open an available task in Manytask and read its assignment in your repository.
Edit the solution file named in the instructions. Run the public test command
from the task's README. For example, in the template's Python group, use an
environment with pytest and run this from the repository root:

```sh
python -m pytest -q python/add/test_public.py
```

Commit the file you changed and push your working branch to your personal
repository. For the Python example:

```sh
git add python/add/add.py
git commit -m "Solve add"
git push origin HEAD
```

In your personal SourceCraft repository, open **Automations → CI/CD**. Choose
the `grade` run for your commit, open the `grade` step and download its artifact
to read `output.txt`. After the course grader reports the result, your score
appears in Manytask. To submit a correction, commit it and push again.
