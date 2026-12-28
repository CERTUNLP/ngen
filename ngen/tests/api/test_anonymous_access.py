"""
What a caller without credentials, or without the right permission, cannot
reach: the api fails closed, and the comments module is gone.
"""

from importlib import import_module
from importlib.util import find_spec
from types import SimpleNamespace
from unittest import skipUnless

from django.apps import apps
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.test import RequestFactory, TestCase
from rest_framework.test import APIClient, APITestCase

from ngen.models import Case, Event, User
from ngen.permissions import (
    ActionPermission,
    CustomApiViewPermission,
    CustomMethodApiViewPermission,
)

FIXTURES = ["tests/priority.json", "tests/user.json"]


def user_with(username, *codenames):
    user = User.objects.create_user(
        username=username, email=f"{username}@ngen.test", password="Secret1!x"
    )
    for codename in codenames:
        user.user_permissions.add(Permission.objects.get(codename=codename))
    return user


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


class TestAnonymousAccess(APITestCase):
    fixtures = FIXTURES

    def test_the_analysis_results_need_a_login(self):
        self.assertEqual(self.client.get("/api/eventanalysis/").status_code, 401)

    def test_the_string_identifier_needs_a_login(self):
        self.assertEqual(self.client.get("/api/stringidentifier/").status_code, 401)
        response = self.client.post(
            "/api/stringidentifier/", {"input_string": "1.1.1.1"}
        )
        self.assertEqual(response.status_code, 401)

    def test_the_search_needs_a_login(self):
        # Without Elasticsearch, as in CI, the route is answered by the
        # DisabledView, which asks for a login as well
        self.assertEqual(self.client.get("/api/search/case/").status_code, 401)

    @skipUnless(find_spec("django_elasticsearch_dsl"), "the search needs Elasticsearch")
    def test_the_search_view_asks_for_the_case_permission(self):
        from ngen.documents.case import CaseDocumentViewSet

        self.assertEqual(
            CaseDocumentViewSet.permission_classes, [CustomApiViewPermission]
        )
        self.assertEqual(CaseDocumentViewSet.required_permissions, ["ngen.view_case"])

    def test_the_comments_api_is_gone(self):
        self.assertEqual(self.client.get("/api/comment/").status_code, 404)
        response = self.client.get(
            "/api/comment/?app_name=ngen&model_name=case&model_id=1"
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get("/api/comment/1/").status_code, 404)
        self.assertEqual(self.client.post("/api/comment/create/").status_code, 404)

    def test_the_index_of_the_api_needs_a_login(self):
        self.assertEqual(self.client.get("/api/").status_code, 401)

    def test_the_network_admin_endpoints_need_a_login(self):
        for path in ("event", "case", "evidence", "network", "contact"):
            url = f"/api/networkadmin/{path}/"
            for method in ("get", "post", "options"):
                with self.subTest(method=method, url=url):
                    self.assertEqual(getattr(self.client, method)(url).status_code, 401)

    def test_what_is_public_stays_public(self):
        self.assertEqual(self.client.get("/api/health/").status_code, 200)
        self.assertEqual(self.client.get("/api/ngenconfig/").status_code, 200)


