import copy
from rest_framework.permissions import DjangoModelPermissions, BasePermission


class CustomModelPermissions(DjangoModelPermissions):

    def __init__(self):
        self.perms_map = copy.deepcopy(self.perms_map)  # from EunChong's answer
        self.perms_map["GET"] = ["%(app_label)s.view_%(model_name)s"]
        # HEAD runs the handler of GET: it asks for the same, or it would tell
        # whoever may not read which objects exist and how big they are
        self.perms_map["HEAD"] = self.perms_map["GET"]


class CustomModelPermissionsOrMinified(DjangoModelPermissions):

    def __init__(self):
        self.perms_map = copy.deepcopy(self.perms_map)  # from EunChong's answer
        self.perms_map["GET"] = [
            "%(app_label)s.view_%(model_name)s",
            "%(app_label)s.view_minified_%(model_name)s",
        ]
        self.perms_map["HEAD"] = self.perms_map["GET"]

    def has_permission(self, request, view):
        if not request.user or (
            not request.user.is_authenticated and self.authenticated_users_only
        ):
            return False

        # Workaround to ensure DjangoModelPermissions are not applied
        # to the root view when using DefaultRouter.
        if getattr(view, "_ignore_model_permissions", False):
            return True

        queryset = self._queryset(view)
        perms = self.get_required_permissions(request.method, queryset.model)

        return any(request.user.has_perm(perm) for perm in perms)


class IsSelf(BasePermission):

    def has_object_permission(self, request, view, obj):
        # Permite el acceso solo si el usuario autenticado es el mismo que el objeto
        return obj == request.user


class CustomApiViewPermission(BasePermission):
    """
    Verify a list of custom permissions.

    To use it, add a required_permissions attribute to the view class.

    Permissions must be defined in the database and can be added through
    ngen.models.common.permission.CustomPermissionSupport.

    Fails closed: an anonymous user is refused, and so is every request to a
    view that forgot to declare required_permissions, so that a missing
    attribute cannot silently open an endpoint.

    Example:
    class MyView(APIView):
        permission_classes = [CustomApiViewPermission]
        required_permissions = ['ngen.permission_name']
    """

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False

        required_permissions = getattr(view, "required_permissions", None)
        if required_permissions is None:
            return False

        return all(request.user.has_perm(perm) for perm in required_permissions)


class CustomMethodApiViewPermission(BasePermission):
    """
    Verify a list of custom permissions, per HTTP method.

    To use it, add a required_permissions attribute to the view class.

    Permissions must be defined in the database and can be added through
    ngen.models.common.permission.CustomPermissionSupport.

    Fails closed: an anonymous user is refused, and so is a method that is not
    listed in required_permissions. OPTIONS is the only exception, since it
    carries no data and the browsable api needs it (a CORS preflight never
    gets here: the middleware answers it before any view).

    Example:
    class MyView(APIView):
        permission_classes = [CustomMethodApiViewPermission]
        required_permissions = {
            'GET': ['ngen.permission_name'],
            'HEAD': ['ngen.permission_name'],
            'POST': ['ngen.permission_name'],
            'PUT': ['ngen.permission_name'],
            'PATCH': ['ngen.permission_name'],
            # 'DELETE' not listed: the method is refused
        }

    """

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False

        if request.method == "OPTIONS":
            return True

        required_permissions = getattr(view, "required_permissions", None)
        if required_permissions is None or request.method not in required_permissions:
            return False

        return all(
            request.user.has_perm(perm) for perm in required_permissions[request.method]
        )


class ActionPermission(BasePermission):
    """
    Checks the permission, or every one of a list of them, that the view maps
    to the current action in its action_permissions attribute (keyed by action
    name, not by http method).

    Fails closed: an anonymous user is refused, and so is an action that has
    no entry, since the class usually replaces the model permissions of the
    viewset on the action that declares it. OPTIONS is the only exception,
    as in CustomMethodApiViewPermission: it carries no data and the
    browsable api needs it.
    """

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False

        if request.method == "OPTIONS":
            return True

        required = getattr(view, "action_permissions", {}).get(
            getattr(view, "action", None)
        )
        if isinstance(required, str):
            required = [required]

        if not required:
            return False

        return request.user.has_perms(required)
