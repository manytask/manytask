"""Pack a Git revision directly from its object database."""

import base64
import io
import json
import os
import re
import selectors
import subprocess
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import monotonic
from zipfile import ZipFile, ZipInfo

DEFAULT_SNAPSHOT_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_ENTRIES = 20_000
_MAX_TREE_OUTPUT = 16 * 1024 * 1024
_GIT_TIMEOUT = 30
_OBJECT_ID = re.compile(rb"[0-9a-f]{40}|[0-9a-f]{64}")


class SnapshotError(Exception):
    """The revision could not be stored as a complete snapshot."""


class RevisionUnavailable(SnapshotError):
    """The repository does not contain the requested revision or its full tree."""


class SnapshotLimitExceeded(SnapshotError):
    """The revision exceeds configured archive limits."""


@dataclass(frozen=True)
class RevisionSnapshot:
    revision_sha: str
    manifest: bytes
    content: bytes

    @property
    def sha256(self) -> str:
        return sha256(self.content).hexdigest()


def _git_command(repository: Path, *args: str) -> list[str]:
    return ["git", "--no-replace-objects", "-C", str(repository.resolve(strict=True)), *args]


def _git_env(repository: Path) -> dict[str, str]:
    # The caller supplies the only repository. Disable partial-clone network fetches.
    return {
        **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_CEILING_DIRECTORIES": str(repository.resolve(strict=True).parent),
    }


def _run_git(repository: Path, *args: str, data: bytes | None = None) -> bytes:
    try:
        return subprocess.run(
            _git_command(repository, *args),
            check=True,
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_GIT_TIMEOUT,
            env=_git_env(repository),
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise RevisionUnavailable("The provided student Git repository does not contain the requested data") from error


def _tree(repository: Path, revision_sha: str) -> bytes:
    try:
        with subprocess.Popen(
            _git_command(repository, "ls-tree", "-r", "-t", "-z", "-l", "--full-tree", revision_sha),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_git_env(repository),
        ) as process:
            assert process.stdout is not None
            try:
                deadline = monotonic() + _GIT_TIMEOUT
                listing = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while selector.select(timeout=max(deadline - monotonic(), 0)):
                        block = os.read(process.stdout.fileno(), 64 * 1024)
                        if not block:
                            break
                        listing.extend(block)
                        if len(listing) > _MAX_TREE_OUTPUT:
                            raise SnapshotLimitExceeded("The Git tree listing exceeds the archive limit")
                    else:
                        raise RevisionUnavailable("Reading the requested Git tree timed out")
                if process.wait(timeout=max(deadline - monotonic(), 0)):
                    raise RevisionUnavailable("The requested Git tree is unavailable")
            finally:
                if process.poll() is None:
                    process.kill()
            return bytes(listing)
    except (OSError, subprocess.SubprocessError) as error:
        raise RevisionUnavailable("The requested Git tree is unavailable") from error


def _tree_manifest(listing: bytes, max_entries: int) -> tuple[list[dict[str, str | int]], dict[bytes, int]]:
    rows = listing.split(b"\0")[:-1]
    if len(rows) > max_entries:
        raise SnapshotLimitExceeded("The Git tree has too many entries")
    paths: list[dict[str, str | int]] = []
    objects: dict[bytes, int] = {}
    for row in rows:
        meta, path = row.split(b"\t", 1)
        mode, kind, object_id, size = meta.split()
        if not _OBJECT_ID.fullmatch(object_id):
            raise RevisionUnavailable("The Git tree contains an invalid object ID")
        entry: dict[str, str | int] = {"mode": mode.decode(), "type": kind.decode(), "oid": object_id.decode()}
        try:
            entry["path"] = path.decode()
        except UnicodeDecodeError:
            entry["path_b64"] = base64.b64encode(path).decode()
        if kind == b"blob":
            if not size.isdigit():
                raise RevisionUnavailable("The size of a Git blob is unavailable")
            entry["size"] = objects[object_id] = int(size)
        paths.append(entry)
    return paths, objects


def _package_blobs(archive: ZipFile, repository: Path, objects: dict[bytes, int]) -> None:
    if not objects:
        return
    contents = _run_git(repository, "cat-file", "--batch", data=b"\n".join(objects) + b"\n")
    position = 0
    for object_id, size in objects.items():
        header_end = contents.find(b"\n", position)
        expected = b"%s blob %d" % (object_id, size)
        end = header_end + 1 + size
        if header_end < 0 or contents[position:header_end] != expected or contents[end : end + 1] != b"\n":
            raise RevisionUnavailable("Git could not return a blob from the requested tree")
        archive.writestr(ZipInfo(f"objects/{object_id.decode()}"), contents[header_end + 1 : end])
        position = end + 1


def package_revision(
    repository: Path,
    revision_sha: str,
    *,
    max_bytes: int = DEFAULT_SNAPSHOT_BYTES,
    max_entries: int = DEFAULT_MAX_ENTRIES,
) -> RevisionSnapshot:
    """Snapshot a full commit ID from a provider-owned student repository.

    ZIP members use object IDs as names. The manifest preserves original path
    bytes and Git modes, including symlinks and submodule references.
    """
    oid = revision_sha.encode()
    if (
        not _OBJECT_ID.fullmatch(oid)
        or _run_git(repository, "cat-file", "--batch-check=%(objectname) %(objecttype)", data=oid + b"\n")
        != oid + b" commit\n"
    ):
        raise RevisionUnavailable("A full ID of an existing commit is required")
    paths, objects = _tree_manifest(_tree(repository, revision_sha), max_entries)
    manifest = json.dumps(
        {"version": 1, "revision_sha": revision_sha, "entries": paths},
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    if sum(objects.values()) + len(manifest) > max_bytes:
        raise SnapshotLimitExceeded("The manifest and Git blobs exceed the archive limit")
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr(ZipInfo("manifest.json"), manifest)
        _package_blobs(archive, repository, objects)
    content = output.getvalue()
    if len(content) > max_bytes:
        raise SnapshotLimitExceeded("The ZIP exceeds the archive limit")
    return RevisionSnapshot(revision_sha, manifest, content)
