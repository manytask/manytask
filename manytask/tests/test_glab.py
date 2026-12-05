import json
from http import HTTPStatus
from unittest import mock
from unittest.mock import MagicMock, patch

import pytest
import yaml
from gitlab import GitlabAuthenticationError, GitlabCreateError, GitlabGetError, const
from gitlab.v4.objects import Group, GroupMember, Project, ProjectFork, User

from manytask.abstract import RmsApiException
from manytask.course import ProtectedBranchSettings
from manytask.glab import GitLabApi, GitLabConfig, RmsUser, _make_public_repo_params, _make_students_group_params
from tests.constants import (
    TEST_FORK_ID,
    TEST_GROUP_ID,
    TEST_GROUP_ID_PUBLIC,
    TEST_GROUP_ID_STUDENT,
    TEST_GROUP_NAME,
    TEST_GROUP_NAME_FULL,
    TEST_GROUP_NAME_SHORT,
    TEST_GROUP_PUBLIC_DEFAULT_BRANCH,
    TEST_GROUP_PUBLIC_NAME,
    TEST_GROUP_PUBLIC_NAME_FULL,
    TEST_GROUP_PUBLIC_NAME_SHORT,
    TEST_GROUP_STUDENT_NAME,
    TEST_GROUP_STUDENT_NAME_FULL,
    TEST_GROUP_STUDENT_NAME_SHORT,
    TEST_PROJECT_FULL_NAME,
    TEST_PROJECT_ID,
    TEST_PROJECT_NAME,
    TEST_USER_EMAIL,
    TEST_USER_FIRSTNAME,
    TEST_USER_ID,
    TEST_USER_LASTNAME,
    TEST_USER_PASSWORD,
    TEST_USER_URL,
    TEST_USERNAME,
)

TEST_CI_CONFIG_PATH = f".gitlab-ci.yml@{TEST_GROUP_PUBLIC_NAME}"
TEST_PROTECTED_BRANCHES = [
    ProtectedBranchSettings(
        name="main", push_access_level="developer", merge_access_level="developer", allow_force_push=True
    )
]


# Shared fixture logic
def create_mock_gitlab_group(group_id: int, name_short: str, name_full: str) -> Group:
    """
    Creates a mock gitlab Group object with specified properties.

    Args:
        group_id (int): The unique identifier for the group.
        name_short (str): The short or abbreviated name of the group.
        name_full (str): The full, descriptive name of the group.
    """

    group = mock.create_autospec(Group, instance=True)
    group.id = group_id
    group.name = name_short
    group.full_name = name_full
    group.variables = MagicMock()
    return group


def create_mock_gitlab_project(project_id: int, namespace: str) -> Project:
    """
    Creates a mock gitlab Project object with specified properties.

    Args:
        project_id (int): The unique identifier for the project.
        namespace (str): The namespace or path with namespace for the project.
    """

    project = MagicMock()
    project.path_with_namespace = namespace
    project.id = project_id
    project.members_all.get.side_effect = GitlabGetError("not a member", response_code=404)
    return project


@pytest.fixture
def mock_rms_user() -> RmsUser:
    """Fixture to create a mock RmsUser object."""
    return RmsUser(
        id=str(TEST_USER_ID),
        username=TEST_USERNAME,
        name=TEST_USERNAME,
    )


@pytest.fixture
def mock_gitlab_fork() -> ProjectFork:
    """Fixture to create a mock ProjectFork object."""
    fork = mock.create_autospec(ProjectFork, instance=True)
    fork.id = TEST_FORK_ID
    fork.username = f"{TEST_GROUP_STUDENT_NAME_SHORT}/{TEST_USERNAME}"
    return fork


@pytest.fixture
def mock_gitlab_group_member() -> GroupMember:
    """Fixture to create a mock GroupMember object."""
    member = mock.create_autospec(GroupMember, instance=True)
    member.id = TEST_USER_ID
    member.username = TEST_USERNAME
    return member


@pytest.fixture
def mock_gitlab_group() -> Group:
    """Fixture to create a mock course group."""
    return create_mock_gitlab_group(TEST_GROUP_ID, TEST_GROUP_NAME_SHORT, TEST_GROUP_NAME_FULL)


@pytest.fixture
def mock_gitlab_group_public() -> Group:
    """Fixture to create a mock public group."""
    return create_mock_gitlab_group(TEST_GROUP_ID_PUBLIC, TEST_GROUP_PUBLIC_NAME_SHORT, TEST_GROUP_PUBLIC_NAME_FULL)


@pytest.fixture
def mock_gitlab_group_student() -> Group:
    """Fixture to create a mock student group."""
    return create_mock_gitlab_group(TEST_GROUP_ID_STUDENT, TEST_GROUP_STUDENT_NAME_SHORT, TEST_GROUP_STUDENT_NAME_FULL)


@pytest.fixture
def mock_gitlab_project(mock_gitlab_group_member: GroupMember) -> Project:
    """Fixture to create a mock project with a group member."""
    project = create_mock_gitlab_project(TEST_PROJECT_ID, TEST_PROJECT_FULL_NAME)
    return project


@pytest.fixture
def mock_gitlab_student_project(mock_gitlab_group_member: GroupMember) -> Project:
    """Fixture to create a mock student project."""
    project = create_mock_gitlab_project(TEST_PROJECT_ID + 1, f"{TEST_GROUP_STUDENT_NAME}/{TEST_USERNAME}")
    project.members.create = MagicMock(return_value=mock_gitlab_group_member)
    return project


