"""Store student snapshots in a private archive controlled by the app."""

import os
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .abstract import StorageApi
from .revision_snapshot import (
    DEFAULT_SNAPSHOT_BYTES,
    RevisionUnavailable,
    SnapshotLimitExceeded,
    package_revision,
)
from .submission_contract import ArchiveObject, ArchiveState, SubmissionArchive


class ArchiveError(Exception):
    """The snapshot could not be uploaded, fetched or verified."""


class ArchiveObjectMissing(ArchiveError):
    """The object is absent from the archive."""


class ArchiveStore(Protocol):
    def put(self, key: str, content: bytes) -> None: ...

    def get(self, key: str, max_bytes: int) -> bytes: ...


class S3ArchiveStore:
    """The bucket is private and accessible only to the backend identity."""

    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    def put(self, key: str, content: bytes) -> None:
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=content,
                ContentType="application/zip",
                ServerSideEncryption="AES256",
            )
        except (BotoCoreError, ClientError) as error:
            raise ArchiveError("Could not write the submission archive") from error

    def get(self, key: str, max_bytes: int) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            with response["Body"] as body:
                if response["ContentLength"] > max_bytes:
                    raise ArchiveError("Stored snapshot exceeds the verified size")
                return body.read(max_bytes + 1)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                raise ArchiveObjectMissing("The submission snapshot is missing") from error
            raise ArchiveError("Could not read the submission archive") from error
        except BotoCoreError as error:
            raise ArchiveError("Could not read the submission archive") from error


def configured_archive() -> ArchiveStore | None:
    bucket = os.environ.get("MANYTASK_SUBMISSION_ARCHIVE_BUCKET")
    if not bucket:
        return None
    endpoint_url = os.environ.get("MANYTASK_SUBMISSION_ARCHIVE_ENDPOINT")
    if endpoint_url:
        endpoint = urlsplit(endpoint_url)
        if (
            endpoint.scheme != "https"
            or not endpoint.hostname
            or "@" in endpoint.netloc
            or endpoint.query
            or endpoint.fragment
        ):
            raise ValueError("MANYTASK_SUBMISSION_ARCHIVE_ENDPOINT must be an HTTPS URL without credentials")
    client = boto3.client("s3", endpoint_url=endpoint_url, config=Config(connect_timeout=5, read_timeout=20))
    return S3ArchiveStore(client, bucket)


def read_archive(archive: ArchiveStore, metadata: ArchiveObject) -> bytes:
    content = archive.get(metadata.key, metadata.size)
    if len(content) != metadata.size or sha256(content).hexdigest() != metadata.sha256:
        raise ArchiveError("Stored snapshot did not match the recorded size and checksum")
    return content


def archive_submission(
    storage: StorageApi,
    archive: ArchiveStore,
    push_id: int,
    repository: Path,
    *,
    max_bytes: int = DEFAULT_SNAPSHOT_BYTES,
) -> SubmissionArchive:
    recorded = storage.get_submission_archive(push_id)
    if recorded.state is ArchiveState.READY:
        return recorded

    try:
        snapshot = package_revision(repository, recorded.revision_sha, max_bytes=max_bytes)
        checksum = snapshot.sha256
        metadata = ArchiveObject(
            key=f"submissions/v1/{push_id}/{checksum}.zip",
            sha256=checksum,
            size=len(snapshot.content),
            manifest=snapshot.manifest,
        )
        archive.put(metadata.key, snapshot.content)
        read_archive(archive, metadata)
    except SnapshotLimitExceeded:
        return storage.store_submission_archive(push_id, ArchiveState.TOO_LARGE)
    except RevisionUnavailable:
        return storage.store_submission_archive(push_id, ArchiveState.UNAVAILABLE)
    except ArchiveError:
        return storage.store_submission_archive(push_id, ArchiveState.FAILED)

    return storage.store_submission_archive(push_id, ArchiveState.READY, metadata)