class TestPermissionClassesFailClosed(TestCase):
    fixtures = FIXTURES

    def setUp(self):
        self.factory = RequestFactory()
        self.user = user_with("plain")

    def request(self, method="GET", user=None):
        request = getattr(self.factory, method.lower())("/")
        request.user = user if user is not None else self.user
        return request

    def test_a_view_without_required_permissions_refuses_everyone(self):
        view = SimpleNamespace()
        self.assertFalse(CustomApiViewPermission().has_permission(self.request(), view))
        self.assertFalse(
            CustomMethodApiViewPermission().has_permission(self.request(), view)
        )

    def test_a_method_that_is_not_listed_is_refused(self):
        view = SimpleNamespace(required_permissions={"GET": []})
        permission = CustomMethodApiViewPermission()
        self.assertTrue(permission.has_permission(self.request(), view))
        self.assertFalse(permission.has_permission(self.request("POST"), view))
        self.assertTrue(permission.has_permission(self.request("OPTIONS"), view))

    def test_an_anonymous_user_is_refused_by_every_class(self):
        view = SimpleNamespace(
            required_permissions=[], action_permissions={}, action="list"
        )
        request = self.request(user=AnonymousUser())
        self.assertFalse(CustomApiViewPermission().has_permission(request, view))
        view.required_permissions = {"GET": []}
        self.assertFalse(CustomMethodApiViewPermission().has_permission(request, view))
        self.assertFalse(ActionPermission().has_permission(request, view))

    def test_an_action_without_an_entry_is_refused(self):
        view = SimpleNamespace(action_permissions={"other": "ngen.view_event"})
        view.action = "unmapped"
        self.assertFalse(ActionPermission().has_permission(self.request(), view))
        view.action = "other"
        self.assertFalse(ActionPermission().has_permission(self.request(), view))
        self.user.user_permissions.add(Permission.objects.get(codename="view_event"))
        request = self.request(user=User.objects.get(pk=self.user.pk))
        self.assertTrue(ActionPermission().has_permission(request, view))

    def test_the_listed_permissions_still_open_the_view(self):
        view = SimpleNamespace(required_permissions=["ngen.view_event"])
        self.assertFalse(CustomApiViewPermission().has_permission(self.request(), view))
        self.user.user_permissions.add(Permission.objects.get(codename="view_event"))
        request = self.request(user=User.objects.get(pk=self.user.pk))
        self.assertTrue(CustomApiViewPermission().has_permission(request, view))


class TestEndpointPermissions(APITestCase):
    fixtures = FIXTURES

    def setUp(self):
        self.user = user_with("plain")

    def grant(self, *codenames):
        for codename in codenames:
            self.user.user_permissions.add(Permission.objects.get(codename=codename))
        return client_for(User.objects.get(pk=self.user.pk))

    def test_the_string_identifier_asks_for_its_permissions(self):
        client = client_for(self.user)
        self.assertEqual(client.get("/api/stringidentifier/").status_code, 403)
        response = client.post("/api/stringidentifier/", {"input_string": "1.1.1.1"})
        self.assertEqual(response.status_code, 403)

        client = self.grant("view_stringidentifier", "use_stringidentifier")
        self.assertEqual(client.get("/api/stringidentifier/").status_code, 200)
        response = client.post("/api/stringidentifier/", {"input_string": "1.1.1.1"})
        self.assertEqual(response.status_code, 201)

    def test_the_analysis_results_ask_for_their_permission(self):
        self.assertEqual(
            client_for(self.user).get("/api/eventanalysis/").status_code, 403
        )
        client = self.grant("view_eventanalysis")
        self.assertEqual(client.get("/api/eventanalysis/").status_code, 200)

    def test_a_user_without_permissions_reaches_nothing_of_the_models(self):
        client = client_for(self.user)
        for url in ("/api/event/", "/api/case/", "/api/user/", "/api/analyzer/"):
            self.assertEqual(client.get(url).status_code, 403, url)


class TestEveryViewDeclaresItsPermissions(TestCase):
    """
    The default of the api is only "logged in": a view of ngen that forgets
    its permission_classes would be open to every user, where before this
    default it asked for the permissions of its model. Every view says what
    it asks for.
    """

    def test_every_view_of_ngen_declares_its_permission_classes(self):
        from django.urls import URLPattern, URLResolver, get_resolver
        from rest_framework.views import APIView

        def views(patterns):
            for pattern in patterns:
                if isinstance(pattern, URLResolver):
                    yield from views(pattern.url_patterns)
                elif isinstance(pattern, URLPattern):
                    cls = getattr(pattern.callback, "cls", None)
                    if cls is not None and issubclass(cls, APIView):
                        yield cls

        # The generic bases of DRF, whose permission_classes is the default
        generic = (
            "rest_framework.views",
            "rest_framework.generics",
            "rest_framework.viewsets",
        )

        def declares(cls):
            # Its own declaration, or one of a base that is not generic: the
            # token views of simplejwt and ObtainAuthToken open themselves on
            # purpose, they are the login
            return any(
                "permission_classes" in vars(klass)
                for klass in cls.__mro__
                if klass.__module__ not in generic
            )

        silent = sorted(
            {
                f"{cls.__module__}.{cls.__name__}"
                for cls in views(get_resolver().url_patterns)
                if cls.__module__.startswith("ngen.") and not declares(cls)
            }
        )
        self.assertEqual(silent, [])