@pytest.fixture
def mock_gitlab_public_project() -> Project:
    """Fixture to create a mock public project."""
    return create_mock_gitlab_project(TEST_PROJECT_ID + 2, TEST_GROUP_PUBLIC_NAME)


@pytest.fixture
def mock_gitlab_user() -> User:
    """Fixture to create a mock GitLab user."""
    user = mock.create_autospec(User, instance=True)
    user.id = TEST_USER_ID
    user.name = TEST_USERNAME
    user.username = TEST_USERNAME
    user.email = TEST_USER_EMAIL
    user.web_url = TEST_USER_URL
    return user


@pytest.fixture
def mock_gitlab():
    """Fixture to setup the patched GitLab instance."""
    with patch("gitlab.Gitlab") as MockGitlab:
        yield MockGitlab


@pytest.fixture
def gitlab(
    mock_gitlab,
    mock_gitlab_group,
    mock_gitlab_project,
    mock_gitlab_public_project,
    mock_gitlab_group_student,
):
    """Fixture to set up the GitLabApi with mocked GitLab objects."""
    mock_gitlab_instance = mock_gitlab.return_value
    deploy_token = mock_gitlab_instance.projects.create.return_value.deploytokens.create.return_value
    deploy_token.username = "gitlab+deploy-token-1"
    deploy_token.token = "registry-token"
    mock_gitlab_instance.groups.list.return_value = [mock_gitlab_group, mock_gitlab_group_student]
    mock_gitlab_instance.projects.list.return_value = [mock_gitlab_project, mock_gitlab_public_project]

    api = GitLabApi(
        GitLabConfig(
            base_url="http://example.com",
            admin_token="admin-token",
        )
    )
    return api, mock_gitlab_instance


def test_register_new_user(gitlab):
    gitlab_api, mock_gitlab_instance = gitlab

    username = TEST_USERNAME
    firstname = TEST_USER_FIRSTNAME
    lastname = TEST_USER_LASTNAME
    email = TEST_USER_EMAIL
    password = TEST_USER_PASSWORD

    gitlab_api.register_new_user(username, firstname, lastname, email, password)

    mock_gitlab_instance.users.create.assert_called_once_with(
        {
            "email": email,
            "username": username,
            "name": f"{firstname} {lastname}",
            "external": False,
            "password": password,
            "skip_confirmation": True,
        }
    )


def test_get_project_by_name_success(gitlab, mock_gitlab_project):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.projects.list.return_value = [mock_gitlab_project]

    project = gitlab_api._get_project_by_name(TEST_PROJECT_FULL_NAME)

    mock_gitlab_instance.projects.list.assert_called_with(get_all=True, search=TEST_PROJECT_NAME)
    assert project.path_with_namespace == TEST_PROJECT_FULL_NAME


def test_create_public_repo(gitlab, mock_gitlab_group, mock_gitlab_project):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group
    mock_gitlab_instance.projects.get.side_effect = GitlabGetError("Not found", response_code=HTTPStatus.NOT_FOUND)
    mock_gitlab_instance.projects.create.return_value = mock_gitlab_project

    gitlab_api.create_public_repo(TEST_GROUP_NAME, TEST_GROUP_PUBLIC_NAME)

    mock_gitlab_instance.projects.get.assert_called_once_with(TEST_GROUP_PUBLIC_NAME)
    mock_gitlab_instance.projects.create.assert_called_once_with(
        _make_public_repo_params(TEST_GROUP_PUBLIC_NAME_SHORT, mock_gitlab_group.id)
    )
    params = mock_gitlab_instance.projects.create.call_args.args[0]
    assert params["merge_requests_access_level"] == "disabled"
    assert params["public_jobs"] is False
    assert "ci_config_path" not in params


@pytest.mark.parametrize(
    ("mr_access", "public_jobs"),
    [("enabled", True), ("private", False), ("disabled", True), ("disabled", False)],
)
def test_create_public_already_exist_repo(
    gitlab: tuple[GitLabApi, MagicMock],
    mock_gitlab_group: MagicMock,
    mock_gitlab_public_project: MagicMock,
    mr_access: str,
    public_jobs: bool,
) -> None:
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_public_project.merge_requests_access_level = mr_access
    mock_gitlab_public_project.public_jobs = public_jobs
    mock_gitlab_public_project.ci_config_path = ".ci/custom.yml"
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group
    mock_gitlab_instance.projects.get.return_value = mock_gitlab_public_project

    gitlab_api.create_public_repo(TEST_GROUP_NAME, TEST_GROUP_PUBLIC_NAME)

    mock_gitlab_instance.projects.get.assert_called_once_with(TEST_GROUP_PUBLIC_NAME)
    mock_gitlab_instance.projects.list.assert_not_called()
    mock_gitlab_instance.projects.create.assert_not_called()
    assert mock_gitlab_public_project.merge_requests_access_level == "disabled"
    assert mock_gitlab_public_project.public_jobs is False
    assert mock_gitlab_public_project.ci_config_path == ".ci/custom.yml"
    assert mock_gitlab_public_project.save.call_count == int(mr_access != "disabled" or public_jobs)


