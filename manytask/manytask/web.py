import logging
import re
import secrets
from http import HTTPStatus
from uuid import uuid4

import gitlab
from authlib.integrations.flask_client import OAuth
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue
from flask_wtf.csrf import validate_csrf
from sqlalchemy.exc import NoResultFound
from wtforms import ValidationError

from manytask.abstract import RmsApiException, RmsUser, StoredUser

from .abstract import ClientProfile
from .auth import (
    handle_oauth_callback,
    has_course_repository_access,
    redirect_to_login_with_bad_session,
    requires_auth,
    requires_course_access,
    requires_course_admin,
    requires_instance_or_namespace_admin,
    requires_ready,
    role_required,
    set_manytask_session,
    set_rms_session,
    valid_auth_session,
    valid_manytask_session,
    valid_rms_session,
)
from .course import Course, CourseConfig, CourseProvisioning, CourseRepository, CourseStatus, get_current_time
from .course_provisioning import provision_course_step
from .database import (
    UNBOUND_INSTANCE_ADMIN_AUTH_ID,
    UNBOUND_INSTANCE_ADMIN_RMS_ID,
    CourseNotEmptyError,
    UserIdentityConflictError,
)
from .main import CustomFlask
from .utils.flask import check_if_current_user_is_instance_admin, get_courses, has_role
from .utils.generic import (
    check_course_creation_namespace_permission,
    generate_token_hex,
    get_course_creation_conflict,
    sanitize_log_data,
    validate_name,
)
from .utils.sourcecraft import normalize_string

SESSION_VERSION = 1.5
CACHE_TIMEOUT_SECONDS = 3600
MISSING_GITLAB_ACCOUNT_MESSAGE = (
    "The GitLab account for this Manytask username is missing. Please contact Manytask support."
)

logger = logging.getLogger(__name__)
root_bp = Blueprint("root", __name__)
course_bp = Blueprint("course", __name__, url_prefix="/<course_name>")
instance_admin_bp = Blueprint("instance_admin", __name__, url_prefix="/instance_admin")