class TestCommentsAreGone(TestCase):
    def test_the_models_have_no_comments(self):
        for model in (Case, Event):
            self.assertFalse(hasattr(model, "comments"), model)
            self.assertNotIn(
                "comments", [field.name for field in model._meta.get_fields()]
            )

    def test_the_migration_drops_populated_comment_tables(self):
        # An installation that had the module: tables with rows, the
        # migration records and the content types of the app
        from django.apps import apps
        from django.contrib.contenttypes.models import ContentType
        from django.db import connection

        from ngen.migrations import __name__ as migrations_package

        migration = __import__(
            f"{migrations_package}.0040_remove_comments", fromlist=["x"]
        )
        with connection.cursor() as cursor:
            cursor.execute(
                'CREATE TABLE "comment_comment" (id serial PRIMARY KEY, content text)'
            )
            # a table of the app that the list does not know
            cursor.execute('CREATE TABLE "comment_extra" (id serial PRIMARY KEY)')
            cursor.execute(
                'CREATE TABLE "comment_flag" (id serial PRIMARY KEY, '
                'comment_id integer REFERENCES "comment_comment"(id))'
            )
            cursor.execute("INSERT INTO \"comment_comment\" (content) VALUES ('hi')")
            cursor.execute('INSERT INTO "comment_flag" (comment_id) VALUES (1)')
            cursor.execute(
                "INSERT INTO django_migrations (app, name, applied) "
                "VALUES ('comment', '0001_initial', now())"
            )
        ContentType.objects.create(app_label="comment", model="comment")
        tables_before = connection.introspection.table_names()
        self.assertIn("comment_comment", tables_before)

        with self.assertLogs("ngen.migrations.0040_remove_comments", "WARNING") as logs:
            migration.drop_comment_tables(apps, SimpleNamespace(connection=connection))
        self.assertIn("1 comments dropped", logs.output[0])

        tables = connection.introspection.table_names()
        for table in migration.COMMENT_TABLES + ["comment_extra"]:
            self.assertNotIn(table, tables)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM django_migrations WHERE app = 'comment'"
            )
            self.assertEqual(cursor.fetchone()[0], 0)
        self.assertFalse(ContentType.objects.filter(app_label="comment").exists())
        # the rest is untouched
        self.assertIn("user", tables)