def test_create_public_repo_rejects_redirect_without_mutating_the_project(
    gitlab: tuple[GitLabApi, MagicMock],
    mock_gitlab_group: MagicMock,
) -> None:
    gitlab_api, mock_gitlab_instance = gitlab
    renamed = create_mock_gitlab_project(TEST_PROJECT_ID, f"{TEST_GROUP_NAME}/renamed-public")
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group
    mock_gitlab_instance.projects.get.return_value = renamed

    with pytest.raises(RmsApiException, match="redirected the reserved public path"):
        gitlab_api.create_public_repo(TEST_GROUP_NAME, TEST_GROUP_PUBLIC_NAME)

    renamed.save.assert_not_called()
    mock_gitlab_instance.projects.create.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        GitlabAuthenticationError("Unauthorized", response_code=HTTPStatus.UNAUTHORIZED),
        GitlabGetError("Forbidden", response_code=HTTPStatus.FORBIDDEN),
        GitlabGetError("Server error", response_code=HTTPStatus.INTERNAL_SERVER_ERROR),
    ],
)
def test_create_public_repo_lookup_error(
    gitlab: tuple[GitLabApi, MagicMock], mock_gitlab_group: Group, error: GitlabGetError | GitlabAuthenticationError
) -> None:
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group
    mock_gitlab_instance.projects.get.side_effect = error

    with pytest.raises(type(error)) as exc_info:
        gitlab_api.create_public_repo(TEST_GROUP_NAME, TEST_GROUP_PUBLIC_NAME)

    assert exc_info.value is error
    mock_gitlab_instance.projects.get.assert_called_once_with(TEST_GROUP_PUBLIC_NAME)
    mock_gitlab_instance.projects.create.assert_not_called()


def test_create_private_repo_is_private(gitlab, mock_gitlab_group):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group
    mock_gitlab_instance.projects.list.return_value = []
    project = mock_gitlab_instance.projects.create.return_value
    deploy_token = project.deploytokens.create.return_value
    deploy_token.username = "gitlab+deploy-token-1"
    deploy_token.token = "registry-token"

    gitlab_api.create_private_repo(
        TEST_GROUP_NAME, "private", TEST_GROUP_PUBLIC_NAME, TEST_GROUP_STUDENT_NAME, "example"
    )

    params = mock_gitlab_instance.projects.create.call_args.args[0]
    assert params["visibility"] == "private"
    assert params["path"] == "private"
    assert params["namespace_id"] == mock_gitlab_group.id
    mock_gitlab_instance.projects.get.assert_not_called()
    project.deploytokens.create.assert_called_once_with(
        {"name": "manytask-registry", "scopes": ["read_registry", "write_registry"]}
    )
    docker_auth_config = mock_gitlab_group.variables.create.call_args.args[0]["value"]
    assert json.loads(docker_auth_config) == {
        "auths": {"example.com:5050": {"auth": "Z2l0bGFiK2RlcGxveS10b2tlbi0xOnJlZ2lzdHJ5LXRva2Vu"}}
    }


def test_create_private_repo_deletes_project_when_registry_credentials_fail(gitlab, mock_gitlab_group):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group
    mock_gitlab_instance.projects.list.return_value = []
    project = mock_gitlab_instance.projects.create.return_value
    project.deploytokens.create.side_effect = RuntimeError("GitLab deploy token API failed")

    with pytest.raises(RuntimeError, match="deploy token API failed"):
        gitlab_api.create_private_repo(
            TEST_GROUP_NAME, "private", TEST_GROUP_PUBLIC_NAME, TEST_GROUP_STUDENT_NAME, "example"
        )

    project.delete.assert_called_once_with()


@pytest.mark.parametrize("language", ["python", "cpp", "bash", "go", "rust"])
def test_create_private_repo_from_template_selects_language(gitlab, mock_gitlab_group, language):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group
    mock_gitlab_instance.projects.list.return_value = []
    target = mock_gitlab_instance.projects.create.return_value
    target.default_branch = "main"

    gitlab_api.create_private_repo(
        TEST_GROUP_NAME, "private", TEST_GROUP_PUBLIC_NAME, TEST_GROUP_STUDENT_NAME, "example", language
    )

    mock_gitlab_instance.projects.get.assert_not_called()
    actions = target.commits.create.call_args.args[0]["actions"]
    paths = {action["file_path"] for action in actions}
    assert f"{language}/.group.yml" in paths
    assert {path.split("/", 1)[0] for path in paths if "/" in path} == {language}
    config = next(action["content"] for action in actions if action["file_path"] == ".manytask.yml")
    settings = yaml.safe_load(config)
    assert settings["settings"]["course_name"] == "example"
    assert settings["settings"]["public_repo"] == TEST_GROUP_PUBLIC_NAME
    assert [group["group"] for group in settings["deadlines"]["schedule"]] == [language]
    readme = next(action["content"] for action in actions if action["file_path"] == "README.md")
    assert "snapshot" in readme
    pyproject = next(action["content"] for action in actions if action["file_path"] == "pyproject.toml")
    assert 'name = "manytask-example"' in pyproject
    assert 'description = "Course example for Manytask"' in pyproject
    public_ci = next(action["content"] for action in actions if action["file_path"] == ".gitlab-ci.yml")
    assert "sandbox/" not in public_ci
    assert TEST_GROUP_PUBLIC_NAME in public_ci
    assert f"{TEST_GROUP_NAME}/private" in public_ci


def test_create_private_repo_reports_missing_bundled_template(gitlab, mock_gitlab_group, tmp_path):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group
    mock_gitlab_instance.projects.list.return_value = []
    gitlab_api._course_template_dir = tmp_path / "missing"

    with pytest.raises(RmsApiException, match="files are missing"):
        gitlab_api.create_private_repo(
            TEST_GROUP_NAME, "private", TEST_GROUP_PUBLIC_NAME, TEST_GROUP_STUDENT_NAME, "example", "python"
        )

    mock_gitlab_instance.projects.create.assert_not_called()


