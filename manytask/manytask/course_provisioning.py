import re
from dataclasses import dataclass, replace
from typing import Callable
from uuid import uuid4

from .abstract import RmsApi, RmsApiException, StorageApi
from .course import Course, CourseConfig, CourseProvisioning


def provision_course_step(rms: RmsApi, course: Course) -> CourseProvisioning | None:
    plan = course.provisioning
    if plan is None:
        return None

    if plan.provider == "sourcecraft":
        reserved = plan.resources.get("public repository")
        identifier = rms.provision_public_template(course.gitlab_course_public_repo, plan.operation_id, reserved)
        return replace(plan, resources={"public repository": identifier}) if reserved is None else None

    group = course.gitlab_course_group
    public_repo = course.gitlab_course_public_repo
    students_group = course.gitlab_course_students_group
    private_repo = f"{group}/{plan.private_repo_path}" if plan.private_repo_path is not None else None
    resources = {
        "course group": (group, True),
        "public repository": (public_repo, False),
        "students group": (students_group, True),
    }
    if private_repo is not None:
        resources["private repository"] = (private_repo, False)
    _verify_course_resources(rms, plan.resources, resources)

    if plan.next_step == "CI variables":
        rms.configure_course_manytask_token(public_repo, students_group, course.token, private_repo, resume=True)
        return None

    operations: dict[str, Callable[[], object]] = {
        "course group": lambda: rms.create_course_group(plan.parent_group_id, course.course_name, plan.course_slug),
        "public repository": lambda: rms.create_public_repo(group, public_repo),
        "students group": lambda: rms.create_students_group(
            students_group, parent_group_id=int(plan.resources["course group"])
        ),
    }
    if plan.private_repo_path is not None:
        repo_path = plan.private_repo_path
        operations["private repository"] = lambda: rms.create_private_repo(
            group,
            repo_path,
            public_repo,
            students_group,
            course.course_name,
            plan.template_language,
            provisioning_id=plan.operation_id,
        )

    next_step = plan.next_step
    result = operations[next_step]()
    path, is_group = resources[next_step]
    resource_id = rms.provisioning_resource_id(path, is_group=is_group)
    if resource_id is None or next_step == "course group" and str(result) != resource_id:
        raise RmsApiException(f"The {next_step} could not be verified at the reserved path")

    return replace(plan, resources={**plan.resources, next_step: resource_id})


def _verify_course_resources(rms: RmsApi, resource_ids: dict[str, str], resources: dict[str, tuple[str, bool]]) -> None:
    for resource, expected in resource_ids.items():
        path, is_group = resources[resource]
        if rms.provisioning_resource_id(path, is_group=is_group) != expected:
            raise RmsApiException(f"The previously provisioned {resource} no longer matches the reserved course")


def _new_course_provisioning(
    rms: RmsApi,
    settings: CourseConfig,
    parent_group_id: int | None,
    course_slug: str,
    private_repo_path: str | None,
    template_language: str | None,
) -> CourseProvisioning:
    namespace = rms.get_group_path_by_id(parent_group_id) if parent_group_id is not None else None
    if parent_group_id is not None and not namespace:
        raise RmsApiException("The selected namespace group could not be verified")
    group = f"{namespace}/{course_slug}" if namespace else course_slug
    paths = (settings.gitlab_course_public_repo, settings.gitlab_course_students_group)
    if (
        settings.gitlab_course_group != group
        or paths[0] == paths[1]
        or any(path.rpartition("/")[0] != group for path in paths)
        or any(
            not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", slug)
            for slug in (course_slug, *(path.rsplit("/", 1)[-1] for path in paths))
        )
    ):
        raise RmsApiException("The GitLab project and group paths must belong to the selected namespace and course")
    if private_repo_path is not None and f"{group}/{private_repo_path}".startswith(f"{paths[1]}/"):
        raise RmsApiException("The private repository must be separate from the students group")
    return CourseProvisioning(parent_group_id, course_slug, private_repo_path, template_language, uuid4().hex)


class CourseCreationConflict(ValueError):
    pass


class ProvisioningPaused(Exception):
    pass


@dataclass
class CourseCreator:
    storage: StorageApi
    rms: RmsApi
    provider: str

    def start(
        self,
        settings: CourseConfig,
        parent_id: int | None,
        slug: str,
        private_path: str | None = None,
        language: str | None = None,
    ) -> None:
        if self.provider == "gitlab":
            plan = _new_course_provisioning(self.rms, settings, parent_id, slug, private_path, language)
        elif self.provider == "sourcecraft":
            paths = [settings.gitlab_course_public_repo, settings.gitlab_course_students_group]
            if (
                not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug)
                or paths[0] == paths[1]
                or any(
                    not re.fullmatch(r"[a-z0-9][a-z0-9-]*", path) or not path.startswith(f"{slug}-") for path in paths
                )
            ):
                raise RmsApiException("SourceCraft repository slugs must use the reserved course prefix")
            plan = CourseProvisioning(parent_id, slug, None, None, uuid4().hex)
        else:
            raise RmsApiException("Unsupported course repository provider")
        settings.provisioning = replace(plan, provider=self.provider, owner_rms_ids=settings.owner_rms_ids)
        if not self.storage.create_course(settings):
            raise CourseCreationConflict("The course or group is already registered.")
        self.resume(settings.course_name)

    def resume(self, course_name: str) -> None:
        def advance(course: Course) -> CourseProvisioning | None:
            if course.provisioning is None or course.provisioning.provider != self.provider:
                raise CourseCreationConflict("Select the provider recorded for this course.")
            return provision_course_step(self.rms, course)

        try:
            while self.storage.advance_course_provisioning(course_name, advance) is not None:
                pass
        except CourseCreationConflict:
            raise
        except Exception as exc:
            raise ProvisioningPaused("Course setup paused. Retry to continue from the last verified step.") from exc


def matching_reservation(course: Course | None, namespace_id: int | None, group: str) -> bool:
    return (
        course is not None
        and course.provisioning is not None
        and course.namespace_id == namespace_id
        and course.gitlab_course_group == group
    )