class TestPermissionsNowCheckedAreGranted(TestCase):
    """
    The roles of a running installation that call the endpoints which started
    asking for a permission get it from the migration, as the fixture gives it
    to the roles of a new installation.
    """

    fixtures = FIXTURES

    def test_the_migration_grants_what_the_forms_and_retests_need(self):
        def perm(codename):
            return Permission.objects.get(
                codename=codename, content_type__app_label="ngen"
            )

        creators = Group.objects.create(name="creators")
        creators.permissions.set([perm("add_event")])
        readers = Group.objects.create(name="readers")
        readers.permissions.set([perm("view_event")])
        grouped = user_with("grouped")
        grouped.groups.add(creators)
        direct = user_with("direct", "change_network")
        retester = user_with("retester", "can_retest_event")
        reader = user_with("reader", "view_event")
        # the network admin permissions do not bring the identifier
        network_admins = Group.objects.create(name="network admins")
        network_admins.permissions.set([perm("change_network_network_admin")])
        reports = user_with("reports", "add_event_network_admin")
        analyzes = user_with("analyzes", "add_eventanalysis")

        migration = import_module("ngen.migrations.0040_remove_comments")
        migration.grant_permissions_now_checked(apps, None)

        identify = perm("use_stringidentifier")
        self.assertTrue(creators.permissions.filter(pk=identify.pk).exists())
        self.assertFalse(readers.permissions.filter(pk=identify.pk).exists())
        # covered by the group, so not granted directly as well
        self.assertFalse(grouped.user_permissions.filter(pk=identify.pk).exists())
        self.assertTrue(grouped.has_perm("ngen.use_stringidentifier"))
        self.assertTrue(direct.user_permissions.filter(pk=identify.pk).exists())
        self.assertFalse(reader.has_perm("ngen.use_stringidentifier"))
        self.assertFalse(network_admins.permissions.filter(pk=identify.pk).exists())
        self.assertFalse(reports.has_perm("ngen.use_stringidentifier"))
        # whoever retests reads the results and the mappings the card offers
        self.assertTrue(retester.has_perm("ngen.view_eventanalysis"))
        self.assertTrue(retester.has_perm("ngen.view_analyzermapping"))
        # the card asks for both, so both go to the same people
        self.assertTrue(analyzes.has_perm("ngen.view_eventanalysis"))
        self.assertTrue(analyzes.has_perm("ngen.view_analyzermapping"))
        self.assertFalse(direct.has_perm("ngen.view_eventanalysis"))
        self.assertFalse(direct.has_perm("ngen.view_analyzermapping"))
        self.assertFalse(reader.has_perm("ngen.view_analyzermapping"))

    def test_running_the_migration_twice_changes_nothing(self):
        retester = user_with("retester", "can_retest_event")
        migration = import_module("ngen.migrations.0040_remove_comments")
        migration.grant_permissions_now_checked(apps, None)
        migration.grant_permissions_now_checked(apps, None)
        self.assertEqual(
            sorted(retester.user_permissions.values_list("codename", flat=True)),
            ["can_retest_event", "view_analyzermapping", "view_eventanalysis"],
        )

    def test_the_migration_skips_a_permission_that_does_not_exist_yet(self):
        # A fresh database: the permissions are created after the migrations
        creator = user_with("creator", "add_event")
        Permission.objects.filter(
            codename__in=["use_stringidentifier", "view_analyzermapping"]
        ).delete()
        migration = import_module("ngen.migrations.0040_remove_comments")
        migration.grant_permissions_now_checked(apps, None)
        self.assertEqual(
            list(creator.user_permissions.values_list("codename", flat=True)),
            ["add_event"],
        )


class TestEvidencePermissionsWithoutEffectAreRemoved(TestCase):
    """
    A network admin only reads evidence, so the permissions to add, change
    and delete it as one open nothing: the migration takes them away from an
    installation that has them, with their grants.
    """

    fixtures = FIXTURES

    def test_the_migration_removes_them_and_their_grants(self):
        from django.contrib.contenttypes.models import ContentType

        evidence = ContentType.objects.get(app_label="ngen", model="evidence")
        # as an installation from before has them
        gone = [
            Permission.objects.create(
                codename=f"{action}_evidence_network_admin",
                name=f"Can {action} evidence as network admin",
                content_type=evidence,
            )
            for action in ("add", "change", "delete")
        ]
        view = Permission.objects.get(codename="view_evidence_network_admin")
        group = Group.objects.create(name="holders")
        group.permissions.set(gone + [view])
        user = user_with("holder", "view_evidence_network_admin")
        user.user_permissions.add(*gone)

        migration = import_module("ngen.migrations.0040_remove_comments")
        migration.remove_evidence_permissions_without_effect(apps, None)

        self.assertEqual(
            list(group.permissions.values_list("codename", flat=True)),
            ["view_evidence_network_admin"],
        )
        self.assertEqual(
            list(user.user_permissions.values_list("codename", flat=True)),
            ["view_evidence_network_admin"],
        )
        self.assertEqual(
            Permission.objects.filter(content_type=evidence)
            .filter(codename__endswith="_network_admin")
            .count(),
            1,
        )

