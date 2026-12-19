from flask import session, url_for

from manytask.main import CustomFlask


def get_courses(app: CustomFlask, *, is_instance_admin: bool | None = None) -> list[dict[str, str | bool]]:
    username = "guest" if app.debug else session["manytask"]["username"]
    if is_instance_admin is None:
        is_instance_admin = check_if_current_user_is_instance_admin(app)

    courses_list = []
    for course in app.storage_api.get_visible_courses(username, is_instance_admin=is_instance_admin):
        namespace_url = ""
        if course.namespace_id is not None and (is_instance_admin or course.namespace_role == "namespace_admin"):
            namespace_url = url_for("instance_admin.namespace_panel", namespace_id=course.namespace_id)

        courses_list.append(
            {
                "name": course.name,
                "status": course.status.value,
                "url": url_for("course.course_page", course_name=course.name),
                "namespace_slug": course.namespace_slug or "",
                "namespace_url": namespace_url,
                "can_edit": can_edit_course(
                    app,
                    is_instance_admin=is_instance_admin,
                    is_course_admin=course.is_course_admin,
                    namespace_id=course.namespace_id,
                    namespace_role=course.namespace_role,
                ),
                "edit_url": url_for("instance_admin.edit_course", course_name=course.name),
            }
        )

    return courses_list


def can_edit_course(
    app: CustomFlask,
    *,
    is_instance_admin: bool,
    is_course_admin: bool,
    namespace_id: int | None,
    namespace_role: str | None,
) -> bool:
    """Mirror requires_course_admin using the roles already loaded for the course table."""
    if app.debug or is_instance_admin or is_course_admin:
        return True
    return bool(namespace_id) and namespace_role == "namespace_admin"


def check_if_current_user_is_instance_admin(app: CustomFlask) -> bool:
    """Check whether the current session user is an instance admin.

    Session-aware Flask helper: resolves the username from the session (and
    returns ``True`` in debug mode), then delegates to the storage primitive
    :meth:`StorageApi.check_if_instance_admin`. Do not confuse it with that
    storage method, which takes an explicit ``username`` argument.

    :param app: Flask application instance
    :return: True if the current user is an instance admin
    """
    if app.debug:
        return True
    else:
        username = session.get("manytask", {}).get("username")
        if username is None:
            return False
        return app.storage_api.check_if_instance_admin(username)


def check_if_user_has_namespaces_to_admin(app: CustomFlask) -> bool:
    """The user can create course only if:
    - They are instance admin
    - There is a nemespace they are admin of.

    :param app: Flask application instance
    :return: True if user is a namespace admin
    """
    if app.debug:
        return True
    else:
        username = session["manytask"]["username"]
        namespace_admin_namespaces = app.storage_api.get_namespace_admin_namespaces(username)
        return len(namespace_admin_namespaces) > 0 or app.storage_api.check_if_instance_admin(username)


def has_role(
    username: str,
    required_roles: list[str] | str,
    app: CustomFlask,
    course_name: str | None = None,
    namespace_id: int | None = None,
) -> bool:
    """Check if user has at least one of the required roles.

    :param username: manytask username
    :param required_roles: Single role string or list of role strings
    :param app: Flask application instance
    :param course_name: Optional course name for course-specific roles
    :param namespace_id: Optional namespace id for namespace-specific roles
    :return: True if user has at least one of the required roles
    """
    required = {required_roles} if isinstance(required_roles, str) else set(required_roles)

    if course_name:
        access_user = next(
            (user for user in app.storage_api.get_course_access_users(course_name) if user.username == username),
            None,
        )
        if "student" in required or (access_user is not None and required.intersection(access_user.access_levels)):
            return True
    elif "instance_admin" in required and app.storage_api.check_if_instance_admin(username):
        return True

    if namespace_id is not None and "namespace_admin" in required:
        try:
            _, namespace_role = app.storage_api.get_namespace_by_id(namespace_id, username)
        except PermissionError:
            namespace_role = None
        return namespace_role == "namespace_admin"

    return False
