from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

from .abstract import RmsApi, RmsApiException, RmsUser
from .course import CourseRepository, ProtectedBranchSettings


@dataclass
class MockRmsProject:
    name: str
    group: str
    visibility: str = "private"
    members: List[str] = field(default_factory=list)  # List of user IDs
    ci_variables: Dict[str, str] = field(default_factory=dict)
    provisioning_id: str | None = None


@dataclass
class MockRmsGroup:
    name: str
    projects: Dict[str, MockRmsProject] = field(default_factory=dict)
    members: List[str] = field(default_factory=list)
    ci_variables: Dict[str, str] = field(default_factory=dict)


class MockRmsApi(RmsApi):
    def __init__(self, base_url: str):
        self._base_url = base_url
        self.users: Dict[str, RmsUser] = {}
        self.users_by_username: Dict[str, RmsUser] = {}
        self.groups: Dict[str, MockRmsGroup] = {}
        self.projects: Dict[str, MockRmsProject] = {}  # key: "group/project"
        self.namespace_groups: Dict[str, int] = {}  # path -> group_id
        self.last_user: str = "-1"
        self.last_group_id: int = 0
        self.project_settings: Dict[str, Dict[str, Any]] = {}  # project_path -> {ci_config_path, protected_branches}

    @property
    def base_url(self) -> str:
        return self._base_url

    def register_new_user(
        self,
        username: str,
        firstname: str,
        lastname: str,
        email: str,
        password: str,
    ) -> RmsUser:
        if username in self.users_by_username:
            raise RmsApiException(f"User with username {username} already exists")

        user_id = str(max([int(k) for k in self.users.keys()] + [0]) + 1) if self.users else "1"
        user: RmsUser = RmsUser(id=str(user_id), username=username, name=f"{firstname} {lastname}")
        self.users[user_id] = user
        self.users_by_username[username] = user
        self.last_user = user_id
        return user

    def create_public_repo(
        self,
        course_group: str,
        course_public_repo: str,
    ) -> None:
        project_path = (
            course_public_repo
            if course_public_repo.startswith(f"{course_group}/")
            else f"{course_group}/{course_public_repo}"
        )
        if project_path in self.projects:
            return  # Already exists

        if course_group not in self.groups:
            self.groups[course_group] = MockRmsGroup(name=course_group)

        project = MockRmsProject(name=course_public_repo, group=course_group, visibility="public")
        self.projects[project_path] = project
        self.groups[course_group].projects[course_public_repo] = project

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
        full_path = f"{course_group}/{repo_path}"
        if full_path in self.projects:
            if provisioning_id is not None and self.projects[full_path].provisioning_id == provisioning_id:
                return
            raise RmsApiException(f"Private repository {full_path} already exists")
        if template_language is not None and template_language not in {"python", "cpp", "bash", "go", "rust"}:
            raise ValueError(f"Unsupported course template language: {template_language}")
        segments = repo_path.split("/")
        parent_group = course_group
        for segment in segments[:-1]:
            parent_group = f"{parent_group}/{segment}"
            self.groups.setdefault(parent_group, MockRmsGroup(name=segment))
        self.groups.setdefault(parent_group, MockRmsGroup(name=parent_group))
        project = MockRmsProject(name=segments[-1], group=parent_group, provisioning_id=provisioning_id)
        self.projects[full_path] = project
        self.groups[parent_group].projects[segments[-1]] = project

    def verify_private_course_repository(
        self, repository_address: str, course_group: str, parent_group_id: int | None, rms_user_id: str
    ) -> CourseRepository:
        path = repository_address.removeprefix(f"{self.base_url.rstrip('/')}/").rstrip("/").removesuffix(".git")
        project = self.projects.get(path)
        if (
            project is None
            or project.visibility != "private"
            or not path.startswith(f"{course_group}/")
            or rms_user_id not in project.members
        ):
            raise RmsApiException("The private repository or your membership could not be verified")
        return CourseRepository(id=path, path=path, url=f"{self.base_url.rstrip('/')}/{path}")

    def create_students_group(
        self,
        course_students_group: str,
        parent_group_id: int | None = None,
    ) -> Any:
        if course_students_group not in self.groups:
            self.groups[course_students_group] = MockRmsGroup(name=course_students_group)
        return self.groups[course_students_group]

    def provisioning_resource_id(self, path: str, *, is_group: bool) -> str | None:
        if is_group:
            return str(self.namespace_groups.get(path, path)) if path in self.groups else None
        return path if path in self.projects else None

    def configure_course_manytask_token(
        self,
        public_repo: str,
        students_group: str,
        token: str,
        private_repo: str | None = None,
        *,
        resume: bool = False,
    ) -> None:
        if private_repo is not None:
            self.projects[private_repo].ci_variables["MANYTASK_TOKEN"] = token
        self.projects[public_repo].ci_variables["MANYTASK_TOKEN"] = token
        self.groups[students_group].ci_variables["MANYTASK_TOKEN"] = token

    def create_namespace_group(
        self,
        name: str,
        path: str,
        description: str | None = None,
    ) -> int:
        if path in self.namespace_groups:
            raise RuntimeError(f"Group with path {path} already exists")

        self.last_group_id += 1
        group_id = self.last_group_id
        self.namespace_groups[path] = group_id
        self.groups[path] = MockRmsGroup(name=name)

        return group_id

    def add_user_to_namespace_group(self, gitlab_group_id: int, rms_id: str) -> None:
        """Add a user to a namespace group (mock implementation).

        :param gitlab_group_id: GitLab group ID
        :param rms_id: User ID to add
        """
        group_path = None
        for path, gid in self.namespace_groups.items():
            if gid == gitlab_group_id:
                group_path = path
                break

        if group_path is None:
            raise RuntimeError(f"Group with id {gitlab_group_id} not found")

        if rms_id not in self.groups[group_path].members:
            self.groups[group_path].members.append(rms_id)

    def remove_user_from_namespace_group(self, gitlab_group_id: int, rms_id: str) -> None:
        """Remove a user from a namespace group (mock implementation).

        :param gitlab_group_id: GitLab group ID
        :param rms_id: User ID to remove
        """
        group_path = None
        for path, gid in self.namespace_groups.items():
            if gid == gitlab_group_id:
                group_path = path
                break

        if group_path is None:
            raise RuntimeError(f"Group with id {gitlab_group_id} not found")

        if rms_id in self.groups[group_path].members:
            self.groups[group_path].members.remove(rms_id)

    def check_project_exists(
        self,
        project_name: str,
        project_group: str,
    ) -> bool:
        project_path = f"{project_group}/{project_name}"
        return project_path in self.projects

    def check_user_has_repo_access(
        self,
        rms_user_id: str,
        project_name: str,
        project_group: str,
    ) -> bool:
        return True

    def create_project(
        self,
        rms_user: RmsUser,
        course_students_group: str,
        course_public_repo: str,
        ci_config_path: str,
        protected_branches: List[ProtectedBranchSettings],
    ) -> None:
        project_path = f"{course_students_group}/{rms_user.username}"
        if project_path in self.projects:
            # Add user as member if not already
            if rms_user.id not in self.projects[project_path].members:
                self.projects[project_path].members.append(rms_user.id)
            self.ensure_project_settings(project_path, ci_config_path, protected_branches)
            return

        # Create project if it doesn't exist
        project = MockRmsProject(name=rms_user.username, group=course_students_group, visibility="private")
        project.members.append(rms_user.id)
        self.projects[project_path] = project

        # Add to group
        if course_students_group not in self.groups:
            self.groups[course_students_group] = MockRmsGroup(name=course_students_group)
        self.groups[course_students_group].projects[rms_user.username] = project

        self.ensure_project_settings(project_path, ci_config_path, protected_branches)

    def list_group_projects(self, group_path: str) -> List[str]:
        group = self.groups.get(group_path)
        if group is None:
            return []
        return [f"{group_path}/{name}" for name in group.projects]

    def ensure_project_settings(
        self,
        project: Any,
        ci_config_path: str,
        protected_branches: List[ProtectedBranchSettings],
    ) -> bool:
        project_path = project if isinstance(project, str) else f"{project.group}/{project.name}"
        desired = {
            "ci_config_path": ci_config_path,
            "protected_branches": [asdict(branch) for branch in protected_branches],
        }
        if self.project_settings.get(project_path) == desired:
            return False
        self.project_settings[project_path] = desired
        return True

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

    def get_rms_user_by_id(
        self,
        user_id: str,
    ) -> RmsUser:
        if user_id not in self.users:
            raise RmsApiException(f"User with id {user_id} not found")
        return self.users[user_id]

    def get_rms_user_by_username(
        self,
        username: str,
    ) -> RmsUser:
        if username not in self.users_by_username:
            raise RmsApiException(f"User with username {username} not found")
        return self.users_by_username[username]

    def create_course_group(
        self,
        parent_group_id: int | None,
        course_name: str,
        course_slug: str,
    ) -> int:
        """Create a course subgroup under a namespace group (mock implementation).

        :param parent_group_id: ID of parent namespace group (None for top-level)
        :param course_name: Display name for the course
        :param course_slug: URL slug for the course
        :return: Created group ID
        """
        if parent_group_id is None:
            course_group_path = course_slug
        else:
            parent_path = None
            for path, gid in self.namespace_groups.items():
                if gid == parent_group_id:
                    parent_path = path
                    break

            if parent_path is None:
                raise RuntimeError(f"Parent group with id {parent_group_id} not found")

            course_group_path = f"{parent_path}/{course_slug}"

        if course_group_path in self.namespace_groups:
            return self.namespace_groups[course_group_path]

        self.last_group_id += 1
        group_id = self.last_group_id
        self.namespace_groups[course_group_path] = group_id
        self.groups[course_group_path] = MockRmsGroup(name=course_slug)

        return group_id

    def delete_group(self, group_id: int) -> None:
        """Delete a group (mock implementation).

        :param group_id: Group ID to delete
        """
        group_path = None
        for path, gid in self.namespace_groups.items():
            if gid == group_id:
                group_path = path
                break

        if group_path:
            del self.namespace_groups[group_path]
            if group_path in self.groups:
                del self.groups[group_path]

    def delete_project(self, project_id: int) -> None:
        """Delete a project (mock implementation).

        In the mock, we use project paths as keys, so we'll need to track
        project IDs separately. For simplicity, we'll just not raise an error.

        :param project_id: Project ID to delete
        """
        pass

    def get_group_path_by_id(self, group_id: int) -> str | None:
        """Get the full path of a GitLab group by its ID (mock implementation).

        :param group_id: GitLab group ID
        :return: Full path of the group or None if not found
        """
        for path, gid in self.namespace_groups.items():
            if gid == group_id:
                return path
        return None
