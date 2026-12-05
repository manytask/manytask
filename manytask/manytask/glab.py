from __future__ import annotations

import json
import logging
import re
import time
from base64 import b64decode, b64encode
from dataclasses import dataclass
from hashlib import sha256
from http import HTTPStatus
from pathlib import Path
from typing import Any, Optional, Union
from urllib.parse import urlsplit

import gitlab
import gitlab.const
import gitlab.v4.objects
import requests
import yaml
from authlib.integrations.flask_client import OAuth
from gitlab.exceptions import GitlabAuthenticationError, GitlabCreateError, GitlabGetError

from .abstract import AuthApi, AuthenticatedUser, RmsApi, RmsApiException, RmsUser
from .course import CourseRepository, ProtectedBranchSettings
from .utils.generic import check_oauth_authenticated

logger = logging.getLogger(__name__)

_PROTECTED_BRANCH_ATTEMPTS = 3
_PROTECTED_BRANCH_RETRY_DELAY = 5.0
_FORK_IMPORT_TIMEOUT = 60.0
_MIN_GITLAB_VERSION = (18, 7)

_ACCESS_LEVEL_MAP: dict[str, int] = {
    "no_access": gitlab.const.AccessLevel.NO_ACCESS,
    "developer": gitlab.const.AccessLevel.DEVELOPER,
    "maintainer": gitlab.const.AccessLevel.MAINTAINER,
}

COURSE_TEMPLATE_ROOT_FILES = (
    ".checker.yml",
    ".gitignore",
    ".gitlab-ci.yml",
    ".manytask.yml",
    ".releaser-ci.yml",
    "README.md",
    "base.docker",
    "pyproject.toml",
    "testenv.docker",
)


def _default_course_template_dir() -> Path:
    component_dir = Path(__file__).resolve().parents[1]
    bundled = component_dir / "course-template"
    return bundled if bundled.is_dir() else component_dir.parent / "course-template"


def _course_template_profile_paths(profile_dir: Path) -> list[Path]:
    paths = []
    for path in sorted(profile_dir.rglob("*")):
        relative_parts = path.relative_to(profile_dir).parts
        if any(part.startswith(".") or part == "__pycache__" for part in relative_parts[:-1]):
            continue
        if path.name.startswith(".") and path.name not in {".group.yml", ".task.yml"}:
            continue
        if path.suffix in {".pyc", ".pyo"}:
            continue
        if path.is_file():
            paths.append(path)
    return paths


def _validate_and_convert_user_id(user_id: str) -> int:
    """Validate and convert a string user ID to integer for GitLab API calls.

    :param user_id: String user ID (should be convertible to integer)
    :return: Integer user ID
    :raises: ValueError if the string cannot be converted to integer
    """
    try:
        return int(user_id)
    except ValueError:
        raise ValueError(f"GitLab user ID must be convertible to integer, got: {user_id}")


def _make_public_repo_params(project_name: str, namespace_id: int) -> dict[str, Any]:
    return {
        "name": project_name,
        "path": project_name,
        "namespace_id": namespace_id,
        "visibility": "public",
        "merge_requests_access_level": "disabled",
        "public_jobs": False,
        "shared_runners_enabled": True,
        "auto_devops_enabled": False,
        "initialize_with_readme": True,
    }


def _make_students_group_params(short_name: str) -> dict[str, Any]:
    return {
        "name": short_name,
        "path": short_name,
        "visibility": "private",
        "lfs_enabled": True,
        "shared_runners_enabled": True,
    }


@dataclass
class GitLabConfig:
    """Configuration for GitLab API connection and course settings."""

    base_url: str
    admin_token: str
    verify_ssl: bool = True
    dry_run: bool = False
    web_base_url: str | None = None
    course_template_dir: Path | None = None


