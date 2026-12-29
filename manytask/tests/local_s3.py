"""Run the development archive against a disposable volume and local credentials."""

import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import boto3
import pytest
import requests
import yaml
from dotenv import dotenv_values
from testcontainers.compose import DockerCompose

from manytask.submission_archive import ArchiveStore, configured_archive

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def local_s3(monkeypatch: pytest.MonkeyPatch) -> Iterator[DockerCompose]:
    # Colima shares the checkout with Docker, but not necessarily pytest's temp directory.
    (ROOT / ".tmp").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".tmp") as directory:
        root = Path(directory)
        subprocess.run(["bash", ROOT / "scripts/setup_local_s3.sh"], cwd=root, check=True)
        config = yaml.safe_load((ROOT / "compose/docker-compose.s3.yml").read_text())
        app = config["services"].pop("manytask")
        config["services"]["s3"]["ports"] = ["127.0.0.1::8333"]
        config["networks"]["archive"]["internal"] = False
        monkeypatch.setenv("COMPOSE_PROJECT_NAME", f"manytask-s3-{uuid4().hex}")
        compose_dir = root / "compose"
        compose_dir.mkdir()
        (compose_dir / "compose.yaml").write_text(yaml.safe_dump(config))

        # A previous test may have cached credentials in boto3's default session.
        monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)
        monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
        monkeypatch.delenv("AWS_PROFILE", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
        monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        for key, value in dotenv_values(root / ".tmp/s3/client.env").items():
            assert value
            monkeypatch.setenv(key, value)
        for key, value in app["environment"].items():
            monkeypatch.setenv(key, value)
        monkeypatch.setenv("AWS_CA_BUNDLE", str(root / ".tmp/s3/server/tls.crt"))

        with DockerCompose(compose_dir, compose_file_name="compose.yaml") as compose:
            yield compose


def connect_archive(compose: DockerCompose, monkeypatch: pytest.MonkeyPatch) -> ArchiveStore:
    # Docker can assign a different loopback port after a restart.
    port = compose.get_service_port("s3", 8333)
    assert port
    monkeypatch.setenv("MANYTASK_SUBMISSION_ARCHIVE_ENDPOINT", f"https://127.0.0.1:{port}")
    archive = configured_archive()
    assert archive is not None
    return archive


def assert_private_zip(key: str) -> None:
    endpoint = os.environ["MANYTASK_SUBMISSION_ARCHIVE_ENDPOINT"]
    bucket = os.environ["MANYTASK_SUBMISSION_ARCHIVE_BUCKET"]
    metadata = boto3.client("s3", endpoint_url=endpoint).head_object(Bucket=bucket, Key=key)
    assert metadata["ServerSideEncryption"] == "AES256"
    assert metadata["ContentType"] == "application/zip"

    with requests.Session() as anonymous:
        anonymous.trust_env = False  # Ignore .netrc and proxy credentials.
        response = anonymous.get(
            f"{endpoint}/{bucket}/{key}", verify=os.environ["AWS_CA_BUNDLE"], timeout=5, allow_redirects=False
        )
        assert response.status_code == HTTPStatus.FORBIDDEN
