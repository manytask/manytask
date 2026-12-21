"""The installed checker reports a grade through HTTP into a migrated database."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from threading import Thread

import pytest
import yaml
from sqlalchemy import create_engine, select
from testcontainers.postgres import PostgresContainer
from werkzeug.serving import make_server

from manytask.course import CourseConfig
from manytask.main import create_app
from manytask.mock_rms import MockRmsApi
from manytask.models import Grade

COURSE = Path(__file__).parent / "fixtures" / "reporting_course"


def test_checker_reports_grade_to_postgres(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    database_url = postgres_container.get_connection_url()
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("INITIAL_INSTANCE_ADMIN", "instance-admin")
    monkeypatch.setenv("APPLY_MIGRATIONS", "true")
    app = create_app(test=True)
    assert isinstance(app.rms_api, MockRmsApi)

    app.storage_api.create_course(
        CourseConfig(
            course_name="reporting",
            namespace_id=None,
            gitlab_course_group="reporting",
            gitlab_course_public_repo="reporting/public",
            gitlab_course_students_group="reporting/students",
            gitlab_default_branch="main",
            registration_secret="fixture-registration",
            token="fixture-report-token",
            show_allscores=False,
        )
    )
    app.store_config("reporting", yaml.safe_load((COURSE / ".manytask.yml").read_text()))
    student = app.rms_api.register_new_user("student", "Test", "Student", "student@example.test", "fixture-password")
    app.storage_api.update_or_create_user(student.username, "Test", "Student", student.id, auth_id=2)
    app.storage_api.sync_user_on_course("reporting", student.username, course_admin=False)

    course_dir = shutil.copytree(COURSE, tmp_path / "course")
    bin_dir = Path(sys.executable).parent
    checker = bin_dir / "checker"
    assert checker.is_file(), "Install the editable checker in the Manytask test environment"

    with make_server("127.0.0.1", 0, app) as http_server:
        server = Thread(target=http_server.serve_forever)
        server.start()
        try:
            result = subprocess.run(
                [str(checker), "grade", ".", ".", "--all-tasks", "--submit-score"],
                cwd=course_dir,
                env={
                    **os.environ,
                    "PATH": os.pathsep.join((str(bin_dir), os.environ.get("PATH", ""))),
                    "REPORT_URL": f"http://127.0.0.1:{http_server.server_port}/api/reporting/report",
                    "REPORT_TOKEN": "fixture-report-token",
                    "REPORT_USERNAME": student.username,
                },
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
        finally:
            http_server.shutdown()
            server.join()

    assert result.returncode == 0, result.stdout + result.stderr
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            assert connection.execute(select(Grade.score)).scalars().all() == [100]
    finally:
        engine.dispose()