def _private_repo_form_error(
    rms: str, repo_path: str, course_group: str, public_repo: str, use_template: bool, language: str
) -> str | None:
    if rms != "gitlab":
        return "Private repository creation is only available for GitLab"
    if not course_group or not repo_path.startswith(f"{course_group}/"):
        return "Private repository must be inside the course group"
    if repo_path == public_repo:
        return "Private and public repositories must have different paths"
    segments = repo_path.removeprefix(f"{course_group}/").split("/")
    if any(segment in {".", ".."} or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", segment) for segment in segments):
        return "Private repository path must contain valid names relative to the course group"
    if use_template and language not in {"python", "cpp", "bash", "go", "rust"}:
        return "Select a supported programming language"
    return None


def _render_course_creation(app: CustomFlask, error_message: str | None = None) -> str:
    return render_template(
        app.create_course_template,
        generated_token=generate_token_hex(24),
        error_message=error_message,
        rms=app.app_config.rms,
        labels=app.create_course_labels,
    )


def _resolve_private_course_binding(
    app: CustomFlask,
    address: str,
    create_private_repo: bool,
    course_slug: str,
    public_repo: str,
    students_group: str,
    parent_id: int | None,
) -> CourseRepository | None:
    if not address:
        return None
    if create_private_repo:
        raise RmsApiException("Choose either an existing private repository or creation from scratch")
    course_group = public_repo.rpartition("/")[0]
    if app.app_config.rms != "gitlab" or course_group.rsplit("/", 1)[-1] != course_slug:
        raise RmsApiException("Select an existing private repository under the selected GitLab course group")
    if students_group.rpartition("/")[0] != course_group:
        raise RmsApiException("The students group must belong to the course group")
    private_repo = app.rms_api.verify_private_course_repository(
        address, course_group, parent_id, session["rms"]["rms_id"]
    )
    if private_repo.path == public_repo or private_repo.path.startswith(f"{students_group}/"):
        raise RmsApiException("Select a private repository separate from the public repository and students group")
    return private_repo


def _new_course_provisioning(
    app: CustomFlask,
    settings: CourseConfig,
    parent_group_id: int | None,
    course_slug: str,
    private_repo_path: str | None,
    template_language: str | None,
) -> CourseProvisioning:
    namespace = app.rms_api.get_group_path_by_id(parent_group_id) if parent_group_id is not None else None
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


def _finish_course_creation(
    app: CustomFlask,
    settings: CourseConfig,
    parent_group_id: int | None,
    course_slug: str,
    private_repo_path: str | None,
    template_language: str | None,
) -> ResponseReturnValue:
    try:
        if app.app_config.rms == "gitlab":
            settings.provisioning = _new_course_provisioning(
                app, settings, parent_group_id, course_slug, private_repo_path, template_language
            )
        else:
            _provision_course_resources(
                app, settings, parent_group_id, course_slug, private_repo_path, template_language
            )
    except RmsApiException as exc:
        return _render_course_creation(app, str(exc))

    except Exception as exc:
        logger.error("Could not start course provisioning (%s)", type(exc).__name__)
        return _render_course_creation(app, "Failed to provision course repositories. Check the RMS settings.")

    if not app.storage_api.create_course(settings):
        return _render_course_creation(app, "The course or group is already registered.")
    if settings.provisioning is not None:
        return _run_course_provisioning(app, settings.course_name)
    return redirect(url_for("course.course_page", course_name=settings.course_name))


def _run_course_provisioning(app: CustomFlask, course_name: str) -> ResponseReturnValue:
    try:
        while (
            app.storage_api.advance_course_provisioning(
                course_name, lambda course: provision_course_step(app.rms_api, course)
            )
            is not None
        ):
            pass
    except Exception as exc:
        logger.warning("Course provisioning paused (%s)", type(exc).__name__)
        return redirect(url_for("instance_admin.resume_course_creation", course_name=course_name, paused="1"))
    return redirect(url_for("course.course_page", course_name=course_name))


def _provision_course_resources(
    app: CustomFlask,
    settings: CourseConfig,
    parent_group_id: int | None,
    course_slug: str,
    private_repo_path: str | None,
    template_language: str | None,
) -> None:
    rms = app.rms_api
    course_group = settings.gitlab_course_group
    public_repo = settings.gitlab_course_public_repo
    students_group = settings.gitlab_course_students_group
    course_group_id = rms.create_course_group(parent_group_id, settings.course_name, course_slug)
    rms.create_public_repo(course_group, public_repo)
    rms.create_students_group(students_group, parent_group_id=course_group_id)
    if private_repo_path is not None:
        rms.create_private_repo(
            course_group, private_repo_path, public_repo, students_group, settings.course_name, template_language
        )
    rms.configure_course_manytask_token(
        public_repo,
        students_group,
        settings.token,
        f"{course_group}/{private_repo_path}" if private_repo_path is not None else None,
    )


def _manytask_username_is_claimed(app: CustomFlask, username: str) -> bool:
    try:
        stored_user = app.storage_api.get_stored_user_by_username(username)
    except NoResultFound:
        return False
    return not _is_unbound_instance_admin(stored_user)


def _is_unbound_instance_admin(stored_user: StoredUser) -> bool:
    return (
        stored_user.instance_admin
        and stored_user.rms_id == UNBOUND_INSTANCE_ADMIN_RMS_ID
        and stored_user.auth_id == UNBOUND_INSTANCE_ADMIN_AUTH_ID
    )


def _store_signup_user(
    app: CustomFlask, username: str, first_name: str, last_name: str, rms_id: str, auth_id: int
) -> bool:
    try:
        app.storage_api.update_or_create_user(
            username=username,
            first_name=first_name,
            last_name=last_name,
            rms_id=rms_id,
            auth_id=auth_id,
        )
    except UserIdentityConflictError:
        logger.warning("Registration conflicts with an existing Manytask identity")
        return False
    return True


def _restore_existing_user_session(app: CustomFlask, stored_user: StoredUser) -> ResponseReturnValue:
    # The RMS-native username may differ from the authentication login on SourceCraft.
    try:
        rms_username = app.rms_api.get_rms_user_by_id(stored_user.rms_id).username
    except RmsApiException as e:
        logger.warning(
            "Failed to resolve RMS user for rms_id=%s (%s); falling back to auth username",
            stored_user.rms_id,
            e,
        )
        rms_username = session["auth"]["username"]
    session.setdefault("rms", {}).update(
        set_rms_session(ClientProfile(rms_id=stored_user.rms_id, username=rms_username))
    )
    session.setdefault("manytask", {}).update(
        set_manytask_session(user_id=stored_user.user_id, username=stored_user.username)
    )
    return redirect(url_for("root.index"))


@root_bp.get("/healthcheck")
def healthcheck() -> ResponseReturnValue:
    return "OK", HTTPStatus.OK


@root_bp.route("/", methods=["GET"])
@requires_auth
def index() -> ResponseReturnValue:

    from .utils.flask import check_if_user_has_namespaces_to_admin

    app: CustomFlask = current_app  # type: ignore

    courses = get_courses(app)

    can_create_courses = check_if_user_has_namespaces_to_admin(app)
    is_instance_admin = check_if_current_user_is_instance_admin(app)
    username = "guest" if app.debug else session["manytask"]["username"]
    admin_namespaces = _get_admin_namespaces(app, username, is_instance_admin) if can_create_courses else []

    return render_template(
        "courses.html",
        course_favicon=app.favicon,
        manytask_version=app.manytask_version,
        courses=courses,
        admin_namespaces=admin_namespaces,
        status_order=[status.value for status in CourseStatus],
        can_create_courses=can_create_courses,
        is_instance_admin=is_instance_admin,
        username=username,
    )


def _get_admin_namespaces(app: CustomFlask, username: str, is_instance_admin: bool) -> list[dict[str, str | int]]:
    """Build namespace table data visible to the current administrator."""
    if is_instance_admin:
        namespaces_with_roles = [(namespace, "instance_admin") for namespace in app.storage_api.get_all_namespaces()]
    else:
        namespaces_with_roles = app.storage_api.get_user_namespaces(username)

    namespace_data = []
    for namespace, role in namespaces_with_roles:
        if role not in ("instance_admin", "namespace_admin"):
            continue

        namespace_data.append(
            {
                "id": namespace.id,
                "name": namespace.name,
                "url": url_for("instance_admin.namespace_panel", namespace_id=namespace.id),
                "slug": namespace.slug,
                "description": namespace.description or "",
                "gitlab_group_id": namespace.gitlab_group_id,
                "users_count": len(app.storage_api.get_namespace_users(namespace.id)),
                "courses_count": len(app.storage_api.get_namespace_courses(namespace.id)),
            }
        )

    return namespace_data


@root_bp.route("/login", methods=["GET", "POST"])
def login() -> ResponseReturnValue:
    app: CustomFlask = current_app  # type: ignore
    oauth: OAuth = app.oauth

    redirect_uri = url_for("root.login_finish", _external=True)
    return oauth.auth_provider.authorize_redirect(redirect_uri)


@root_bp.route("/login_finish")
def login_finish() -> ResponseReturnValue:
    app: CustomFlask = current_app  # type: ignore
    oauth: OAuth = app.oauth

    result = handle_oauth_callback(oauth, app)
    if "auth" in session:
        logger.info("User %s successfully authenticated", session["auth"]["username"])
    return result


@root_bp.route("/logout")
def logout() -> ResponseReturnValue:
    session.pop("auth", None)
    session.pop("rms", None)
    session.pop("manytask", None)
    return redirect(url_for("root.index"))


@course_bp.route("/", methods=["GET", "POST"])
@requires_course_access
def course_page(course_name: str) -> ResponseReturnValue:
    app: CustomFlask = current_app  # type: ignore
    course: Course = app.storage_api.get_course(course_name)  # type: ignore

    courses = get_courses(app)

    storage_api = app.storage_api

    if app.debug:
        student_username = "guest"
        if request.args.get("admin", None) in ("true", "1", "yes", None):
            student_course_admin = True
        else:
            student_course_admin = False
    else:
        student_username = session["manytask"]["username"]
        student_course_admin = storage_api.check_if_course_admin(course.course_name, student_username)

    student_repo = app.rms_api.get_url_for_repo(
        username=student_username, course_students_group=course.gitlab_course_students_group
    )
    student_ci_url = app.rms_api.get_url_for_piplines(
        username=student_username, course_students_group=course.gitlab_course_students_group
    )

    tasks_scores = storage_api.get_scores(course.course_name, student_username)
    tasks_stats = storage_api.get_stats(course.course_name)
    allscores_url = url_for("course.show_database", course_name=course_name)

    sourcecraft_accept_invite_required = False
    if app.app_config.rms == "sourcecraft" and not app.debug:
        sourcecraft_accept_invite_required = not has_course_repository_access(app, course)

    return render_template(
        "tasks.html",
        task_base_url=app.rms_api.get_url_for_task_base(course.gitlab_course_public_repo, course.gitlab_default_branch),
        username=student_username,
        course_name=course.course_name,
        course_status=course.status,
        app=app,
        allscores_url=allscores_url,
        show_allscores=course.show_allscores,
        student_repo_url=student_repo,
        student_ci_url=student_ci_url,
        manytask_version=app.manytask_version,
        task_url_template=course.task_url_template,
        task_url_username=normalize_string(student_username)
        if app.app_config.rms == "sourcecraft"
        else student_username,
        links=course.links,
        scores=tasks_scores,
        bonus_score=storage_api.get_bonus_score(course.course_name, student_username),
        now=get_current_time(),
        task_stats=tasks_stats,
        course_favicon=app.favicon,
        is_course_admin=student_course_admin,
        courses=courses,
        deadlines_type=course.deadlines_type,
        has_role=has_role,
        sourcecraft_accept_invite_required=sourcecraft_accept_invite_required,
    )


@root_bp.route("/signup", methods=["GET", "POST"])
def signup() -> ResponseReturnValue:
    if request.method == "POST":
        logger.info("signup requested by user=%s", sanitize_log_data(session.get("manytask", {}).get("username")))
    app: CustomFlask = current_app  # type: ignore

    if app.app_config.disable_signup:
        return redirect(url_for("root.login"))

    # ---- render page ---- #
    if request.method == "GET":
        return render_template(
            app.signup_template,
            course_favicon=app.favicon,
            manytask_version=app.manytask_version,
        )

    # ----  register a new user ---- #

    try:
        validate_csrf(request.form.get("csrf_token"))
    except ValidationError as e:
        app.logger.error("CSRF validation failed: %s", e)
        return render_template(
            app.signup_template,
            course_favicon=app.favicon,
            manytask_version=app.manytask_version,
            error_message="CSRF Error",
        )

    try:
        if not secrets.compare_digest(request.form["password"], request.form["password2"]):
            raise Exception("Passwords don't match")

        username, firstname, lastname, email = map(
            lambda attr: request.form[attr].strip(), ("username", "firstname", "lastname", "email")
        )

        validated_firstname = validate_name(firstname)
        validated_lastname = validate_name(lastname)
        if validated_firstname is None or validated_lastname is None:
            raise Exception("Firstname and lastname must be 1-50 characters and contain only letters or hyphens.")

        if _manytask_username_is_claimed(app, username):
            try:
                app.rms_api.get_rms_user_by_username(username)
            except RmsApiException as e:
                raise UserIdentityConflictError(MISSING_GITLAB_ACCOUNT_MESSAGE) from e
            raise ValueError("This username is already registered. Please log in.")

        # register user in gitlab
        rms_user = app.rms_api.register_new_user(
            username,
            validated_firstname,
            validated_lastname,
            email,
            request.form["password"],
        )

        app.storage_api.update_or_create_user(
            username=username,
            first_name=validated_firstname,
            last_name=validated_lastname,
            rms_id=rms_user.id,
            auth_id=int(rms_user.id),
        )

    # render template with error... if error
    except Exception as e:
        logger.warning("User registration failed: %s", e)
        return render_template(
            app.signup_template,
            error_message=MISSING_GITLAB_ACCOUNT_MESSAGE if isinstance(e, UserIdentityConflictError) else str(e),
            course_favicon=app.favicon,
            base_url=app.rms_api.base_url,
        )

    return redirect(url_for("root.login"))


@root_bp.route("/signup_finish", methods=["GET", "POST"])
def signup_finish() -> ResponseReturnValue:  # noqa: PLR0911
    logger.info(
        "signup_finish requested method=%s by user=%s",
        sanitize_log_data(request.method),
        sanitize_log_data(session.get("manytask", {}).get("username")),
    )
    app: CustomFlask = current_app  # type: ignore

    if not valid_auth_session(session):
        return redirect_to_login_with_bad_session()

    if valid_rms_session(session) and valid_manytask_session(session):
        logger.warning("User already has username=%s in session", session["manytask"]["username"])
        return redirect(url_for("root.index"))

    stored_user_or_none: StoredUser | None = app.storage_api.get_stored_user_by_auth_id(
        auth_id=session["auth"]["user_auth_id"],
    )
    if stored_user_or_none is not None:
        return _restore_existing_user_session(app, stored_user_or_none)

    if app.app_config.rms == "gitlab" and _manytask_username_is_claimed(app, session["auth"]["username"]):
        return render_template(
            app.signup_finish_template,
            course_favicon=app.favicon,
            manytask_version=app.manytask_version,
            error_message=MISSING_GITLAB_ACCOUNT_MESSAGE,
        )

    if request.method == "GET":
        return render_template(
            app.signup_finish_template,
            course_favicon=app.favicon,
            manytask_version=app.manytask_version,
        )

    try:
        validate_csrf(request.form.get("csrf_token"))
    except ValidationError as e:
        app.logger.error("CSRF validation failed: %s", e)
        return render_template(
            app.signup_template,
            course_favicon=app.favicon,
            manytask_version=app.manytask_version,
            error_message="CSRF Error",
        )

    firstname = validate_name(request.form.get("firstname", "").strip())
    lastname = validate_name(request.form.get("lastname", "").strip())
    if firstname is None or lastname is None:
        return render_template(
            app.signup_finish_template,
            course_favicon=app.favicon,
            manytask_version=app.manytask_version,
            error_message="Firstname and lastname must be 1-50 characters and contain only letters or hyphens.",
        )

    try:
        # TODO: we still expect that username is same in auth and rms, need to find a way to untangle them (issue #880)
        rms_user: RmsUser = app.rms_api.get_rms_user_by_username(session["auth"]["username"])
    except RmsApiException as e:
        logger.error(f"Failed to get RMS user: {e}")
        if app.app_config.rms == "sourcecraft":
            return render_template(
                app.signup_finish_template,
                course_favicon=app.favicon,
                manytask_version=app.manytask_version,
                sourcecraft_not_registered=True,
                sourcecraft_url=app.app_config.sourcecraft_url,
            )
        else:
            return render_template(
                app.signup_finish_template,
                course_favicon=app.favicon,
                manytask_version=app.manytask_version,
                error_message=f"Failed to get RMS user: {e}",
            )

    if not _store_signup_user(
        app, session["auth"]["username"], firstname, lastname, rms_user.id, session["auth"]["user_auth_id"]
    ):
        return render_template(
            app.signup_finish_template,
            course_favicon=app.favicon,
            manytask_version=app.manytask_version,
            error_message=MISSING_GITLAB_ACCOUNT_MESSAGE
            if app.app_config.rms == "gitlab"
            else "This username is already registered in Manytask. Please contact Manytask support.",
        )

    stored_user = app.storage_api.get_stored_user_by_auth_id(auth_id=session["auth"]["user_auth_id"])
    if stored_user is None:
        logger.error("Cannot fetch stored user after signup_finish for auth_id=%s", session["auth"]["user_auth_id"])
        return redirect_to_login_with_bad_session()

    session.setdefault("rms", {}).update(set_rms_session(ClientProfile(rms_id=rms_user.id, username=rms_user.username)))
    session.setdefault("manytask", {}).update(
        set_manytask_session(user_id=stored_user.user_id, username=stored_user.username)
    )
    return redirect(url_for("root.index"))


@course_bp.route("/create_project", methods=["GET", "POST"])
@requires_ready
@requires_auth
def create_project(course_name: str) -> ResponseReturnValue:
    if request.method == "POST":
        logger.info(
            "create_project requested by user=%s", sanitize_log_data(session.get("manytask", {}).get("username"))
        )
    app: CustomFlask = current_app  # type: ignore
    course: Course = app.storage_api.get_course(course_name)  # type: ignore

    existing_enrollment_redirect = _redirect_existing_enrollment(app, course)
    if existing_enrollment_redirect is not None:
        return existing_enrollment_redirect

    def render_create_project(error_message: str | None = None) -> str:
        return render_template(
            "create_project.html",
            error_message=error_message,
            course_name=course.course_name,
            course_favicon=app.favicon,
            base_url=app.rms_api.base_url,
            can_edit_course=app.debug
            or app.storage_api.check_if_course_admin(course.course_name, session["manytask"]["username"]),
        )

    if request.method == "GET":
        return render_create_project()
    try:
        validate_csrf(request.form.get("csrf_token"))
    except ValidationError as e:
        app.logger.error("CSRF validation failed: %s", e)
        return render_create_project("CSRF Error")

    # Set user to be course admin if they provided course token as a secret

    is_course_admin: bool = secrets.compare_digest(request.form["secret"].encode("utf-8"), course.token.encode("utf-8"))
    if not is_course_admin and not secrets.compare_digest(
        request.form["secret"].encode("utf-8"), course.registration_secret.encode("utf-8")
    ):
        return render_create_project("Invalid secret")

    error_message = _create_student_project(app, course)
    if error_message is not None:
        return render_create_project(error_message)

    app.storage_api.sync_user_on_course(course.course_name, session["manytask"]["username"], is_course_admin)
    return redirect(url_for("course.course_page", course_name=course_name))


def _redirect_existing_enrollment(app: CustomFlask, course: Course) -> ResponseReturnValue | None:
    if app.debug or not app.storage_api.check_user_on_course(course.course_name, session["manytask"]["username"]):
        return None
    if not app.rms_api.check_project_exists(
        project_name=session["rms"]["username"], project_group=course.gitlab_course_students_group
    ):
        return redirect(url_for("course.recover_project", course_name=course.course_name))
    if not has_course_repository_access(app, course):
        return redirect(url_for("course.recover_project", course_name=course.course_name))
    return redirect(url_for("course.course_page", course_name=course.course_name))


def _create_student_project(app: CustomFlask, course: Course) -> str | None:
    """Run the RMS setup used by both enrollment and repository recovery."""
    try:
        rms_user = app.rms_api.get_rms_user_by_id(session["rms"]["rms_id"])
        app.rms_api.create_project(
            rms_user,
            course.gitlab_course_students_group,
            course.gitlab_course_public_repo,
            course.ci_config_path,
            course.protected_branches,
        )
        logger.info("Successfully created project for user %s in course %s", rms_user.username, course.course_name)
    except gitlab.GitlabError as ex:
        logger.error("Project creation failed in course %s: %s", course.course_name, ex.error_message)
        return ex.error_message
    except RmsApiException as ex:
        logger.error("Project creation failed in course %s: %s", course.course_name, ex)
        return (
            "Could not create your repository. This is not something you can fix yourself - "
            "please report it to the course staff."
        )
    return None


@course_bp.route("/recover_project", methods=["GET", "POST"])
@requires_ready
@requires_auth
def recover_project(course_name: str) -> ResponseReturnValue:
    app: CustomFlask = current_app  # type: ignore
    course: Course = app.storage_api.get_course(course_name)  # type: ignore
    username = session["manytask"]["username"]

    if not app.storage_api.check_user_on_course(course.course_name, username):
        abort(HTTPStatus.FORBIDDEN)

    repository_exists = app.rms_api.check_project_exists(
        project_name=session["rms"]["username"], project_group=course.gitlab_course_students_group
    )
    if repository_exists and has_course_repository_access(app, course):
        return redirect(url_for("course.course_page", course_name=course_name))

    error_message = None
    if request.method == "POST":
        try:
            validate_csrf(request.form.get("csrf_token"))
        except ValidationError as e:
            app.logger.error("CSRF validation failed: %s", e)
            error_message = "CSRF Error"
        else:
            error_message = _create_student_project(app, course)
            if error_message is None:
                return redirect(url_for("course.course_page", course_name=course_name))

    return render_template(
        "recover_project.html",
        repository_exists=repository_exists,
        course_name=course.course_name,
        course_favicon=app.favicon,
        manytask_version=app.manytask_version,
        error_message=error_message,
    )


@course_bp.route("/not_ready")
def not_ready(course_name: str) -> ResponseReturnValue:
    app: CustomFlask = current_app  # type: ignore

    course = app.storage_api.get_course(course_name)
    is_instance_admin = check_if_current_user_is_instance_admin(app)

    if course is None:
        return redirect(url_for("root.index"))

    if course.status != CourseStatus.CREATED:
        return redirect(url_for("course.course_page", course_name=course_name))

    username = "guest" if app.debug else session.get("manytask", {}).get("username")
    can_edit_course = bool(username) and has_role(
        username, ["instance_admin", "namespace_admin"], app, course_name=course_name
    )

    return render_template(
        "not_ready.html",
        course_name=course.course_name,
        manytask_version=app.manytask_version,
        is_instance_admin=is_instance_admin,
        can_edit_course=can_edit_course,
    )


@course_bp.get("/database")
@requires_course_access
def show_database(course_name: str) -> ResponseReturnValue:
    app: CustomFlask = current_app  # type: ignore
    course: Course = app.storage_api.get_course(course_name)  # type: ignore

    courses = get_courses(app)

    storage_api = app.storage_api

    if app.debug:
        student_username = "guest"
        if request.args.get("admin", None) in ("true", "1", "yes", None):
            student_course_admin = True
        else:
            student_course_admin = False
    else:
        student_username = session["manytask"]["username"]
        student_course_admin = storage_api.check_if_course_admin(course.course_name, student_username)

    student_repo = app.rms_api.get_url_for_repo(
        username=student_username, course_students_group=course.gitlab_course_students_group
    )
    student_ci_url = app.rms_api.get_url_for_piplines(
        username=student_username, course_students_group=course.gitlab_course_students_group
    )

    scores = storage_api.get_scores(course.course_name, student_username)
    bonus_score = storage_api.get_bonus_score(course.course_name, student_username)

    return render_template(
        "database.html",
        course_name=course.course_name,
        course_status=course.status,
        scores=scores,
        bonus_score=bonus_score,
        username=student_username,
        is_course_admin=student_course_admin,
        app=app,
        course_favicon=app.favicon,
        readonly_fields=["username", "total_score"],  # Cannot be edited in database web viewer
        links=course.links,
        show_allscores=course.show_allscores,
        student_repo_url=student_repo,
        student_ci_url=student_ci_url,
        manytask_version=app.manytask_version,
        courses=courses,
        has_role=has_role,
    )


@instance_admin_bp.route("/courses/new", methods=["GET", "POST"])
@requires_instance_or_namespace_admin
def create_course() -> ResponseReturnValue:  # noqa: PLR0911
    app: CustomFlask = current_app  # type: ignore

    if request.method == "POST":
        logger.info(
            "create_course requested by user=%s", sanitize_log_data(session.get("manytask", {}).get("username"))
        )
        try:
            validate_csrf(request.form.get("csrf_token"))
        except ValidationError as e:
            app.logger.error("CSRF validation failed: %s", e)
            return _render_course_creation(app, "CSRF Error")

        namespace_id_str = request.form.get("namespace_id", "").strip()
        if not namespace_id_str:
            return _render_course_creation(app, "Namespace is required")

        try:
            namespace_id = int(namespace_id_str)
        except ValueError:
            return _render_course_creation(app, "Invalid namespace ID")

        username = session["manytask"]["username"]
        is_instance_admin = check_if_current_user_is_instance_admin(app)

        namespace, role, error, _ = check_course_creation_namespace_permission(
            app.storage_api, namespace_id, username, is_instance_admin
        )
        if error is not None:
            return _render_course_creation(app, error)

        course_name = request.form["unique_course_name"].strip()
        gitlab_course_group = request.form["course_group"].strip()
        gitlab_course_public_repo = request.form["course_public_repo"].strip()
        gitlab_course_students_group = request.form["course_students_group"].strip()

        create_private_repo = request.form.get("create_private_repo") == "on"
        private_repo_full_path = request.form.get("private_repo_path", "").strip()
        existing_private_repo = request.form.get("existing_private_repo", "").strip()
        use_template = request.form.get("use_course_template") == "on"
        template_language = request.form.get("template_language", "").strip()

        # Both repository fields contain full paths; the RMS receives the private path relative to the course group.
        gitlab_course_group_full_path = "/".join(gitlab_course_public_repo.split("/")[:-1])
        if create_private_repo:
            private_repo_error = _private_repo_form_error(
                app.app_config.rms,
                private_repo_full_path,
                gitlab_course_group_full_path,
                gitlab_course_public_repo,
                use_template,
                template_language,
            )
            if private_repo_error:
                return _render_course_creation(app, private_repo_error)

        # Compute full path for course group from public repo path
        # e.g., "hse4-namespace/hse4-this-is-hell-3/public-2025-fall" -> "hse4-namespace/hse4-this-is-hell-3"
        private_repo_path = private_repo_full_path.removeprefix(f"{gitlab_course_group_full_path}/")
        conflict = get_course_creation_conflict(app.storage_api, course_name, gitlab_course_group_full_path)
        if conflict is not None:
            return _render_course_creation(app, conflict)

        parent_group_id = namespace.gitlab_group_id if namespace else None
        course_slug = gitlab_course_group.rsplit("/", 1)[-1]
        try:
            private_repo = _resolve_private_course_binding(
                app,
                existing_private_repo,
                create_private_repo,
                course_slug,
                gitlab_course_public_repo,
                gitlab_course_students_group,
                parent_group_id,
            )
        except RmsApiException as exc:
            return _render_course_creation(app, str(exc))

        course_token = request.form["token"]
        settings = CourseConfig(
            course_name=course_name,
            namespace_id=None if namespace_id == 0 else namespace_id,
            gitlab_course_group=gitlab_course_group_full_path,
            gitlab_course_public_repo=gitlab_course_public_repo,
            gitlab_course_students_group=gitlab_course_students_group,
            gitlab_default_branch=request.form["default_branch"],
            registration_secret=request.form["registration_secret"],
            token=course_token,
            show_allscores=request.form.get("show_allscores", "off") == "on",
            private_repo=private_repo,
            links=(
                {
                    "Private repository": (
                        f"{app.app_config.gitlab_oauth_url}/{gitlab_course_group_full_path}/{private_repo_path}"
                    )
                }
                if create_private_repo
                else {}
            ),
        )

        return _finish_course_creation(
            app,
            settings,
            parent_group_id,
            course_slug,
            private_repo_path if create_private_repo else None,
            template_language if use_template else None,
        )

    return _render_course_creation(app)


@instance_admin_bp.route("/courses/<course_name>/resume", methods=["GET", "POST"])
@requires_instance_or_namespace_admin
def resume_course_creation(course_name: str) -> ResponseReturnValue:
    app: CustomFlask = current_app  # type: ignore
    course = app.storage_api.get_course(course_name)
    if course is None:
        abort(HTTPStatus.NOT_FOUND)
    _, _, error, status = check_course_creation_namespace_permission(
        app.storage_api,
        course.namespace_id or 0,
        session["manytask"]["username"],
        check_if_current_user_is_instance_admin(app),
    )
    if error is not None:
        return error, status or HTTPStatus.FORBIDDEN
    if course.provisioning is None:
        return redirect(url_for("instance_admin.edit_course", course_name=course_name))
    if request.method == "POST":
        try:
            validate_csrf(request.form.get("csrf_token"))
        except ValidationError:
            abort(HTTPStatus.BAD_REQUEST)
        if app.app_config.rms != "gitlab":
            return "The current provider cannot resume this GitLab course.", HTTPStatus.CONFLICT
        return _run_course_provisioning(app, course_name)
    return render_template("resume_course_creation.html", course=course, paused=request.args.get("paused") == "1")


@instance_admin_bp.route("/courses/<course_name>/edit", methods=["GET", "POST"])
@requires_course_admin
def edit_course(course_name: str) -> ResponseReturnValue:
    if request.method == "POST":
        logger.info("edit_course requested by user=%s", sanitize_log_data(session.get("manytask", {}).get("username")))
    app: CustomFlask = current_app  # type: ignore
    course = app.storage_api.get_course(course_name)

    if not course:
        flash("course not found!", category="course_not_found")
        return redirect(url_for("root.index"))

    if course.provisioning is not None:
        return redirect(url_for("instance_admin.resume_course_creation", course_name=course_name))

    if request.method == "POST":
        try:
            validate_csrf(request.form.get("csrf_token"))
        except ValidationError as e:
            app.logger.error("CSRF validation failed: %s", e)
            return render_template("edit_course.html", error_message="CSRF Error", rms=app.app_config.rms)

        updated_settings = CourseConfig(
            course_name=course_name,
            namespace_id=course.namespace_id,
            gitlab_course_group=request.form["gitlab_course_group"],
            gitlab_course_public_repo=request.form["gitlab_course_public_repo"],
            gitlab_course_students_group=request.form["gitlab_course_students_group"],
            gitlab_default_branch=request.form["gitlab_default_branch"],
            registration_secret=request.form["registration_secret"],
            token=course.token,
            show_allscores=request.form.get("show_allscores", "off") == "on",
            status=CourseStatus(request.form["course_status"]),
            task_url_template=course.task_url_template,
            links=course.links,
            private_repo=course.private_repo,
            deadlines_type=course.deadlines_type,
        )

        if app.storage_api.edit_course(updated_settings):
            logger.info("Successfully updated course settings for: %s", sanitize_log_data(course_name))
            flash("Course changes saved successfully.", category="success")
            return redirect(url_for("instance_admin.edit_course", course_name=course_name))

        return render_template(
            "edit_course.html",
            course=updated_settings,
            error_message="Error while updating course",
            rms=app.app_config.rms,
        )

    eligible_course_admins = [
        user for user, is_admin in app.storage_api.get_course_users_with_admin_status(course_name) if not is_admin
    ]
    return render_template(
        "edit_course.html",
        course=course,
        eligible_course_admins=eligible_course_admins,
        rms=app.app_config.rms,
    )


@instance_admin_bp.post("/courses/<course_name>/delete")
@requires_course_admin
def delete_course(course_name: str) -> ResponseReturnValue:
    app: CustomFlask = current_app  # type: ignore
    logger.info(
        "Course deletion requested course=%s by user=%s",
        sanitize_log_data(course_name),
        sanitize_log_data(session.get("manytask", {}).get("username")),
    )
    try:
        validate_csrf(request.form.get("csrf_token"))
    except ValidationError:
        logger.warning("Course deletion rejected course=%s: CSRF validation failed", sanitize_log_data(course_name))
        return {"error": "CSRF validation failed"}, HTTPStatus.BAD_REQUEST

    if request.form.get("confirmation_name") != course_name:
        logger.warning("Course deletion rejected course=%s: name does not match", sanitize_log_data(course_name))
        return {
            "error": "Course name does not match. Type the exact course name to confirm deletion."
        }, HTTPStatus.BAD_REQUEST

    try:
        if not app.storage_api.delete_course(course_name):
            return {"error": "Course not found."}, HTTPStatus.NOT_FOUND
    except CourseNotEmptyError as e:
        logger.warning("Course deletion rejected course=%s: users are registered", sanitize_log_data(course_name))
        return {"error": str(e)}, HTTPStatus.CONFLICT

    logger.info(
        "Successfully deleted course '%s' by user '%s'",
        sanitize_log_data(course_name),
        sanitize_log_data(session.get("manytask", {}).get("username")),
    )
    flash(f"Course '{course_name}' deleted successfully.", category="success")
    return {"redirect_url": url_for("root.index")}


@instance_admin_bp.route("/panel", methods=["GET", "POST"])
@role_required(["instance_admin"])
def instance_admin_panel() -> ResponseReturnValue:
    app: CustomFlask = current_app  # type: ignore

    if request.method == "POST":
        try:
            validate_csrf(request.form.get("csrf_token"))
        except ValidationError as e:
            app.logger.error("CSRF validation failed: %s", e)
            return render_template("instance_admin_panel.html", error_message="CSRF Error")

        action = request.form.get("action", "")
        username = request.form.get("username", "")
        current_instance_admin = session["manytask"]["username"]

        stored_user = app.storage_api.get_stored_user_by_username(username)

        if action == "grant":
            app.storage_api.set_instance_admin_status(stored_user.username, True)
            app.logger.warning(
                "Instance Admin %s granted instance admin status to %s", current_instance_admin, username
            )
        elif action == "revoke":
            app.storage_api.set_instance_admin_status(stored_user.username, False)
            app.logger.warning(
                "Instance Admin %s revoked instance admin status from %s", current_instance_admin, username
            )
        else:
            app.logger.error("Unknown action: %s", action)

        return redirect(url_for("instance_admin.instance_admin_panel"))

    users = app.storage_api.get_all_users()

    return render_template("instance_admin_panel.html", users=users)


@root_bp.route("/update_profile", methods=["POST"])
@requires_auth
def update_profile() -> ResponseReturnValue:
    logger.info("Profile update requested by user=%s", sanitize_log_data(session.get("manytask", {}).get("username")))
    app: CustomFlask = current_app  # type: ignore

    request_username = request.form.get("username", None)
    new_first_name = validate_name(request.form.get("first_name", "").strip())
    new_last_name = validate_name(request.form.get("last_name", "").strip())

    if request_username is None:
        abort(HTTPStatus.BAD_REQUEST)

    if app.debug:
        current_username = request_username
    else:
        current_username = session["manytask"]["username"]

    try:
        validate_csrf(request.form.get("csrf_token"))
    except ValidationError as e:
        app.logger.error("CSRF validation failed: %s", e)
        return render_template("courses.html", error_message="CSRF Error")

    if request_username != current_username and not check_if_current_user_is_instance_admin(app):
        abort(HTTPStatus.FORBIDDEN)

    target_user = app.storage_api.get_stored_user_by_username(request_username)
    if target_user is None:
        abort(HTTPStatus.NOT_FOUND)
    app.storage_api.update_user_profile(target_user.username, new_first_name, new_last_name)
    logger.info("Successfully updated profile for user: %s", sanitize_log_data(request_username))

    return_to = request.form.get("return_to")
    if return_to == "instance_admin.instance_admin_panel":
        return redirect(url_for("instance_admin.instance_admin_panel"))

    return_course = request.form.get("return_course", "")
    # Course names must occupy a single path segment in the generated URL.
    if return_course and return_course not in {".", ".."} and "/" not in return_course and "\\" not in return_course:
        if return_to == "course.course_page":
            return redirect(url_for("course.course_page", course_name=return_course))
        if return_to == "course.show_database":
            return redirect(url_for("course.show_database", course_name=return_course))

    return redirect(url_for("root.index"))


@instance_admin_bp.route("/namespaces/<int:namespace_id>", methods=["GET"])
@role_required(["namespace_admin", "instance_admin"])
def namespace_panel(namespace_id: int) -> ResponseReturnValue:
    """Display detailed panel for a specific namespace.

    Instance Admin can access any namespace.
    Namespace Admin can only access their own namespaces.
    """
    app: CustomFlask = current_app  # type: ignore

    username = session["manytask"]["username"]
    is_instance_admin = check_if_current_user_is_instance_admin(app)

    try:
        namespace, user_role = app.storage_api.get_namespace_by_id(namespace_id, username)
    except PermissionError:
        logger.warning("User %s attempted to access namespace %d without permission", username, namespace_id)
        abort(HTTPStatus.FORBIDDEN)
    except Exception as e:
        logger.error("Error accessing namespace %d: %s", namespace_id, str(e))
        abort(HTTPStatus.NOT_FOUND)

    if not is_instance_admin and user_role != "namespace_admin":
        logger.warning(
            "User %s with role %s attempted to access namespace %d",
            username,
            user_role,
            namespace_id,
        )
        abort(HTTPStatus.FORBIDDEN)

    namespace_users = app.storage_api.get_namespace_users(namespace_id)
    namespace_user_ids = {user_id for user_id, _ in namespace_users}

    users_data = []
    for user_id, role in namespace_users:
        try:
            user = app.storage_api.get_stored_user_by_db_id(user_id)
            if user:
                users_data.append(
                    {
                        "id": user_id,
                        "username": user.username,
                        "rms_id": user.rms_id,
                        "role": role,
                    }
                )
        except Exception as e:
            logger.warning("Could not get user info for user_id=%s: %s", user_id, str(e))

    courses = app.storage_api.get_namespace_courses(namespace_id)

    for course in courses:
        course["url"] = url_for("course.course_page", course_name=course["name"])
        course["owners_string"] = ", ".join(course["owners"]) if course["owners"] else "No owners"

    return render_template(
        "namespace_panel.html",
        namespace=namespace,
        users=users_data,
        available_users=sorted(
            (user for user in app.storage_api.get_all_users() if user.user_id not in namespace_user_ids),
            key=lambda user: user.username.lower(),
        ),
        courses=courses,
        is_instance_admin=is_instance_admin,
        manytask_version=app.manytask_version,
    )
