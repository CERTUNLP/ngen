"""
The permissions the routes of the frontend ask for are permissions of the api.
"""

import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import Permission
from django.test import TestCase

ROUTES = Path(settings.BASE_DIR) / "frontend" / "src" / "routes.jsx"

# Asked for by the api (WhoisLookupView) and by the route of the lookup, but
# declared by no model yet: only a superuser passes either.
NOT_DECLARED_YET = {"can_do_whois"}


def route_permissions():
    """
    The codenames of every `permissions: [...]` of the routes, the ones of
    the commented routes included
    """
    source = ROUTES.read_text(encoding="utf-8")
    codenames = set()
    for permissions in re.findall(r"permissions:\s*\[([^\]]*)\]", source):
        codenames.update(re.findall(r"""["']([^"']+)["']""", permissions))
    return codenames


class FrontendRoutesPermissionsTestCase(TestCase):
    """
    A route guarded by a permission nobody can hold is a route for superusers
    only, and nothing else tells: the guard just sends everybody away. The
    routes name a permission by its codename alone, as the login tells them
    to the frontend, so what is checked is that the codename exists; whether
    it is the one the endpoint behind the route asks for is not.
    """

    def test_the_routes_are_read(self):
        codenames = route_permissions()
        self.assertGreater(len(codenames), 50)
        self.assertIn("view_case", codenames)
        self.assertIn("view_case_network_admin", codenames)

    def test_every_permission_of_a_route_exists(self):
        existing = set(Permission.objects.values_list("codename", flat=True))
        unknown = route_permissions() - existing - NOT_DECLARED_YET
        self.assertEqual(unknown, set())