def test_create_private_repo_in_nested_group(gitlab, mock_gitlab_group):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.groups.get.side_effect = [mock_gitlab_group, GitlabGetError("not found")]
    mock_gitlab_instance.groups.list.return_value = []
    mock_gitlab_instance.projects.list.return_value = []
    mock_gitlab_group.full_path = TEST_GROUP_NAME
    nested_group = mock_gitlab_instance.groups.create.return_value
    nested_group.id = 42

    gitlab_api.create_private_repo(
        TEST_GROUP_NAME, "materials/private", TEST_GROUP_PUBLIC_NAME, TEST_GROUP_STUDENT_NAME, "example"
    )

    mock_gitlab_instance.groups.create.assert_called_once_with(
        {"name": "materials", "path": "materials", "parent_id": mock_gitlab_group.id, "visibility": "private"}
    )
    params = mock_gitlab_instance.projects.create.call_args.args[0]
    assert params["path"] == "private"
    assert params["namespace_id"] == nested_group.id


def test_create_students_group(gitlab, mock_gitlab_group):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.groups.get.side_effect = [
        GitlabGetError("Not found"),  # First call: checking if group exists
        mock_gitlab_group,  # Second call: fetching created group by id
    ]
    mock_gitlab_instance.groups.list.return_value = []
    mock_gitlab_instance.groups.create.return_value = mock_gitlab_group

    short_name = TEST_GROUP_NAME.split("/")[-1]
    gitlab_api.create_students_group(TEST_GROUP_NAME)

    mock_gitlab_instance.groups.create.assert_called_once_with(_make_students_group_params(short_name))


def test_configure_course_manytask_token(
    gitlab: tuple[GitLabApi, MagicMock], mock_gitlab_group_student: Group, mock_gitlab_public_project: Project
) -> None:
    gitlab_api, mock_gitlab_instance = gitlab
    private_project = create_mock_gitlab_project(TEST_PROJECT_ID + 3, f"{TEST_GROUP_NAME}/private")
    mock_gitlab_instance.projects.list.return_value = [private_project, mock_gitlab_public_project]
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group_student

    gitlab_api.configure_course_manytask_token(
        TEST_GROUP_PUBLIC_NAME, TEST_GROUP_STUDENT_NAME, "course-token", f"{TEST_GROUP_NAME}/private"
    )

    expected = {"key": "MANYTASK_TOKEN", "value": "course-token", "masked": True, "masked_and_hidden": True}
    private_project.variables.create.assert_called_once_with(expected)
    mock_gitlab_public_project.variables.create.assert_called_once_with(expected)
    mock_gitlab_group_student.variables.create.assert_called_once_with(expected)


def test_configure_course_manytask_token_without_private_repo(
    gitlab: tuple[GitLabApi, MagicMock], mock_gitlab_public_project: Project, mock_gitlab_group_student: Group
) -> None:
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.projects.list.return_value = [mock_gitlab_public_project]
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group_student

    gitlab_api.configure_course_manytask_token(TEST_GROUP_PUBLIC_NAME, TEST_GROUP_STUDENT_NAME, "course-token")

    mock_gitlab_public_project.variables.create.assert_called_once()
    mock_gitlab_group_student.variables.create.assert_called_once()


def test_get_group_by_name_success(gitlab, mock_gitlab_group):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.groups.get.return_value = mock_gitlab_group

    result = gitlab_api._get_group_by_name(TEST_GROUP_NAME)

    assert result.name == mock_gitlab_group.name
    assert result.full_name == mock_gitlab_group.full_name


def test_get_project_by_name_not_found(gitlab):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.projects.list.return_value = []

    with pytest.raises(RuntimeError, match=f"Unable to find project {TEST_PROJECT_FULL_NAME}"):
        gitlab_api._get_project_by_name(TEST_PROJECT_FULL_NAME)


def test_get_group_by_name_not_found(gitlab):
    gitlab_api, mock_gitlab_instance = gitlab
    # first try groups.get() which should fail
    mock_gitlab_instance.groups.get.side_effect = GitlabGetError("Not found")
    # then uses groups.list()
    mock_gitlab_instance.groups.list.return_value = []

    with pytest.raises(RuntimeError, match=f"Unable to find group {TEST_GROUP_NAME}"):
        gitlab_api._get_group_by_name(TEST_GROUP_NAME)


def test_check_project_exists(gitlab, mock_gitlab_student_project):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.projects.get.return_value = mock_gitlab_student_project

    exists = gitlab_api.check_project_exists(TEST_USERNAME, TEST_GROUP_STUDENT_NAME)

    assert exists is True
    mock_gitlab_instance.projects.get.assert_called_once_with(f"{TEST_GROUP_STUDENT_NAME}/{TEST_USERNAME}")
    mock_gitlab_instance.projects.list.assert_not_called()


def test_check_project_not_exists(gitlab):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.projects.get.side_effect = GitlabGetError("Not found", response_code=404)

    exists = gitlab_api.check_project_exists(TEST_USERNAME, TEST_GROUP_NAME)

    assert exists is False
    mock_gitlab_instance.projects.get.assert_called_once_with(f"{TEST_GROUP_NAME}/{TEST_USERNAME}")
    mock_gitlab_instance.projects.list.assert_not_called()