class GitLabApi(RmsApi, AuthApi):
    def __init__(
        self,
        config: GitLabConfig,
    ):
        """Initialize GitLab API client with configuration.

        :param config: GitLabConfig instance containing all necessary settings
        """
        self.dry_run = config.dry_run
        self._base_url = config.base_url
        self.web_base_url = config.web_base_url or config.base_url
        self._course_template_dir = config.course_template_dir or _default_course_template_dir()
        self._verify_ssl = config.verify_ssl
        self._gitlab = gitlab.Gitlab(self.base_url, private_token=config.admin_token, ssl_verify=config.verify_ssl)

    def check_server_version(self) -> None:
        minimum = ".".join(map(str, _MIN_GITLAB_VERSION))
        try:
            metadata = self._gitlab.http_get("/version", timeout=10)
        except (gitlab.GitlabError, requests.RequestException) as exc:
            raise RuntimeError(
                f"Could not verify GitLab {minimum} or later at startup. "
                "Check GITLAB_URL, GITLAB_ADMIN_TOKEN and connectivity to the GitLab API."
            ) from exc

        version = metadata.get("version") if isinstance(metadata, dict) else None
        match = re.fullmatch(r"(\d+)\.(\d+)\.\d+(?:[-+][\w.+-]+)?", version) if isinstance(version, str) else None
        if not match:
            raise RuntimeError(
                f"GitLab /version returned an unrecognized version. Manytask requires GitLab {minimum}+."
            )
        if tuple(map(int, match.groups())) < _MIN_GITLAB_VERSION:
            raise RuntimeError(
                f"Found GitLab {version}. Upgrade GitLab to {minimum} or later before starting Manytask "
                "so students with the Planner role can read private course repositories."
            )

    def register_new_user(
        self,
        username: str,
        firstname: str,
        lastname: str,
        email: str,
        password: str,
    ) -> RmsUser:
        logger.info("Creating new GitLab user username=%s email=%s", username, email)
        try:
            name = f"{firstname} {lastname}"
            new_user = self._gitlab.users.create(
                {
                    "email": email,
                    "username": username,
                    "name": name,
                    "external": False,
                    "password": password,
                    "skip_confirmation": True,
                }
            )
            logger.info("GitLab user created successfully id=%s username=%s", new_user.id, username)
            return RmsUser(id=str(new_user.id), username=username, name=name)
        except Exception:
            logger.error("Failed to create GitLab user username=%s email=%s", username, email, exc_info=True)
            raise

    def _get_group_by_name(self, group_name: str) -> gitlab.v4.objects.Group:
        try:
            return self._gitlab.groups.get(group_name)
        except (GitlabGetError, AttributeError):
            logger.debug("Direct group access failed, trying search method")

        short_group_name = group_name.split("/")[-1]
        group_name_with_spaces = " / ".join(group_name.split("/"))

        try:
            return next(
                group
                for group in self._gitlab.groups.list(get_all=True, search=group_name)
                if group.name == short_group_name and group.full_name == group_name_with_spaces
            )
        except StopIteration:
            raise RuntimeError(f"Unable to find group {group_name}")

    def _get_project_by_name(self, project_name: str) -> gitlab.v4.objects.Project:
        short_project_name = project_name.split("/")[-1]
        logger.debug("Searching for project project_name=%s", project_name)
        try:
            return next(
                project
                for project in self._gitlab.projects.list(get_all=True, search=short_project_name)
                if project.path_with_namespace == project_name
            )
        except StopIteration:
            raise RuntimeError(f"Unable to find project {project_name}")

    def get_group_path_by_id(self, group_id: int) -> Optional[str]:
        """Get the full path of a GitLab group by its ID.

        Args:
            group_id: GitLab group ID

        Returns:
            Full path of the group (e.g., 'hse-namespace/test-course') or None if not found
        """
        try:
            group = self._gitlab.groups.get(group_id)
            return getattr(group, "full_path", None)
        except GitlabGetError:
            logger.warning("Group with ID %s not found", group_id)
            return None

    def create_public_repo(self, course_group: str, course_public_repo: str) -> None:
        logger.info("Creating public repo course_group=%s repo=%s", course_group, course_public_repo)
        group = self._get_group_by_name(course_group)
        project_name = course_public_repo.split("/")[-1]

        try:
            project = self._gitlab.projects.get(course_public_repo)
        except GitlabGetError as exc:
            if exc.response_code != HTTPStatus.NOT_FOUND:
                raise
        else:
            if project.path_with_namespace != course_public_repo:
                raise RmsApiException("GitLab redirected the reserved public path to another project")
            logger.info("Project %s already exists", course_public_repo)
            if project.merge_requests_access_level != "disabled" or project.public_jobs:
                project.merge_requests_access_level = "disabled"
                project.public_jobs = False
                project.save()
            return

        self._gitlab.projects.create(_make_public_repo_params(project_name, group.id))
        logger.info("Public repo %s created successfully", course_public_repo)

    def create_private_repo(
        self,
        course_group: str,
        repo_path: str,
        public_repo: str,
        students_group: str,
        course_name: str,
        template_language: str | None = None,
        *,
        provisioning_id: str | None = None,
    ) -> None:
        """Create a private project and optionally initialize it from a maintained language profile."""
        group = self._get_group_by_name(course_group)
        full_path = f"{course_group}/{repo_path}"
        marker = f"Manytask course setup {provisioning_id}" if provisioning_id else None
        project = self._find_pending_private_project(full_path, marker)
        template_files = (
            self._get_course_template_files(template_language, full_path, public_repo, students_group, course_name)
            if template_language is not None
            else []
        )
        if project is None:
            project = self._create_private_project(group, repo_path, marker)

        try:
            self._configure_registry_credentials(project, group, marker=marker)
            if template_files:
                self._initialize_private_template(project, template_files, template_language, marker)
        except Exception:
            if marker is None:
                project.delete()
            raise

    def _find_pending_private_project(self, path: str, marker: str | None) -> gitlab.v4.objects.Project | None:
        for project in self._gitlab.projects.list(get_all=True, search=path.rsplit("/", 1)[-1]):
            if project.path_with_namespace != path:
                continue
            if marker is not None and project.description == marker and project.visibility == "private":
                return self._gitlab.projects.get(project.id)
            raise RmsApiException(f"Private repository {path} already exists")
        return None

    def _create_private_project(
        self, group: gitlab.v4.objects.Group, repo_path: str, marker: str | None
    ) -> gitlab.v4.objects.Project:
        *subgroups, name = repo_path.split("/")
        for segment in subgroups:
            subgroup_path = f"{group.full_path}/{segment}"
            try:
                group = self._get_group_by_name(subgroup_path)
            except RuntimeError:
                group = self._gitlab.groups.create(
                    {"name": segment, "path": segment, "parent_id": group.id, "visibility": "private"}
                )
        params = {
            "name": name,
            "path": name,
            "namespace_id": group.id,
            "visibility": "private",
            "initialize_with_readme": True,
            "auto_devops_enabled": False,
        }
        if marker is not None:
            params["description"] = marker
        return self._gitlab.projects.create(params)

    def _initialize_private_template(
        self,
        project: gitlab.v4.objects.Project,
        template_files: list[dict[str, str]],
        language: str | None,
        marker: str | None,
    ) -> None:
        branch = project.default_branch or "main"
        message = f"Initialize {language} course from template"
        if marker is not None:
            message = f"{message}\n\n{marker}"
            if project.commits.get(branch).message.rstrip() == message:
                return
        for action in template_files:
            if action["file_path"] == "README.md":
                action["action"] = "update"
        project.commits.create({"branch": branch, "commit_message": message, "actions": template_files})

    def _configure_registry_credentials(
        self,
        project: gitlab.v4.objects.Project,
        course_group: gitlab.v4.objects.Group,
        *,
        marker: str | None = None,
    ) -> None:
        """Create and distribute registry credentials for a newly created course repository."""
        token_name = marker if marker is not None else "manytask-registry"
        if marker is not None and self._registry_credentials_configured(project, course_group, token_name):
            return
        deploy_token = project.deploytokens.create(
            {
                "name": token_name,
                "scopes": ["read_registry", "write_registry"],
            }
        )
        username = deploy_token.username
        token = deploy_token.token
        if not isinstance(username, str) or not isinstance(token, str):
            raise RmsApiException("GitLab did not return credentials for the registry deploy token")

        auth = b64encode(f"{username}:{token}".encode("utf-8")).decode("ascii")
        docker_auth_config = json.dumps({"auths": {self._registry_host(): {"auth": auth}}}, separators=(",", ":"))
        course_group.variables.create({"key": "DOCKER_AUTH_CONFIG", "value": docker_auth_config})
        logger.info("Configured registry credentials for private course repository")

    def _registry_credentials_configured(
        self, project: gitlab.v4.objects.Project, group: gitlab.v4.objects.Group, token_name: str
    ) -> bool:
        try:
            variable = group.variables.get("DOCKER_AUTH_CONFIG")
        except GitlabGetError as exc:
            if exc.response_code != HTTPStatus.NOT_FOUND:
                raise
            return False

        for token in project.deploytokens.list(get_all=True):
            if token.name != token_name:
                continue
            prefix = f"{token.username}:".encode()
            try:
                encoded = json.loads(variable.value)["auths"][self._registry_host()]["auth"]
                if b64decode(encoded, validate=True).startswith(prefix):
                    return True
            except (TypeError, ValueError, KeyError):
                break
        raise RmsApiException("The course group already has different registry credentials")

    def _registry_host(self) -> str:
        host = urlsplit(self.web_base_url).hostname
        if host is None:
            raise RmsApiException(f"GitLab web URL has no hostname: {self.web_base_url}")
        return f"{host}:5050"

    def _get_course_template_files(
        self, language: str, private_repo: str, public_repo: str, students_group: str, course_name: str
    ) -> list[dict[str, str]]:
        if language not in {"python", "cpp", "bash", "go", "rust"}:
            raise ValueError(f"Unsupported course template language: {language}")
        template_dir = self._course_template_dir
        profile_dir = template_dir / language
        if not template_dir.is_dir():
            raise RmsApiException("Course template files are missing from this Manytask installation")
        if not profile_dir.is_dir():
            raise RmsApiException(f"Course template has no {language} profile")

        paths = [template_dir / name for name in COURSE_TEMPLATE_ROOT_FILES]
        paths.extend(_course_template_profile_paths(profile_dir))
        missing = [path.name for path in paths if not path.is_file() or path.is_symlink()]
        if missing:
            raise RmsApiException(f"Course template files are missing or invalid: {', '.join(missing)}")
        if not any(path.parent == profile_dir for path in paths):
            raise RmsApiException(f"Course template has no {language} profile files")

        contents = [(path.relative_to(template_dir).as_posix(), path.read_bytes()) for path in paths]
        digest = sha256()
        for path, content in contents:
            digest.update(path.encode("utf-8") + b"\0" + content + b"\0")
        revision = digest.hexdigest()[:12]

        actions: list[dict[str, str]] = []
        for path, content in contents:
            if path == "README.md":
                actions.append(
                    {
                        "action": "create",
                        "file_path": path,
                        "content": (
                            f"# {course_name}\n\n"
                            f"Initialized from the Manytask course template (snapshot `{revision}`).\n\n"
                            f"Selected language: {language}. Review `.manytask.yml`, `.checker.yml`, "
                            "and CI settings before releasing tasks.\n"
                        ),
                    }
                )
            elif path in {".manytask.yml", ".checker.yml", ".releaser-ci.yml", ".gitlab-ci.yml", "pyproject.toml"}:
                configured = self._configure_course_template_file(
                    path, content.decode("utf-8"), language, private_repo, public_repo, students_group, course_name
                )
                actions.append({"action": "create", "file_path": path, "content": configured})
            else:
                actions.append(
                    {
                        "action": "create",
                        "file_path": path,
                        "content": b64encode(content).decode("ascii"),
                        "encoding": "base64",
                    }
                )
        logger.info("Using bundled course template snapshot %s", revision)
        return actions

    def _configure_course_template_file(
        self,
        path: str,
        content: str,
        language: str,
        private_repo: str,
        public_repo: str,
        students_group: str,
        course_name: str,
    ) -> str:
        if path == ".manytask.yml":
            config = yaml.safe_load(content)
            config["settings"]["course_name"] = course_name
            config["settings"]["gitlab_base_url"] = self.web_base_url
            config["settings"]["public_repo"] = public_repo
            config["settings"]["students_group"] = students_group
            config["ui"]["task_url_template"] = (
                f"{self.web_base_url}/{students_group}/$USER_NAME/$GROUP_NAME/$TASK_NAME"
            )
            config["deadlines"]["schedule"] = [
                group for group in config["deadlines"]["schedule"] if group["group"] == language
            ]
            if not config["deadlines"]["schedule"]:
                raise RmsApiException(f"Course template has no {language} schedule")
            config["ui"]["links"]["Source repo"] = f"{self.web_base_url}/{private_repo}"
            return yaml.safe_dump(config, sort_keys=False)
        if path == ".checker.yml":
            config = yaml.safe_load(content)
            config["export"]["destination"] = f"{self.web_base_url}/{public_repo}"
            return yaml.safe_dump(config, sort_keys=False)
        if path == ".releaser-ci.yml":
            base_url = urlsplit(self.web_base_url)
            return content.replace('COURSE_NAME: "sandbox"', f'COURSE_NAME: "{course_name}"').replace(
                "https://oauth2:${GITLAB_API_TOKEN}@gitlab.manytask.org/sandbox/public.git",
                f"{base_url.scheme}://oauth2:${{GITLAB_API_TOKEN}}@{base_url.netloc}/{public_repo}.git",
            )
        if path == "pyproject.toml":
            return content.replace('name = "manytask-sandbox"', f'name = "manytask-{course_name}"').replace(
                'description = "Sandbox course template for manytask"',
                f'description = "Course {course_name} for Manytask"',
            )
        return (
            content.replace(
                "gitlab.manytask.org:5050/sandbox/private/testenv-image",
                f"{self._registry_host()}/{private_repo}/testenv-image",
            )
            .replace("sandbox/public", public_repo)
            .replace("sandbox/private", private_repo)
        )

    def verify_private_course_repository(
        self, repository_address: str, course_group: str, parent_group_id: int | None, rms_user_id: str
    ) -> CourseRepository:
        base = self.web_base_url.rstrip("/")
        address = repository_address.strip()
        path = address.removeprefix(f"{base}/").rstrip("/").removesuffix(".git")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*(/[a-zA-Z0-9][a-zA-Z0-9._-]*)+", path):
            raise RmsApiException("Enter a repository URL from this GitLab instance or its full project path")
        if not path.startswith(f"{course_group}/"):
            raise RmsApiException("The private repository must belong to the course group")

        try:
            group = self._gitlab.groups.get(course_group)
            project = self._gitlab.projects.get(path)
            member = project.members_all.get(_validate_and_convert_user_id(rms_user_id))
        except GitlabGetError as exc:
            raise RmsApiException("The private repository or your GitLab membership could not be verified") from exc

        if (
            group.full_path != course_group
            or group.parent_id != parent_group_id
            or project.path_with_namespace != path
            or project.namespace["kind"] != "group"
            or project.visibility != "private"
        ):
            raise RmsApiException("The private repository must belong to the selected course group and namespace")
        if member.access_level < gitlab.const.AccessLevel.MAINTAINER:
            raise RmsApiException("GitLab Maintainer access is required to attach the private repository")
        return CourseRepository(id=str(project.id), path=path, url=f"{base}/{path}")

    def create_students_group(
        self, course_students_group: str, parent_group_id: int | None = None
    ) -> gitlab.v4.objects.Group | None:
        """Create a students group for a course.

        :param course_students_group: Full path to the students group (e.g., "namespace/course/students-2025-fall")
        :param parent_group_id: Optional parent group ID. If provided, creates as subgroup.
        If None, creates top-level group.
        :return: The created group object, or None if group already exists
        """
        try:
            return self._get_group_by_name(course_students_group)
        except RuntimeError:
            pass

        short_name = course_students_group.split("/")[-1]

        group_data = _make_students_group_params(short_name)

        if parent_group_id:
            group_data["parent_id"] = parent_group_id

        try:
            created_group = self._gitlab.groups.create(group_data)
            return self._gitlab.groups.get(created_group.id)
        except GitlabCreateError as e:
            if "already been taken" in str(e) or "already exists" in str(e).lower():
                logger.warning(
                    "Group %s already exists (detected during creation). Trying to find it...", course_students_group
                )

                if parent_group_id:
                    try:
                        parent_group = self._gitlab.groups.get(parent_group_id)
                        subgroups = parent_group.subgroups.list(get_all=True)
                        short_name = course_students_group.split("/")[-1]

                        for subgroup in subgroups:
                            if short_name in {subgroup.name, subgroup.path}:
                                logger.info(
                                    "Found existing students group %s through parent subgroups with id=%s",
                                    course_students_group,
                                    subgroup.id,
                                )
                                return self._gitlab.groups.get(subgroup.id)
                    except Exception as subgroup_error:
                        logger.debug("Failed to find group through parent subgroups: %s", str(subgroup_error))

                try:
                    return self._get_group_by_name(course_students_group)
                except RuntimeError:
                    logger.error(
                        "Group %s should exist but cannot be found. This may indicate a GitLab indexing delay.",
                        course_students_group,
                    )
                    raise RuntimeError(
                        f"Group {course_students_group} creation failed: "
                        f"group already exists but cannot be retrieved. Please try again in a moment."
                    )
            raise

    def provisioning_resource_id(self, path: str, *, is_group: bool) -> str | None:
        try:
            if is_group:
                group = self._gitlab.groups.get(path)
                return str(group.id) if group.full_path == path else None
            project = self._gitlab.projects.get(path)
            return str(project.id) if project.path_with_namespace == path else None
        except GitlabGetError as exc:
            if exc.response_code != HTTPStatus.NOT_FOUND:
                raise
            return None

    def configure_course_manytask_token(
        self,
        public_repo: str,
        students_group: str,
        token: str,
        private_repo: str | None = None,
        *,
        resume: bool = False,
    ) -> None:
        """Install the course token as a hidden, masked CI variable on its GitLab resources."""
        variable = {"key": "MANYTASK_TOKEN", "value": token, "masked": True, "masked_and_hidden": True}
        if private_repo is not None:
            self._set_course_ci_variable(self._get_project_by_name(private_repo).variables, variable, resume=resume)
        self._set_course_ci_variable(self._get_project_by_name(public_repo).variables, variable, resume=resume)
        self._set_course_ci_variable(self._get_group_by_name(students_group).variables, variable, resume=resume)

    @staticmethod
    def _set_course_ci_variable(manager: Any, variable: dict[str, Any], *, resume: bool) -> None:
        if resume:
            try:
                existing = manager.get(variable["key"])
            except GitlabGetError as exc:
                if exc.response_code != HTTPStatus.NOT_FOUND:
                    raise
            else:
                if existing.value != variable["value"] or not existing.masked or not existing.hidden:
                    raise RmsApiException("An RMS resource already has a different course token")
                return
        manager.create(variable.copy())

    def create_namespace_group(self, name: str, path: str, description: str | None = None) -> int:
        """Create a top-level GitLab group for a namespace.

        :param name: Display name of the group
        :param path: URL path/slug for the group
        :param description: Optional description for the group
        :return: GitLab group ID
        :raises: RuntimeError if group with this path already exists
        """
        logger.info("Creating namespace group name=%s path=%s", name, path)

        for group in self._gitlab.groups.list(get_all=True, search=path):
            if group.path == path:
                logger.warning("Group with path %s already exists", path)
                return group.id

        group_data = {
            "name": name,
            "path": path,
            "visibility": "private",
            "lfs_enabled": True,
            "shared_runners_enabled": True,
        }

        if description:
            group_data["description"] = description

        created_group = self._gitlab.groups.create(group_data)
        logger.info("Namespace group %s created successfully with id=%s", path, created_group.id)

        return created_group.id

    def add_user_to_namespace_group(self, gitlab_group_id: int, rms_id: str) -> None:
        """Add a user to a GitLab namespace group with Maintainer access.

        :param gitlab_group_id: GitLab group ID
        :param rms_id: RMS user ID
        """
        logger.info("Adding user_id=%s to GitLab group id=%s as Maintainer", rms_id, gitlab_group_id)
        gitlab_user_id = _validate_and_convert_user_id(rms_id)

        try:
            group = self._gitlab.groups.get(gitlab_group_id)

            try:
                existing_member = group.members.get(gitlab_user_id)
                logger.info(
                    "User id=%s is already a member of group id=%s with access level %s",
                    rms_id,
                    gitlab_group_id,
                    existing_member.access_level,
                )
                if existing_member.access_level < gitlab.const.AccessLevel.MAINTAINER:
                    existing_member.access_level = gitlab.const.AccessLevel.MAINTAINER
                    existing_member.save()
                    logger.info("Updated user id=%s access level to Maintainer", rms_id)
            except GitlabGetError:
                group.members.create(
                    {
                        "user_id": gitlab_user_id,
                        "access_level": gitlab.const.AccessLevel.MAINTAINER,
                    }
                )
                logger.info("User id=%s added to GitLab group id=%s as Maintainer", gitlab_user_id, gitlab_group_id)

        except GitlabGetError as e:
            logger.error("Failed to get GitLab group id=%s: %s", gitlab_group_id, str(e))
            raise RuntimeError(f"Failed to get GitLab group {gitlab_group_id}: {str(e)}")

    def remove_user_from_namespace_group(self, gitlab_group_id: int, rms_id: str) -> None:
        """Remove a user from a GitLab namespace group.

        :param gitlab_group_id: GitLab group ID
        :param rms_id: RMS user ID
        """
        logger.info("Removing user_id=%s from GitLab group id=%s", rms_id, gitlab_group_id)
        gitlab_user_id = _validate_and_convert_user_id(rms_id)

        try:
            group = self._gitlab.groups.get(gitlab_group_id)

            try:
                group.members.get(gitlab_user_id)
                group.members.delete(gitlab_user_id)
                logger.info("User id=%s removed from GitLab group id=%s", gitlab_user_id, gitlab_group_id)
            except GitlabGetError:
                logger.warning(
                    "User id=%s is not a member of group id=%s, skipping removal",
                    gitlab_user_id,
                    gitlab_group_id,
                )

        except GitlabGetError as e:
            logger.error("Failed to get GitLab group id=%s: %s", gitlab_group_id, str(e))
            raise RuntimeError(f"Failed to get GitLab group {gitlab_group_id}: {str(e)}")

    def create_course_group(self, parent_group_id: int | None, course_name: str, course_slug: str) -> int:
        """Create a GitLab subgroup for a course inside a namespace group.

        :param parent_group_id: GitLab ID of the parent namespace group
        :param course_name: Display name for the course
        :param course_slug: URL slug for the course (validated)
        :return: GitLab group ID of the created course group
        :raises: RuntimeError if group creation fails
        """
        logger.info(
            "Creating course group name=%s slug=%s under parent_group_id=%s",
            course_name,
            course_slug,
            parent_group_id,
        )

        try:
            if parent_group_id:
                parent_group = self._gitlab.groups.get(parent_group_id)
                subgroups = parent_group.subgroups.list(get_all=True, search=course_slug)
                groups = [self._gitlab.groups.get(sg.id) for sg in subgroups]
            else:
                groups = self._gitlab.groups.list(get_all=True, search=course_slug)

            for group in groups:
                if group.path == course_slug and group.parent_id == parent_group_id:
                    logger.warning("The course group already exists for %s", course_slug)
                    return group.id

            group_data = {
                "name": course_slug,
                "path": course_slug,
                "visibility": "private",
                "lfs_enabled": True,
                "shared_runners_enabled": True,
            }

            if parent_group_id is not None:
                group_data["parent_id"] = parent_group_id

            created_group = self._gitlab.groups.create(group_data)
            logger.info(
                "Course group %s created successfully with id=%s under parent_id=%s",
                course_slug,
                created_group.id,
                parent_group_id,
            )

            return created_group.id

        except Exception as e:
            logger.error(
                "Failed to create course group slug=%s under parent_id=%s: %s",
                course_slug,
                parent_group_id,
                str(e),
            )
            raise RuntimeError(f"Failed to create course group {course_slug}: {str(e)}")

    def delete_group(self, group_id: int) -> None:
        """Delete a GitLab group.

        :param group_id: GitLab group ID to delete
        """
        logger.info("Deleting GitLab group id=%s", group_id)

        try:
            group = self._gitlab.groups.get(group_id)
            group.delete()
            logger.info("GitLab group id=%s deleted successfully", group_id)
        except GitlabGetError as e:
            logger.warning("Failed to delete GitLab group id=%s: %s (may not exist)", group_id, str(e))
        except Exception as e:
            logger.error("Unexpected error deleting GitLab group id=%s: %s", group_id, str(e))

    def delete_project(self, project_id: int) -> None:
        """Delete a GitLab project.

        :param project_id: GitLab project ID to delete
        """
        logger.info("Deleting GitLab project id=%s", project_id)

        try:
            project = self._gitlab.projects.get(project_id)
            project.delete()
            logger.info("GitLab project id=%s deleted successfully", project_id)
        except GitlabGetError as e:
            logger.warning("Failed to delete GitLab project id=%s: %s (may not exist)", project_id, str(e))
        except Exception as e:
            logger.error("Unexpected error deleting GitLab project id=%s: %s", project_id, str(e))

    def check_project_exists(self, project_name: str, project_group: str) -> bool:
        gitlab_project_path = f"{project_group}/{project_name}"
        logger.info("Checking if project exists path=%s", gitlab_project_path)

        try:
            project = self._gitlab.projects.get(gitlab_project_path)
        except GitlabAuthenticationError as e:
            logger.error(
                "GitLab authentication error while checking project existence: %s. "
                "Please check GITLAB_ADMIN_TOKEN in .env file.",
                str(e),
                exc_info=True,
            )
            raise RmsApiException(f"GitLab authentication failed: {str(e)}") from e
        except GitlabGetError as e:
            if e.response_code != HTTPStatus.NOT_FOUND:
                raise
            logger.info("Project %s exists=False", gitlab_project_path)
            return False

        # GitLab can redirect a path scheduled for deletion to its renamed project.
        exists = project.path_with_namespace == gitlab_project_path
        logger.info("Project %s exists=%s", gitlab_project_path, exists)
        return exists

    def check_user_has_repo_access(
        self,
        rms_user_id: str,
        project_name: str,
        project_group: str,
    ) -> bool:
        project = self._gitlab.projects.get(f"{project_group}/{project_name}")
        try:
            project.members_all.get(rms_user_id)
            return True
        except GitlabGetError:
            return False

    def list_group_projects(self, group_path: str) -> list[str]:
        group = self._get_group_by_name(group_path)
        return [project.path_with_namespace for project in group.projects.list(get_all=True)]

    def _protected_branch_matches(
        self, protected_branch: gitlab.v4.objects.ProjectProtectedBranch, desired: ProtectedBranchSettings
    ) -> bool:
        push_access_levels = protected_branch.push_access_levels or []
        merge_access_levels = protected_branch.merge_access_levels or []
        push_level = push_access_levels[0]["access_level"] if push_access_levels else None
        merge_level = merge_access_levels[0]["access_level"] if merge_access_levels else None
        return (
            push_level == _ACCESS_LEVEL_MAP[desired.push_access_level]
            and merge_level == _ACCESS_LEVEL_MAP[desired.merge_access_level]
            and bool(getattr(protected_branch, "allow_force_push", False)) == desired.allow_force_push
        )

    def _create_protected_branch(self, project: gitlab.v4.objects.Project, desired: ProtectedBranchSettings) -> None:
        data = {
            "name": desired.name,
            "push_access_level": _ACCESS_LEVEL_MAP[desired.push_access_level],
            "merge_access_level": _ACCESS_LEVEL_MAP[desired.merge_access_level],
            "allow_force_push": desired.allow_force_push,
        }
        # GitLab protects the default branch asynchronously after a fork, so it can appear between our
        # list and create; re-read and re-apply after a pause instead of failing the whole enrollment
        for attempt in range(_PROTECTED_BRANCH_ATTEMPTS):
            try:
                project.protectedbranches.create(data)
                return
            except GitlabCreateError as e:
                if "already exists" not in str(e) or attempt == _PROTECTED_BRANCH_ATTEMPTS - 1:
                    raise
            time.sleep(_PROTECTED_BRANCH_RETRY_DELAY)
            existing = project.protectedbranches.get(desired.name)
            if self._protected_branch_matches(existing, desired):
                return
            existing.delete()

    @staticmethod
    def _fork_imported(project: gitlab.v4.objects.Project) -> bool:
        return getattr(project, "import_status", "none") in ("finished", "none")

    def _wait_fork_imported(
        self, project: gitlab.v4.objects.Project, timeout: float = _FORK_IMPORT_TIMEOUT
    ) -> gitlab.v4.objects.Project:
        deadline = time.monotonic() + timeout
        while not self._fork_imported(project) and time.monotonic() < deadline:
            time.sleep(1)
            project = self._gitlab.projects.get(project.id)
        if not self._fork_imported(project):
            logger.warning(
                "Fork import of %s still %s after %ss", project.path_with_namespace, project.import_status, timeout
            )
        return project

    def ensure_project_settings(
        self,
        project: Union[str, gitlab.v4.objects.Project],
        ci_config_path: str,
        protected_branches: list[ProtectedBranchSettings],
        *,
        enable_merge_requests: bool = False,
    ) -> bool:
        if isinstance(project, str):
            project = self._gitlab.projects.get(project)

        changed = False

        if project.ci_config_path != ci_config_path:
            project.ci_config_path = ci_config_path
            changed = True
        # GitLab copies merge request visibility from the public repository when it creates a fork.
        if enable_merge_requests and project.merge_requests_access_level == "disabled":
            project.merge_requests_access_level = "private"
            changed = True
        if changed:
            project.save()

        existing_by_name = {branch.name: branch for branch in project.protectedbranches.list(get_all=True)}
        desired_by_name = {branch.name: branch for branch in protected_branches}

        for name, existing_branch in existing_by_name.items():
            desired = desired_by_name.get(name)
            if desired is None or not self._protected_branch_matches(existing_branch, desired):
                existing_branch.delete()
                changed = True

        for name, desired in desired_by_name.items():
            matching_existing = existing_by_name.get(name)
            if matching_existing is None or not self._protected_branch_matches(matching_existing, desired):
                self._create_protected_branch(project, desired)
                changed = True

        logger.info("Ensured RMS settings for project=%s changed=%s", project.path_with_namespace, changed)
        return changed

    def create_project(
        self,
        rms_user: RmsUser,
        course_students_group: str,
        course_public_repo: str,
        ci_config_path: str,
        protected_branches: list[ProtectedBranchSettings],
    ) -> None:
        logger.info("Creating project for user=%s in group=%s", rms_user.username, course_students_group)

        course_group_path = "/".join(course_students_group.split("/")[:-1])

        try:
            course_group = self._get_group_by_name(course_group_path)
        except RuntimeError:
            logger.error("Course group %s not found. Cannot create student project.", course_group_path)
            raise RuntimeError(
                f"Course group {course_group_path} not found. Please ensure the course is properly set up."
            )

        students_group = None
        try:
            students_group = self._get_group_by_name(course_students_group)
        except RuntimeError:
            logger.warning("Students group %s not found. Creating it now...", course_students_group)
            students_group = self.create_students_group(course_students_group, parent_group_id=course_group.id)
            if students_group is None:
                try:
                    students_group = self._get_group_by_name(course_students_group)
                except RuntimeError:
                    logger.error("Failed to retrieve students group %s after creation", course_students_group)
                    raise RuntimeError(
                        f"Failed to create or retrieve students group {course_students_group}. Please try again."
                    )

        gitlab_project_path = f"{course_students_group}/{rms_user.username}"
        logger.info("Gitlab project path: %s", gitlab_project_path)

        for project in self._gitlab.projects.list(get_all=True, search=rms_user.username):
            # Because of implicit conversion
            # TODO: make global problem solve
            if project.path_with_namespace == gitlab_project_path:
                logger.info("Project already exists for user=%s group=%s", rms_user.username, course_students_group)
                project = self._gitlab.projects.get(project.id)
                self._grant_student_access(rms_user, project, self._get_project_by_name(course_public_repo))
                self.ensure_project_settings(project, ci_config_path, protected_branches, enable_merge_requests=True)
                return

        course_public_project = self._get_project_by_name(course_public_repo)
        logger.debug("Forking repo %s for user=%s", course_public_project.path_with_namespace, rms_user.username)
        fork = course_public_project.forks.create(
            {
                "name": rms_user.username,
                "path": rms_user.username,
                "namespace_id": students_group.id,
                "forking_access_level": "disabled",
                # MR target self main
                "mr_default_target_self": True,
                # Enable shared runners
                # TODO: Relay on groups runners
                # "shared_runners_enabled": students_group.shared_runners_setting == "enabled",
                # Merge method to squash
                "merge_method": "squash",
                # Disable AutoDevOps
                "auto_devops_enabled": False,
            }
        )
        project = self._wait_fork_imported(self._gitlab.projects.get(fork.id))

        logger.info("Forked project created for user=%s repo=%s", rms_user.username, project.path_with_namespace)
        self._grant_student_access(rms_user, project, course_public_project)
        self.ensure_project_settings(project, ci_config_path, protected_branches, enable_merge_requests=True)

    def _grant_student_access(
        self,
        rms_user: RmsUser,
        project: gitlab.v4.objects.Project,
        course_public_project: gitlab.v4.objects.Project,
    ) -> None:
        user_id = _validate_and_convert_user_id(rms_user.id)
        for target, access_level in (
            (project, gitlab.const.AccessLevel.DEVELOPER),
            (course_public_project, gitlab.const.AccessLevel.PLANNER),
        ):
            try:
                existing_member = target.members_all.get(user_id)
            except GitlabGetError as ex:
                if ex.response_code != HTTPStatus.NOT_FOUND:
                    raise
            else:
                # Effective membership includes access inherited from parent groups.
                if existing_member.access_level >= access_level:
                    continue

            try:
                target.members.create({"user_id": user_id, "access_level": access_level})
                logger.info(
                    "Access %s granted on %s for user=%s", access_level, target.path_with_namespace, rms_user.username
                )
            except gitlab.GitlabCreateError as ex:
                if ex.response_code != HTTPStatus.CONFLICT:
                    raise
                # GitLab rejects POST when a direct member already exists, even at a lower level.
                if target.members_all.get(user_id).access_level < access_level:
                    target.members.update(user_id, {"access_level": access_level})

    def _construct_rms_user(
        self,
        user: dict[str, Any],
    ) -> RmsUser:
        return RmsUser(
            id=str(user["id"]),
            username=user["username"],
            name=user["name"],
        )

    def _get_rms_users_by_username(
        self,
        username: str,
    ) -> list[RmsUser]:
        logger.debug("Searching for users by username=%s", username)
        users = self._gitlab.users.list(get_all=True, username=username)
        return [self._construct_rms_user(user._attrs) for user in users]

    def get_rms_user_by_id(
        self,
        user_id: str,
    ) -> RmsUser:
        logger.info("Searching for user by id=%s", user_id)
        user_id_int = _validate_and_convert_user_id(user_id)
        user = self._gitlab.users.get(user_id_int)
        logger.info("User found id=%s username=%s", user.id, user.username)
        return self._construct_rms_user(user._attrs)

    def get_rms_user_by_username(
        self,
        username: str,
    ) -> RmsUser:
        logger.info("Searching for user by username=%s", username)
        potential_rms_users = self._get_rms_users_by_username(username)
        potential_rms_users = [rms_user for rms_user in potential_rms_users if rms_user.username == username]
        if len(potential_rms_users) == 0:
            logger.error("No users found username=%s", username)
            raise RmsApiException(f"No users found for username {username}")

        rms_user = potential_rms_users[0]
        logger.info("User found username=%s", rms_user.username)
        return rms_user

    def get_url_for_task_base(self, course_public_repo: str, default_branch: str) -> str:
        return f"{self.base_url}/{course_public_repo}/blob/{default_branch}"

    def get_url_for_repo(
        self,
        username: str,
        course_students_group: str,
    ) -> str:
        return f"{self.base_url}/{course_students_group}/{username}"

    def get_url_for_piplines(
        self,
        username: str,
        course_students_group: str,
    ) -> str:
        return f"{self.get_url_for_repo(username, course_students_group)}/pipelines"

    def _make_auth_request(self, token: str) -> requests.Response:
        headers = {"Authorization": f"Bearer {token}"}
        return requests.get(f"{self.base_url}/api/v4/user", headers=headers, verify=self._verify_ssl)

    def check_user_is_authenticated(
        self,
        oauth: OAuth,
        oauth_access_token: str,
        oauth_refresh_token: str,
    ) -> bool:
        return check_oauth_authenticated(
            self._make_auth_request,
            lambda: oauth.auth_provider.fetch_access_token(
                grant_type="refresh_token",
                refresh_token=oauth_refresh_token,
            ),
            oauth_access_token,
            oauth_refresh_token,
        )

    def get_authenticated_user(self, oauth_access_token: str) -> AuthenticatedUser:
        logger.debug("Fetching authenticated user via token")
        response = self._make_auth_request(oauth_access_token)
        response.raise_for_status()
        user = response.json()
        logger.info("Authenticated user retrieved id=%s username=%s", user["id"], user["username"])
        return AuthenticatedUser(id=user["id"], username=user["username"])
