import io
import json
import subprocess
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest

from manytask.revision_snapshot import RevisionUnavailable, SnapshotLimitExceeded, package_revision


def git(repository: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repository), *args], text=True, stderr=subprocess.DEVNULL).strip()


def build_student_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "student"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.email", "test@example.org")
    git(repo, "config", "user.name", "Test User")
    (repo / "nested").mkdir()
    (repo / "nested" / "solution.py").write_bytes(b"student\x00\n")
    (repo / "outside").symlink_to("../reference.py")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "ship solution")
    revision = git(repo, "rev-parse", "HEAD")
    (repo / "nested" / "solution.py").write_bytes(b"private replacement")
    (repo / "private_test.py").write_bytes(b"private overlay")
    (tmp_path / "reference.py").write_bytes(b"private symlink target")
    return repo, revision


@pytest.fixture
def student_repo(tmp_path: Path) -> tuple[Path, str]:
    return build_student_repo(tmp_path)


def test_snapshot_is_exact_and_deterministic(student_repo: tuple[Path, str]) -> None:
    repo, revision = student_repo
    snapshot = package_revision(repo, revision)
    assert package_revision(repo, revision) == snapshot
    assert snapshot.sha256 == sha256(snapshot.content).hexdigest()
    with ZipFile(io.BytesIO(snapshot.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["revision_sha"] == revision
        entries = {entry["path"]: entry for entry in manifest["entries"]}
        assert set(entries) == {"nested", "nested/solution.py", "outside"}
        assert entries["outside"]["mode"] == "120000"
        assert archive.read(f"objects/{entries['outside']['oid']}") == b"../reference.py"
        assert archive.read(f"objects/{entries['nested/solution.py']['oid']}") == b"student\x00\n"
    assert b"private" not in snapshot.content


def test_archive_rejects_symbolic_ref_and_oversize(student_repo: tuple[Path, str]) -> None:
    repo, revision = student_repo
    with pytest.raises(RevisionUnavailable):
        package_revision(repo, "HEAD")
    with pytest.raises(SnapshotLimitExceeded):
        package_revision(repo, revision, max_bytes=8)
    with pytest.raises(SnapshotLimitExceeded):
        package_revision(repo, revision, max_entries=1)


def test_snapshot_rejects_branch_named_like_a_commit_id(student_repo: tuple[Path, str]) -> None:
    repo, revision = student_repo
    branch = "a" * 64
    git(repo, "branch", branch, revision)
    with pytest.raises(RevisionUnavailable):
        package_revision(repo, branch)


def test_snapshot_does_not_discover_an_ancestor_repository(student_repo: tuple[Path, str]) -> None:
    repo, revision = student_repo
    with pytest.raises(RevisionUnavailable):
        package_revision(repo / "nested", revision)


def test_snapshot_rejects_missing_blob(student_repo: tuple[Path, str]) -> None:
    repo, revision = student_repo
    missing = "a" * len(revision)
    tree = subprocess.check_output(
        ["git", "-C", str(repo), "mktree", "--missing"],
        input=f"100644 blob {missing}\tsolution.py\n",
        text=True,
    ).strip()
    incomplete = git(repo, "commit-tree", tree, "-m", "incomplete tree")
    with pytest.raises(RevisionUnavailable):
        package_revision(repo, incomplete)