def test_check_project_scheduled_for_deletion_is_missing(gitlab, mock_gitlab_student_project):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_student_project.path_with_namespace += "-deletion_scheduled-28"
    mock_gitlab_instance.projects.get.return_value = mock_gitlab_student_project

    assert gitlab_api.check_project_exists(TEST_USERNAME, TEST_GROUP_STUDENT_NAME) is False
    mock_gitlab_instance.projects.get.assert_called_once_with(f"{TEST_GROUP_STUDENT_NAME}/{TEST_USERNAME}")
    mock_gitlab_instance.projects.list.assert_not_called()


def test_check_project_api_failure_is_not_reported_as_missing(gitlab):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.projects.get.side_effect = GitlabGetError("GitLab unavailable", response_code=503)

    with pytest.raises(GitlabGetError, match="GitLab unavailable"):
        gitlab_api.check_project_exists(TEST_USERNAME, TEST_GROUP_STUDENT_NAME)


def test_create_project_existing_project(
    gitlab, mock_rms_user, mock_gitlab_student_project, mock_gitlab_public_project, mock_gitlab_group_member
):
    rms_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.projects.list.return_value = [mock_gitlab_student_project]
    mock_gitlab_instance.projects.get.return_value = mock_gitlab_student_project
    mock_gitlab_student_project.members.create.return_value = mock_gitlab_group_member
    rms_api._get_project_by_name = MagicMock(return_value=mock_gitlab_public_project)

    rms_api.create_project(
        mock_rms_user, TEST_GROUP_STUDENT_NAME, TEST_GROUP_PUBLIC_NAME, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES
    )

    mock_gitlab_instance.projects.list.assert_called_with(get_all=True, search=mock_rms_user.username)
    mock_gitlab_instance.projects.get.assert_called_with(mock_gitlab_student_project.id)
    mock_gitlab_student_project.members.create.assert_called_once_with(
        {"user_id": int(mock_rms_user.id), "access_level": const.AccessLevel.DEVELOPER}
    )
    # a re-enroll must also (re)grant read access to the course public repo
    mock_gitlab_public_project.members.create.assert_called_once_with(
        {"user_id": int(mock_rms_user.id), "access_level": const.AccessLevel.PLANNER}
    )


def test_create_project_no_existing_project_creates_fork(
    gitlab, mock_rms_user, mock_gitlab_group, mock_gitlab_student_project, mock_gitlab_public_project, mock_gitlab_fork
):
    rms_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.projects.list.return_value = []
    rms_api._get_group_by_name = MagicMock(return_value=mock_gitlab_group)
    rms_api._get_project_by_name = MagicMock(return_value=mock_gitlab_public_project)
    mock_gitlab_public_project.forks.create.return_value = mock_gitlab_fork
    mock_gitlab_instance.projects.get.return_value = mock_gitlab_student_project
    mock_gitlab_student_project.import_status = "finished"
    mock_gitlab_student_project.merge_requests_access_level = "disabled"

    rms_api.create_project(
        mock_rms_user, TEST_GROUP_STUDENT_NAME, TEST_GROUP_PUBLIC_NAME, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES
    )

    mock_gitlab_instance.projects.list.assert_called_with(get_all=True, search=mock_rms_user.username)
    rms_api._get_project_by_name.assert_called_with(TEST_GROUP_PUBLIC_NAME)
    rms_api._get_group_by_name.assert_called_with(TEST_GROUP_STUDENT_NAME)
    fork_params = mock_gitlab_public_project.forks.create.call_args.args[0]
    assert fork_params["mr_default_target_self"] is True
    assert "ci_config_path" not in fork_params
    assert mock_gitlab_student_project.ci_config_path == TEST_CI_CONFIG_PATH
    assert mock_gitlab_student_project.merge_requests_access_level == "private"
    mock_gitlab_student_project.save.assert_called_once_with()
    mock_gitlab_student_project.members.create.assert_called_once_with(
        {"user_id": int(mock_rms_user.id), "access_level": const.AccessLevel.DEVELOPER}
    )
    mock_gitlab_public_project.members.create.assert_called_once_with(
        {"user_id": int(mock_rms_user.id), "access_level": const.AccessLevel.PLANNER}
    )


def test_construct_rms_user(gitlab, mock_rms_user):
    gitlab_api, _ = gitlab
    user_dict = {
        "id": TEST_USER_ID,
        "username": TEST_USERNAME,
        "name": TEST_USERNAME,
    }
    rms_user = gitlab_api._construct_rms_user(user_dict)

    assert rms_user == mock_rms_user


def test_get_student_by_username_found(gitlab, mock_rms_user):
    gitlab_api, _ = gitlab
    gitlab_api._get_rms_users_by_username = MagicMock(return_value=[mock_rms_user])

    result_rms_user = gitlab_api.get_rms_user_by_username(TEST_USERNAME)

    assert result_rms_user == mock_rms_user
    gitlab_api._get_rms_users_by_username.assert_called_once_with(TEST_USERNAME)


def test_get_student_by_username_not_found(gitlab):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.users.list.return_value = []

    with pytest.raises(RmsApiException, match=f"No users found for username {TEST_USERNAME}"):
        gitlab_api.get_rms_user_by_username(TEST_USERNAME)


