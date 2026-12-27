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
from manytask.models import Grade, Submission

COURSE = Path(__file__).parent / "fixtures" / "reporting_course"


@pytest.mark.usefixtures("tables")
@pytest.mark.parametrize(
    ("failure", "report_after_failure"),
    [(None, False), ("task", False), ("task", True), ("global", False), ("global", True)],
)
def test_checker_reports_grade_to_postgres(
    postgres_container: PostgresContainer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: str | None,
    report_after_failure: bool,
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
    if failure:
        config_path = course_dir / ".checker.yml"
        config = yaml.safe_load(config_path.read_text())
        testing = config["testing"]
        testing["report_after_failure"] = report_after_failure
        if failure == "task":
            (course_dir / "python/add/solution.py").write_text("def add(left: int, right: int) -> int:\n    return 0\n")
        else:
            testing["global_pipeline"] = [
                {"name": "Fail setup", "run": "run_script", "args": {"origin": ".", "script": "exit 1"}}
            ]
        config_path.write_text(yaml.safe_dump(config))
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

    assert result.returncode == (1 if failure else 0), result.stdout + result.stderr
    if failure:
        expected = "Global pipeline failed" if failure == "global" else "Task pipelines failed"
        assert expected in result.stdout + result.stderr
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            assert connection.execute(select(Grade.score)).scalars().all() == ([] if failure else [100])
            reports = connection.execute(select(Submission.verdict, Submission.score)).all()
            if failure:
                assert reports == ([("FAIL", None)] if report_after_failure else [])
            else:
                assert reports == [("OK", 100)]
    finally:
        engine.dispose()