def test_get_student_found(gitlab, mock_gitlab_user, mock_rms_user):
    rms_api, mock_gitlab_instance = gitlab
    user_attrs = {
        "id": TEST_USER_ID,
        "username": "test_username",
        "name": "Test User",
        "course_group": TEST_GROUP_NAME,
        "course_students_group": TEST_GROUP_STUDENT_NAME,
    }
    mock_gitlab_user = MagicMock(_attrs=user_attrs)
    mock_gitlab_instance.users.get = MagicMock(return_value=mock_gitlab_user)
    rms_api._construct_rms_user = MagicMock(return_value=mock_rms_user)

    rms_user = rms_api.get_rms_user_by_id(TEST_USER_ID)

    assert rms_user == mock_rms_user
    mock_gitlab_instance.users.get.assert_called_once_with(int(TEST_USER_ID))
    rms_api._construct_rms_user.assert_called_once_with(user_attrs)


def test_get_student_not_found(gitlab):
    gitlab_api, mock_gitlab_instance = gitlab
    mock_gitlab_instance.users.get = MagicMock(side_effect=GitlabGetError("User not found"))

    with pytest.raises(GitlabGetError, match="User not found"):
        gitlab_api.get_rms_user_by_id(TEST_USER_ID)

    mock_gitlab_instance.users.get.assert_called_once_with(int(TEST_USER_ID))


def test_get_url_for_task_base(gitlab):
    gitlab_api, _ = gitlab
    url = gitlab_api.get_url_for_task_base(TEST_GROUP_PUBLIC_NAME, TEST_GROUP_PUBLIC_DEFAULT_BRANCH)

    assert url == f"{gitlab_api.base_url}/{TEST_GROUP_PUBLIC_NAME}/blob/{TEST_GROUP_PUBLIC_DEFAULT_BRANCH}"


def test_get_url_for_repo(gitlab):
    gitlab_api, _ = gitlab
    url = gitlab_api.get_url_for_repo(TEST_USERNAME, TEST_GROUP_STUDENT_NAME)

    assert url == f"{gitlab_api.base_url}/{TEST_GROUP_STUDENT_NAME}/{TEST_USERNAME}"


def _mock_protected_branch(name, push_level, merge_level, allow_force_push):
    branch = MagicMock()
    branch.name = name
    branch.push_access_levels = [{"access_level": push_level}]
    branch.merge_access_levels = [{"access_level": merge_level}]
    branch.allow_force_push = allow_force_push
    return branch


def _mock_project(ci_config_path, existing_branches):
    project = MagicMock()
    project.ci_config_path = ci_config_path
    project.path_with_namespace = "group/project"
    project.protectedbranches.list.return_value = existing_branches
    return project


def test_ensure_project_settings_no_writes_when_matching(gitlab):
    rms_api, _ = gitlab
    existing_branch = _mock_protected_branch("main", const.AccessLevel.DEVELOPER, const.AccessLevel.DEVELOPER, True)
    project = _mock_project(TEST_CI_CONFIG_PATH, [existing_branch])

    changed = rms_api.ensure_project_settings(project, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES)

    assert changed is False
    project.save.assert_not_called()
    existing_branch.delete.assert_not_called()
    project.protectedbranches.create.assert_not_called()


@pytest.mark.parametrize(
    ("enable_merge_requests", "mr_access", "expected"),
    [
        (True, "disabled", "private"),
        (True, "private", "private"),
        (True, "enabled", "enabled"),
        (False, "disabled", "disabled"),
    ],
)
def test_ensure_project_settings_preserves_merge_requests_in_student_forks(
    gitlab: tuple[GitLabApi, MagicMock], enable_merge_requests: bool, mr_access: str, expected: str
) -> None:
    rms_api, _ = gitlab
    project = _mock_project(TEST_CI_CONFIG_PATH, [])
    project.merge_requests_access_level = mr_access

    changed = rms_api.ensure_project_settings(
        project, TEST_CI_CONFIG_PATH, [], enable_merge_requests=enable_merge_requests
    )

    assert changed == (mr_access != expected)
    assert project.merge_requests_access_level == expected
    assert project.save.call_count == int(changed)


def test_ensure_project_settings_fixes_ci_config_path(gitlab):
    rms_api, _ = gitlab
    existing_branch = _mock_protected_branch("main", const.AccessLevel.DEVELOPER, const.AccessLevel.DEVELOPER, True)
    project = _mock_project("stale/path", [existing_branch])

    changed = rms_api.ensure_project_settings(project, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES)

    assert changed is True
    assert project.ci_config_path == TEST_CI_CONFIG_PATH
    project.save.assert_called_once()
    existing_branch.delete.assert_not_called()
    project.protectedbranches.create.assert_not_called()


def test_ensure_project_settings_fixes_mismatched_protected_branch(gitlab):
    rms_api, _ = gitlab
    existing_branch = _mock_protected_branch("main", const.AccessLevel.MAINTAINER, const.AccessLevel.DEVELOPER, True)
    project = _mock_project(TEST_CI_CONFIG_PATH, [existing_branch])

    changed = rms_api.ensure_project_settings(project, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES)

    assert changed is True
    project.save.assert_not_called()
    existing_branch.delete.assert_called_once()
    project.protectedbranches.create.assert_called_once_with(
        {
            "name": "main",
            "push_access_level": const.AccessLevel.DEVELOPER,
            "merge_access_level": const.AccessLevel.DEVELOPER,
            "allow_force_push": True,
        }
    )


def test_ensure_project_settings_creates_missing_branch(gitlab):
    rms_api, _ = gitlab
    project = _mock_project(TEST_CI_CONFIG_PATH, [])

    changed = rms_api.ensure_project_settings(project, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES)

    assert changed is True
    project.protectedbranches.create.assert_called_once()


def test_ensure_project_settings_accepts_project_path(gitlab):
    rms_api, mock_gitlab_instance = gitlab
    existing_branch = _mock_protected_branch("main", const.AccessLevel.DEVELOPER, const.AccessLevel.DEVELOPER, True)
    project = _mock_project(TEST_CI_CONFIG_PATH, [existing_branch])
    mock_gitlab_instance.projects.get.return_value = project

    changed = rms_api.ensure_project_settings("group/project", TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES)

    assert changed is False
    mock_gitlab_instance.projects.get.assert_called_with("group/project")


def test_list_group_projects(gitlab):
    rms_api, _ = gitlab
    group = MagicMock()
    project_a = MagicMock(path_with_namespace="group/a")
    project_b = MagicMock(path_with_namespace="group/b")
    group.projects.list.return_value = [project_a, project_b]
    rms_api._get_group_by_name = MagicMock(return_value=group)

    paths = rms_api.list_group_projects("group")

    assert paths == ["group/a", "group/b"]
    group.projects.list.assert_called_once_with(get_all=True)


def _already_exists_error():
    return GitlabCreateError(error_message="Protected branch 'main' already exists", response_code=409)


@patch("manytask.glab.time.sleep")
def test_ensure_project_settings_retries_when_branch_appears_after_listing(mock_sleep, gitlab):
    rms_api, _ = gitlab
    project = _mock_project(TEST_CI_CONFIG_PATH, [])
    project.protectedbranches.create.side_effect = [_already_exists_error(), MagicMock()]
    appeared = _mock_protected_branch("main", const.AccessLevel.MAINTAINER, const.AccessLevel.MAINTAINER, False)
    project.protectedbranches.get.return_value = appeared

    changed = rms_api.ensure_project_settings(project, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES)

    assert changed is True
    mock_sleep.assert_called_once()
    project.protectedbranches.get.assert_called_once_with("main")
    appeared.delete.assert_called_once()
    assert project.protectedbranches.create.call_args_list == [mock.call(mock.ANY), mock.call(mock.ANY)]


@patch("manytask.glab.time.sleep")
def test_ensure_project_settings_keeps_branch_that_appeared_matching(mock_sleep, gitlab):
    rms_api, _ = gitlab
    project = _mock_project(TEST_CI_CONFIG_PATH, [])
    project.protectedbranches.create.side_effect = _already_exists_error()
    appeared = _mock_protected_branch("main", const.AccessLevel.DEVELOPER, const.AccessLevel.DEVELOPER, True)
    project.protectedbranches.get.return_value = appeared

    rms_api.ensure_project_settings(project, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES)

    appeared.delete.assert_not_called()
    assert project.protectedbranches.create.call_count == 1


@patch("manytask.glab.time.sleep")
def test_ensure_project_settings_gives_up_after_retries(mock_sleep, gitlab):
    rms_api, _ = gitlab
    project = _mock_project(TEST_CI_CONFIG_PATH, [])
    project.protectedbranches.create.side_effect = _already_exists_error()
    project.protectedbranches.get.return_value = _mock_protected_branch(
        "main", const.AccessLevel.MAINTAINER, const.AccessLevel.MAINTAINER, False
    )

    with pytest.raises(GitlabCreateError):
        rms_api.ensure_project_settings(project, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES)


def test_ensure_project_settings_reraises_other_create_errors(gitlab):
    rms_api, _ = gitlab
    project = _mock_project(TEST_CI_CONFIG_PATH, [])
    project.protectedbranches.create.side_effect = GitlabCreateError(error_message="forbidden", response_code=403)

    with pytest.raises(GitlabCreateError):
        rms_api.ensure_project_settings(project, TEST_CI_CONFIG_PATH, TEST_PROTECTED_BRANCHES)
    project.protectedbranches.get.assert_not_called()


@patch("manytask.glab.time.sleep")
def test_wait_fork_imported_polls_until_finished(mock_sleep, gitlab):
    rms_api, mock_gitlab_instance = gitlab
    importing = MagicMock(id=7, import_status="started")
    finished = MagicMock(id=7, import_status="finished")
    mock_gitlab_instance.projects.get.side_effect = [importing, finished]

    result = rms_api._wait_fork_imported(importing)

    assert result is finished
    assert mock_sleep.call_args_list == [mock.call(1), mock.call(1)]


@pytest.fixture
def student_access_projects() -> tuple[Project, Project]:
    return (
        create_mock_gitlab_project(1, "course/students/student"),
        create_mock_gitlab_project(2, "course/public"),
    )


@pytest.mark.parametrize("status", [400, 403, 409, 500])
def test_grant_student_access_only_ignores_duplicate_membership(
    gitlab: tuple[GitLabApi, MagicMock],
    mock_rms_user: RmsUser,
    student_access_projects: tuple[Project, Project],
    status: int,
) -> None:
    api, _ = gitlab
    student_project, public_project = student_access_projects
    student_project.members.create.side_effect = GitlabCreateError("grant failed", response_code=status)
    if status == HTTPStatus.CONFLICT:
        student_project.members_all.get.side_effect = [
            GitlabGetError("not a member", response_code=404),
            MagicMock(access_level=const.AccessLevel.DEVELOPER),
        ]
        api._grant_student_access(mock_rms_user, student_project, public_project)
        public_project.members.create.assert_called_once()
    else:
        with pytest.raises(GitlabCreateError):
            api._grant_student_access(mock_rms_user, student_project, public_project)
        public_project.members.create.assert_not_called()


def test_existing_guest_promoted_to_planner(
    gitlab: tuple[GitLabApi, MagicMock],
    mock_rms_user: RmsUser,
    student_access_projects: tuple[Project, Project],
) -> None:
    api, _ = gitlab
    student_project, public_project = student_access_projects
    public_project.members_all.get.side_effect = None
    public_project.members_all.get.return_value = MagicMock(access_level=const.AccessLevel.GUEST)
    public_project.members.create.side_effect = GitlabCreateError("already a direct member", response_code=409)
    api._grant_student_access(mock_rms_user, student_project, public_project)
    public_project.members.update.assert_called_once_with(
        int(mock_rms_user.id), {"access_level": const.AccessLevel.PLANNER}
    )


def test_repository_access_includes_inherited_membership(gitlab) -> None:
    api, client = gitlab
    project = client.projects.get.return_value
    project.members.get.side_effect = GitlabGetError("not a direct member", response_code=404)
    assert api.check_user_has_repo_access("123", "student", "course/students")
    project.members_all.get.assert_called_once_with("123")
    project.members.get.assert_not_called()


@pytest.mark.parametrize(
    ("student_level", "public_level"),
    [
        (const.AccessLevel.MAINTAINER, const.AccessLevel.MAINTAINER),
        (const.AccessLevel.OWNER, const.AccessLevel.OWNER),
        (const.AccessLevel.DEVELOPER, const.AccessLevel.REPORTER),
        (const.AccessLevel.REPORTER, const.AccessLevel.REPORTER),
        (const.AccessLevel.DEVELOPER, const.AccessLevel.PLANNER),
        (const.AccessLevel.DEVELOPER, const.AccessLevel.GUEST),
        (None, None),
    ],
)
def test_grant_student_access_respects_effective_roles(
    gitlab: tuple[GitLabApi, MagicMock],
    mock_rms_user: RmsUser,
    student_access_projects: tuple[Project, Project],
    student_level: int | None,
    public_level: int | None,
) -> None:
    api, _ = gitlab
    student_project, public_project = student_access_projects
    targets = (
        (student_project, student_level, const.AccessLevel.DEVELOPER),
        (public_project, public_level, const.AccessLevel.PLANNER),
    )
    for project, existing_level, required_level in targets:
        if existing_level is not None:
            project.members_all.get.side_effect = None
            project.members_all.get.return_value = MagicMock(access_level=existing_level)
            if existing_level >= required_level:
                project.members.create.side_effect = GitlabCreateError(
                    "access_level must be at least the inherited role", response_code=400
                )

    api._grant_student_access(mock_rms_user, student_project, public_project)

    for project, existing_level, required_level in targets:
        project.members_all.get.assert_called_once_with(int(mock_rms_user.id))
        project.members.get.assert_not_called()
        if existing_level is not None and existing_level >= required_level:
            project.members.create.assert_not_called()
        else:
            project.members.create.assert_called_once_with(
                {"user_id": int(mock_rms_user.id), "access_level": required_level}
            )


@pytest.mark.parametrize("status", [403, 500])
def test_grant_student_access_propagates_membership_lookup_failure(
    gitlab: tuple[GitLabApi, MagicMock],
    mock_rms_user: RmsUser,
    student_access_projects: tuple[Project, Project],
    status: int,
) -> None:
    api, _ = gitlab
    student_project, public_project = student_access_projects
    student_project.members_all.get.side_effect = GitlabGetError("lookup failed", response_code=status)

    with pytest.raises(GitlabGetError, match="lookup failed"):
        api._grant_student_access(mock_rms_user, student_project, public_project)

    student_project.members.create.assert_not_called()
    public_project.members_all.get.assert_not_called()
    public_project.members.create.assert_not_called()


@pytest.mark.parametrize(
    ("address", "parent_id", "access", "actual_path", "visibility", "matches"),
    [
        ("namespace/course/private", 41, const.AccessLevel.MAINTAINER, "namespace/course/private", "private", True),
        ("namespace/course/private", 42, const.AccessLevel.OWNER, "namespace/course/private", "private", False),
        ("namespace/course/private", 41, const.AccessLevel.DEVELOPER, "namespace/course/private", "private", False),
        ("namespace/course/private", 41, const.AccessLevel.OWNER, "namespace/course/renamed", "private", False),
        ("namespace/course/private", 41, const.AccessLevel.OWNER, "namespace/course/private", "public", False),
        ("https://another.example/namespace/course/private", 41, 50, "namespace/course/private", "private", False),
    ],
)
def test_verify_private_course_repository(gitlab, address, parent_id, access, actual_path, visibility, matches) -> None:
    gitlab, client = gitlab
    client.groups.get.return_value = MagicMock(full_path="namespace/course", parent_id=41)
    project = create_mock_gitlab_project(57, actual_path)
    project.visibility = visibility
    project.namespace = {"kind": "group"}
    project.members_all.get.side_effect = None
    project.members_all.get.return_value = MagicMock(access_level=access)
    client.projects.get.return_value = project
    if matches:
        repo = gitlab.verify_private_course_repository(
            f"{gitlab.web_base_url}/{address}.git", "namespace/course", parent_id, "1"
        )
        assert repo.id == "57"
        assert repo.path == actual_path
        assert repo.url == f"{gitlab.web_base_url}/{actual_path}"
    else:
        with pytest.raises(RmsApiException):
            gitlab.verify_private_course_repository(address, "namespace/course", parent_id, "1")
    client.projects.create.assert_not_called()
