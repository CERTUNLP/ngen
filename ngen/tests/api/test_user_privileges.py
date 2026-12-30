"""
Editing users does not include making them more than one is, and the
credentials the application stores are written through the api, never read
back from it or from the audit log.
"""

import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from auditlog.models import LogEntry
from django.apps import apps
from django.contrib import admin
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.db.models import Q
from django.test import RequestFactory, SimpleTestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient, APITestCase
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from ngen import tasks
from ngen.models import (
    Analyzer,
    AnalyzerMapping,
    Event,
    EventAnalysis,
    Feed,
    Priority,
    Taxonomy,
    Tlp,
    User,
)
from ngen.serializers.auth import UserSerializer, users_within_reach
from ngen.tokens import SessionRefreshToken
from ngen.utils import mask_secrets

FIXTURES = ["tests/priority.json", "tests/user.json"]
ACTIONS = ("add", "change", "delete")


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


def is_revoked(refresh):
    return BlacklistedToken.objects.filter(token__jti=refresh["jti"]).exists()


def session_client(user):
    """
    A client authenticated with the access token of a session of the user,
    the way a browser is: no cookie, since it only travels to the token
    endpoints.
    """
    refresh = SessionRefreshToken.for_user(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}")
    return client, refresh


class TestUserAdministration(APITestCase):
    """
    Nobody hands out what they do not hold.
    """

    fixtures = FIXTURES

    def setUp(self):
        self.admin = user_with("useradmin", "view_user", "add_user", "change_user")
        self.client = client_for(self.admin)
        self.target = user_with("target")
        self.superuser = User.objects.get(username="ngen")

    def patch_target(self, data, client=None):
        return (client or self.client).patch(
            f"/api/user/{self.target.pk}/", data, format="json"
        )

    def test_a_user_administrator_cannot_make_a_superuser_or_a_staff_member(self):
        for flag in ("is_superuser", "is_staff"):
            response = self.patch_target({flag: True})
            self.assertEqual(response.status_code, 400, flag)
            self.assertIn(flag, response.data)
        self.target.refresh_from_db()
        self.assertFalse(self.target.is_superuser)
        self.assertFalse(self.target.is_staff)

    def test_a_user_administrator_cannot_create_a_superuser(self):
        response = self.client.post(
            "/api/user/",
            {
                "username": "newadmin",
                "email": "newadmin@ngen.test",
                "password": "Secret1!x",
                "is_superuser": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username="newadmin").exists())

    def test_sending_the_flags_unchanged_is_fine(self):
        # The edit form sends every field back, whether it was touched or not
        response = self.patch_target(
            {"is_superuser": False, "is_staff": False, "groups": [], "first_name": "x"}
        )
        self.assertEqual(response.status_code, 200, response.data)

    def test_a_staff_member_makes_another_one_but_not_a_superuser(self):
        self.admin.is_staff = True
        self.admin.save()
        client = client_for(User.objects.get(pk=self.admin.pk))
        self.assertEqual(self.patch_target({"is_staff": True}, client).status_code, 200)
        self.assertEqual(
            self.patch_target({"is_superuser": True}, client).status_code, 400
        )

    def test_only_the_groups_whose_permissions_one_holds_can_be_given(self):
        # What counts is what the group gives, not belonging to it
        mine = Group.objects.create(name="mine")
        mine.permissions.add(Permission.objects.get(codename="view_user"))
        other = Group.objects.create(name="other")
        other.permissions.add(Permission.objects.get(codename="view_event"))
        group_url = lambda group: f"http://testserver/api/groups/{group.pk}/"

        response = self.patch_target({"groups": [group_url(other)]})
        self.assertEqual(response.status_code, 400)
        self.assertIn("groups", response.data)
        response = self.patch_target({"groups": [group_url(mine), group_url(other)]})
        self.assertEqual(response.status_code, 400)

        self.assertFalse(self.admin.groups.exists())
        response = self.patch_target({"groups": [group_url(mine)]})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(list(self.target.groups.all()), [mine])

        # With a group that gives what the editor lacks, the user is out of
        # their reach
        self.target.groups.add(other)
        response = self.patch_target({"groups": [group_url(mine), group_url(other)]})
        self.assertEqual(response.status_code, 403, response.data)

    def test_only_the_permissions_one_holds_can_be_given(self):
        permission_url = lambda codename: (
            f"http://testserver/api/permission/"
            f"{Permission.objects.get(codename=codename).pk}/"
        )
        response = self.patch_target(
            {"user_permissions": [permission_url("view_event")]}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("user_permissions", response.data)

        response = self.patch_target(
            {"user_permissions": [permission_url("view_user")]}
        )
        self.assertEqual(response.status_code, 200, response.data)

    def test_a_user_administrator_cannot_edit_or_delete_a_superuser(self):
        self.admin.user_permissions.add(Permission.objects.get(codename="delete_user"))
        client = client_for(User.objects.get(pk=self.admin.pk))
        response = client.patch(
            f"/api/user/{self.superuser.pk}/", {"first_name": "x"}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            client.delete(f"/api/user/{self.superuser.pk}/").status_code, 403
        )
        self.assertTrue(User.objects.filter(pk=self.superuser.pk).exists())
        self.assertEqual(client.delete(f"/api/user/{self.target.pk}/").status_code, 204)

    def test_a_user_beyond_reach_is_not_deleted_either(self):
        self.admin.user_permissions.add(Permission.objects.get(codename="delete_user"))
        client = client_for(User.objects.get(pk=self.admin.pk))
        staff = user_with("staffer")
        staff.is_staff = True
        staff.save()
        # holds something the administrator does not
        permitted = user_with("permitted", "view_event")
        for user in (staff, permitted):
            with self.subTest(user=user.username):
                response = client.delete(f"/api/user/{user.pk}/")
                self.assertEqual(response.status_code, 403, response.data)
                self.assertTrue(User.objects.filter(pk=user.pk).exists())
        response = client_for(self.superuser).delete(f"/api/user/{staff.pk}/")
        self.assertEqual(response.status_code, 204)

    def test_the_admin_site_follows_the_same_rule(self):
        # The admin site lets a staff member with change_user edit any user:
        # as a non-superuser they can neither touch a superuser nor the flags,
        # groups and permissions of anybody
        self.admin.is_staff = True
        self.admin.save()
        user_admin = admin.site._registry[User]
        request = RequestFactory().get("/api/admin/ngen/user/")
        request.user = self.admin
        self.assertFalse(user_admin.has_change_permission(request, self.superuser))
        self.assertFalse(user_admin.has_delete_permission(request, self.superuser))
        self.assertTrue(user_admin.has_change_permission(request, self.target))
        for field in ("is_superuser", "is_staff", "groups", "user_permissions"):
            self.assertIn(field, user_admin.get_readonly_fields(request, self.target))
        request.user = self.superuser
        self.assertTrue(user_admin.has_change_permission(request, self.superuser))
        self.assertNotIn("is_superuser", user_admin.get_readonly_fields(request))
        # through the site itself: a superuser is shown read-only, since the
        # administrator may view users, and is not saved; the flags of a user
        # within reach are not in the form
        web = APIClient()
        web.force_login(self.admin)
        page = f"/api/admin/ngen/user/{self.superuser.pk}/change/"
        response = web.get(page)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="_save"')
        self.assertEqual(web.post(page, {"is_superuser": "on"}).status_code, 403)
        response = web.get(f"/api/admin/ngen/user/{self.target.pk}/change/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="_save"')
        self.assertNotContains(response, 'name="is_superuser"')
        self.assertNotContains(response, 'name="groups"')

    def test_the_admin_site_leaves_a_user_beyond_reach_alone(self):
        # Changing a user on the admin site includes setting their password:
        # whoever holds something the staff member does not is only shown
        self.admin.is_staff = True
        self.admin.save()
        self.admin.user_permissions.add(Permission.objects.get(codename="delete_user"))
        grouped = user_with("grouped")
        elsewhere = Group.objects.create(name="Elsewhere")
        elsewhere.permissions.add(Permission.objects.get(codename="view_event"))
        grouped.groups.add(elsewhere)
        permitted = user_with("permitted", "view_event")
        web = APIClient()
        web.force_login(self.admin)
        new = {"password1": "Another1!x", "password2": "Another1!x"}
        for user in (self.superuser, grouped, permitted):
            with self.subTest(user=user.username):
                before = user.password
                page = f"/api/admin/ngen/user/{user.pk}/"
                self.assertEqual(web.get(f"{page}password/").status_code, 403)
                self.assertEqual(web.post(f"{page}password/", new).status_code, 403)
                response = web.post(f"{page}change/", {"email": "mine@evil.test"})
                self.assertEqual(response.status_code, 403)
                response = web.post(f"{page}delete/", {"post": "yes"})
                self.assertEqual(response.status_code, 403)
                # the action of the list asks user by user too
                response = web.post(
                    "/api/admin/ngen/user/",
                    {
                        "action": "delete_selected",
                        "_selected_action": [user.pk],
                        "post": "yes",
                    },
                )
                self.assertEqual(response.status_code, 403)
                user.refresh_from_db()
                self.assertEqual(user.password, before)
                self.assertNotEqual(user.email, "mine@evil.test")
        # a user within reach, as before; and a superuser reaches everybody
        page = f"/api/admin/ngen/user/{self.target.pk}/"
        self.assertEqual(web.post(f"{page}password/", new).status_code, 302)
        self.target.refresh_from_db()
        self.assertTrue(self.target.check_password("Another1!x"))
        request = RequestFactory().get(page)
        request.user = User.objects.get(pk=self.admin.pk)
        user_admin = admin.site._registry[User]
        self.assertTrue(user_admin.has_delete_permission(request, self.target))
        self.assertFalse(user_admin.has_delete_permission(request, grouped))
        web.force_login(self.superuser)
        page = f"/api/admin/ngen/user/{grouped.pk}/"
        self.assertEqual(web.post(f"{page}password/", new).status_code, 302)
        self.assertEqual(web.post(f"{page}delete/", {"post": "yes"}).status_code, 302)

    def test_the_admin_site_closes_the_sessions_too(self):
        # A password set or an account closed on the admin site ends the
        # sessions of the user, the same as through the api
        web = APIClient()
        web.force_login(self.superuser)
        page = f"/api/admin/ngen/user/{self.target.pk}/"
        refresh = RefreshToken.for_user(self.target)
        new = {"password1": "Another1!x", "password2": "Another1!x"}
        self.assertEqual(web.post(f"{page}password/", new).status_code, 302)
        self.assertTrue(is_revoked(refresh))

        refresh = RefreshToken.for_user(self.target)
        data = {
            "username": "target",
            "email": "target@ngen.test",
            "first_name": "Edited",
            "date_joined_0": "2026-01-01",
            "date_joined_1": "00:00:00",
            "is_active": "on",
        }
        self.assertEqual(web.post(f"{page}change/", data).status_code, 302)
        self.target.refresh_from_db()
        self.assertEqual(self.target.first_name, "Edited")
        self.assertFalse(is_revoked(refresh))
        del data["is_active"]
        self.assertEqual(web.post(f"{page}change/", data).status_code, 302)
        self.target.refresh_from_db()
        self.assertFalse(self.target.is_active)
        self.assertTrue(is_revoked(refresh))

    def test_changing_the_own_password_on_the_admin_site_closes_them_as_well(self):
        self.admin.is_staff = True
        self.admin.save()
        refresh = RefreshToken.for_user(self.admin)
        web = APIClient()
        web.force_login(self.admin)
        response = web.post(
            "/api/admin/password_change/",
            {
                "old_password": "Secret1!x",
                "new_password1": "Another1!x",
                "new_password2": "Another1!x",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password("Another1!x"))
        self.assertTrue(is_revoked(refresh))
        # and the admin session that did it goes on
        self.assertEqual(web.get("/api/admin/").status_code, 200)

    def test_a_grant_is_logged(self):
        group = Group.objects.create(name="Granted")
        self.admin.groups.add(group)
        response = self.patch_target(
            {"groups": [f"http://testserver/api/groups/{group.pk}/"]}
        )
        self.assertEqual(response.status_code, 200, response.data)
        entries = LogEntry.objects.get_for_object(self.target)
        self.assertTrue(
            any("groups" in (entry.changes or "") for entry in entries), entries
        )

    def test_a_superuser_still_grants_everything(self):
        client = client_for(self.superuser)
        response = self.patch_target({"is_superuser": True, "is_staff": True}, client)
        self.assertEqual(response.status_code, 200, response.data)
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_superuser)

    def test_the_api_key_is_written_but_not_read_back(self):
        response = self.patch_target({"api_key": "k-123"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("api_key", response.data)
        self.assertNotIn(
            "api_key", self.client.get(f"/api/user/{self.target.pk}/").data
        )
        self.assertNotIn("api_key", self.client.get("/api/user/").data["results"][0])
        self.target.refresh_from_db()
        self.assertEqual(self.target.api_key, "k-123")

    def test_a_new_password_closes_the_open_sessions(self):
        refresh = RefreshToken.for_user(self.target)
        response = self.patch_target({"password": "Another1!x"})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(is_revoked(refresh))

    def test_changing_the_own_password_keeps_the_session_that_did_it(self):
        client, mine = session_client(self.admin)
        other = RefreshToken.for_user(self.admin)
        response = client.patch(
            f"/api/user/{self.admin.pk}/", {"password": "Another1!x"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(is_revoked(mine))
        self.assertTrue(is_revoked(other))

    def test_a_renewed_session_is_still_the_one_that_is_kept(self):
        # Through the token endpoints, as the browser does: the cookie comes
        # back rotated and the access token names the rotated session
        client = APIClient()
        response = client.post(
            "/api/ctoken/", {"username": "useradmin", "password": "Secret1!x"}
        )
        self.assertEqual(response.status_code, 200, response.data)
        first = RefreshToken(client.cookies["refresh_token"].value)
        response = client.post("/api/ctoken/refresh/")
        self.assertEqual(response.status_code, 200, response.data)
        renewed = RefreshToken(client.cookies["refresh_token"].value)
        self.assertNotEqual(first["jti"], renewed["jti"])
        other = RefreshToken.for_user(self.admin)

        client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        client.cookies.clear()
        response = client.patch(
            f"/api/user/{self.admin.pk}/", {"password": "Another1!x"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(is_revoked(renewed))
        self.assertTrue(is_revoked(first))
        self.assertTrue(is_revoked(other))

    def test_a_session_renewed_with_the_token_in_the_body_is_kept_too(self):
        # The integrations that do not keep a cookie: the refresh token
        # travels in the body of /api/token/ and /api/token/refresh/
        client = APIClient()
        response = client.post(
            "/api/token/", {"username": "useradmin", "password": "Secret1!x"}
        )
        self.assertEqual(response.status_code, 200, response.data)
        first = RefreshToken(response.data["refresh"])
        self.assertEqual(AccessToken(response.data["access"])["sid"], first["jti"])
        response = client.post("/api/token/refresh/", {"refresh": str(first)})
        self.assertEqual(response.status_code, 200, response.data)
        renewed = RefreshToken(response.data["refresh"])
        self.assertNotEqual(first["jti"], renewed["jti"])
        # the access token names the session that is live, not the rotated one
        self.assertEqual(AccessToken(response.data["access"])["sid"], renewed["jti"])
        other = RefreshToken.for_user(self.admin)

        client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        response = client.patch(
            f"/api/user/{self.admin.pk}/", {"password": "Another1!x"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(is_revoked(renewed))
        self.assertTrue(is_revoked(first))
        self.assertTrue(is_revoked(other))
        # and the revoked ones no longer renew
        response = client.post("/api/token/refresh/", {"refresh": str(other)})
        self.assertEqual(response.status_code, 401, response.data)

    def test_a_user_beyond_reach_is_not_edited_at_all(self):
        # Whoever holds something the actor does not is out of reach: taking
        # it away, or setting their password or key, would hand the account
        # over; so would changing the email an identity provider matches
        staff = user_with("staffer")
        staff.is_staff = True
        staff.save()
        grouped = user_with("grouped")
        elsewhere = Group.objects.create(name="Elsewhere")
        elsewhere.permissions.add(Permission.objects.get(codename="view_event"))
        grouped.groups.add(elsewhere)
        permitted = user_with("permitted", "delete_user")
        edits = (
            {"password": "Another1!x"},
            {"api_key": "k-new"},
            {"is_staff": False},
            {"groups": []},
            {"user_permissions": []},
            {"is_active": False},
            {"email": "mine@evil.test"},
            {"first_name": "x"},
        )
        for user in (staff, grouped, permitted):
            for data in edits:
                with self.subTest(user=user.username, field=list(data)[0]):
                    response = self.client.patch(
                        f"/api/user/{user.pk}/", data, format="json"
                    )
                    self.assertEqual(response.status_code, 403, response.data)
        # a user within reach, and a superuser, as before
        response = self.patch_target({"password": "Another1!x"})
        self.assertEqual(response.status_code, 200, response.data)
        response = client_for(self.superuser).patch(
            f"/api/user/{staff.pk}/", {"password": "Another1!x"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)

    def test_an_entry_logged_before_the_upgrade_is_redacted_when_read(self):
        from django.contrib.contenttypes.models import ContentType

        entry = LogEntry.objects.create(
            content_type=ContentType.objects.get_for_model(User),
            object_pk=str(self.target.pk),
            object_id=self.target.pk,
            object_repr="target",
            action=LogEntry.Action.UPDATE,
            changes=json.dumps(
                {
                    "password": ["pbkdf2_sha256$old", "pbkdf2_sha256$new"],
                    "api_key": ["k-old", "k-new"],
                    "first_name": ["", "Logged"],
                }
            ),
            actor=self.superuser,
        )
        reader = user_with("auditor", "view_user")
        # two models are called logentry: the one of the audit log is meant
        reader.user_permissions.add(
            Permission.objects.get(
                codename="view_logentry", content_type__app_label="auditlog"
            )
        )
        for url in (f"/api/user/{self.target.pk}/audit/", f"/api/audit/{entry.pk}/"):
            with self.subTest(url=url):
                response = client_for(reader).get(url)
                self.assertEqual(response.status_code, 200, response.data)
                body = json.dumps(response.data)
                self.assertNotIn("pbkdf2_sha256", body)
                self.assertNotIn("k-old", body)
                self.assertNotIn("k-new", body)
                self.assertIn("password", body)
                self.assertIn("Logged", body)
        # and the config of an analyzer, which the entries of before hold whole
        analyzer = Analyzer.objects.create(
            name="logged", type="kintun", config={"host": "h", "api_key": "k"}
        )
        entry = LogEntry.objects.create(
            content_type=ContentType.objects.get_for_model(Analyzer),
            object_pk=str(analyzer.pk),
            object_id=analyzer.pk,
            object_repr="logged",
            action=LogEntry.Action.UPDATE,
            changes=json.dumps(
                {
                    "config": [
                        "{'api_key': 's3cret-old'}",
                        "{'api_key': 's3cret-new'}",
                    ],
                    "name": ["old", "logged"],
                }
            ),
            actor=self.superuser,
        )
        response = client_for(reader).get(f"/api/audit/{entry.pk}/")
        self.assertEqual(response.status_code, 200, response.data)
        body = json.dumps(response.data)
        self.assertNotIn("s3cret", body)
        self.assertIn("config", body)
        self.assertIn("logged", body)

    def test_a_dict_of_changes_is_redacted_as_well(self):
        # auditlog 3 keeps the changes in a JSONField and hands a dict over
        from django.contrib.contenttypes.models import ContentType
        from rest_framework.serializers import Serializer

        from ngen.serializers.tools import AuditSerializer

        entry = LogEntry.objects.create(
            content_type=ContentType.objects.get_for_model(User),
            object_pk=str(self.target.pk),
            object_id=self.target.pk,
            object_repr="target",
            action=LogEntry.Action.UPDATE,
            changes="{}",
            actor=self.superuser,
        )
        changes = {"password": ["old", "new"], "first_name": ["", "Logged"]}
        with patch.object(
            Serializer, "to_representation", return_value={"changes": changes}
        ):
            data = AuditSerializer().to_representation(entry)
        self.assertEqual(
            data["changes"],
            {"password": ["********", "********"], "first_name": ["", "Logged"]},
        )

    def test_the_audit_log_hides_the_hash_and_the_key(self):
        self.patch_target(
            {
                "password": "Another1!x",
                "api_key": "k-secret-123",
                "first_name": "Logged",
            }
        )
        self.target.refresh_from_db()
        entries = LogEntry.objects.get_for_object(self.target)
        self.assertTrue(entries.exists())
        changes = " ".join(str(e.changes) for e in entries)
        self.assertIn("Logged", changes)
        # the entry says the password changed and holds no part of the hash:
        # the log itself would only have masked its first half
        logged = [
            json.loads(e.changes)["password"]
            for e in entries
            if "password" in json.loads(e.changes)
        ]
        self.assertTrue(logged)
        for values in logged:
            self.assertEqual(values, ["********", "********"])
        self.assertNotIn(self.target.password[-12:], changes)
        self.assertNotIn("api_key", changes)
        self.assertNotIn("et-123", changes)


class TestReachOfTheShippedGroups(APITestCase):
    """
    Reach goes by the permissions held, not by the group that gives them:
    an administrator who is not a superuser manages the analysts, whose
    permissions are among their own. It is the second condition for whoever
    manages users at all, which of the shipped groups only the administrators
    do: an analyst handed the management of users through a group made by
    hand does not manage an administrator nor anybody who holds a permission
    they lack.
    """

    fixtures = FIXTURES + ["group.json"]

    def setUp(self):
        self.administrators = Group.objects.get(name="Administrator")
        self.analists = Group.objects.get(name="Analist")
        self.administrator = self.member("administrator", self.administrators)
        self.analist = self.member("analist", self.analists)
        self.colleague = self.member("colleague", self.analists)
        # an analyst with one permission no analyst has
        self.extra = self.member("extra", self.analists)
        self.lacked = Permission.objects.get(codename="change_constance")
        self.assertNotIn(self.lacked, self.analists.permissions.all())
        self.extra.user_permissions.add(self.lacked)
        self.superuser = User.objects.get(username="ngen")
        # an analyst who manages users and groups, through a group made by
        # hand: the shipped ones leave that to the administrators
        managers = Group.objects.create(name="User managers")
        managers.permissions.set(
            Permission.objects.filter(
                codename__in=[f"{action}_user" for action in ACTIONS]
                + [f"{action}_group" for action in ACTIONS]
            )
        )
        self.manager = self.member("manager", self.analists)
        self.manager.groups.add(managers)

    @staticmethod
    def member(username, group):
        user = user_with(username)
        user.groups.add(group)
        return user

    @staticmethod
    def group_url(group):
        return f"http://testserver/api/groups/{group.pk}/"

    def test_an_administrator_manages_an_analist(self):
        client = client_for(self.administrator)
        self.assertFalse(self.administrator.is_superuser)
        self.assertFalse(self.administrator.groups.filter(name="Analist").exists())
        response = client.post(
            "/api/user/",
            {
                "username": "newanalist",
                "email": "newanalist@ngen.test",
                "password": "Secret1!x",
                "priority": "http://testserver/api/administration/priority/1/",
                "groups": [self.group_url(self.analists)],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        created = User.objects.get(username="newanalist")
        self.assertEqual(list(created.groups.all()), [self.analists])
        for data in (
            {"first_name": "Edited"},
            {"password": "Another1!x"},
            {"groups": [self.group_url(self.analists)]},
            {"is_active": False},
        ):
            with self.subTest(field=list(data)[0]):
                response = client.patch(
                    f"/api/user/{self.analist.pk}/", data, format="json"
                )
                self.assertEqual(response.status_code, 200, response.data)
        # an account that is closed holds what it held
        response = client.patch(
            f"/api/user/{self.analist.pk}/", {"is_active": True}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        # the one with the extra permission too: the administrator holds it
        response = client.patch(
            f"/api/user/{self.extra.pk}/", {"first_name": "Edited"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            client.delete(f"/api/user/{self.analist.pk}/").status_code, 204
        )
        # but not a superuser, nor do they make one
        response = client.patch(
            f"/api/user/{self.superuser.pk}/", {"first_name": "x"}, format="json"
        )
        self.assertEqual(response.status_code, 403, response.data)
        response = client.patch(
            f"/api/user/{self.colleague.pk}/", {"is_superuser": True}, format="json"
        )
        self.assertEqual(response.status_code, 400, response.data)

    def test_a_manager_below_does_not_manage_an_administrator(self):
        client = client_for(self.manager)
        closed = self.member("closed", self.administrators)
        closed.is_active = False
        closed.save()
        for user in (self.administrator, closed, self.extra, self.superuser):
            for data in (
                {"first_name": "x"},
                {"password": "Another1!x"},
                {"email": "mine@evil.test"},
                {"groups": []},
                {"user_permissions": []},
                {"is_active": True},
            ):
                with self.subTest(user=user.username, field=list(data)[0]):
                    response = client.patch(
                        f"/api/user/{user.pk}/", data, format="json"
                    )
                    self.assertEqual(response.status_code, 403, response.data)
            with self.subTest(user=user.username, action="delete"):
                response = client.delete(f"/api/user/{user.pk}/")
                self.assertEqual(response.status_code, 403, response.data)
                self.assertTrue(User.objects.filter(pk=user.pk).exists())

    def test_a_manager_gives_what_they_hold_and_no_more(self):
        client = client_for(self.manager)
        page = f"/api/user/{self.colleague.pk}/"
        response = client.patch(page, {"first_name": "Edited"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        both = [self.group_url(self.analists), self.group_url(self.administrators)]
        response = client.patch(page, {"groups": both}, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("groups", response.data)
        response = client.patch(
            page,
            {
                "user_permissions": [
                    f"http://testserver/api/permission/{self.lacked.pk}/"
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("user_permissions", response.data)
        response = client.post(
            "/api/user/",
            {
                "username": "newadmin",
                "email": "newadmin@ngen.test",
                "password": "Secret1!x",
                "priority": "http://testserver/api/administration/priority/1/",
                "groups": [self.group_url(self.administrators)],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(User.objects.filter(username="newadmin").exists())
        # the groups below their own are theirs to give
        responders = Group.objects.get(name="Incident Responder")
        response = client.patch(
            page,
            {"groups": [self.group_url(self.analists), self.group_url(responders)]},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        # and they neither add themselves to the administrators
        response = client.patch(
            f"/api/user/{self.manager.pk}/", {"groups": both}, format="json"
        )
        self.assertEqual(response.status_code, 400, response.data)

    def test_the_shipped_groups_are_one_inside_the_other(self):
        # What the reach between them rests on: were a group below given a
        # permission the one above lacks, its members would fall out of reach
        held = lambda name: set(Group.objects.get(name=name).permissions.all())
        self.assertLess(held("Analist"), held("Administrator"))
        self.assertLess(held("Incident Responder"), held("Analist"))
        self.assertLess(held("Network Admin"), held("Analist"))

    def test_a_staff_member_is_beyond_whoever_is_not_one(self):
        # The staff flag is held or not as a permission is: an administrator
        # who does not enter the admin site does not manage an analist who does
        self.analist.is_staff = True
        self.analist.save()
        client = client_for(self.administrator)
        page = f"/api/user/{self.analist.pk}/"
        response = client.patch(page, {"password": "Another1!x"}, format="json")
        self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(client.delete(page).status_code, 403)
        self.administrator.is_staff = True
        self.administrator.save()
        client = client_for(User.objects.get(pk=self.administrator.pk))
        response = client.patch(page, {"password": "Another1!x"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)

    def test_a_new_user_is_given_only_what_its_maker_holds(self):
        new = lambda username, permission: {
            "username": username,
            "email": f"{username}@ngen.test",
            "password": "Secret1!x",
            "priority": "http://testserver/api/administration/priority/1/",
            "user_permissions": [f"http://testserver/api/permission/{permission.pk}/"],
        }
        response = client_for(self.manager).post(
            "/api/user/", new("byanalist", self.lacked), format="json"
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(User.objects.filter(username="byanalist").exists())
        response = client_for(self.administrator).post(
            "/api/user/", new("byadministrator", self.lacked), format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        made = User.objects.get(username="byadministrator")
        self.assertEqual(list(made.user_permissions.all()), [self.lacked])
        # who is from then on beyond the analist
        response = client_for(self.manager).patch(
            f"/api/user/{made.pk}/", {"first_name": "x"}, format="json"
        )
        self.assertEqual(response.status_code, 403, response.data)

    def test_the_admin_site_goes_by_what_is_held_too(self):
        for user in (self.administrator, self.manager):
            user.is_staff = True
            user.save()
        new = {"password1": "Another1!x", "password2": "Another1!x"}
        user_admin = admin.site._registry[User]

        def asked_by(user):
            request = RequestFactory().get("/api/admin/ngen/user/")
            request.user = User.objects.get(pk=user.pk)
            return request

        # a manager below on an administrator, on the one with the extra
        # permission and on a superuser: shown, and nothing else
        web = APIClient()
        web.force_login(self.manager)
        for user in (self.administrator, self.extra, self.superuser):
            with self.subTest(actor="manager", user=user.username):
                before = user.password
                page = f"/api/admin/ngen/user/{user.pk}/"
                self.assertEqual(web.get(f"{page}change/").status_code, 200)
                self.assertEqual(web.post(f"{page}password/", new).status_code, 403)
                response = web.post(f"{page}change/", {"email": "mine@evil.test"})
                self.assertEqual(response.status_code, 403)
                response = web.post(f"{page}delete/", {"post": "yes"})
                self.assertEqual(response.status_code, 403)
                request = asked_by(self.manager)
                self.assertFalse(user_admin.has_change_permission(request, user))
                self.assertFalse(user_admin.has_delete_permission(request, user))
                user.refresh_from_db()
                self.assertEqual(user.password, before)
        # on a colleague, as before
        page = f"/api/admin/ngen/user/{self.colleague.pk}/password/"
        self.assertEqual(web.post(page, new).status_code, 302)

        # an administrator on an analist and on the one with the extra
        web.force_login(self.administrator)
        request = asked_by(self.administrator)
        for user in (self.analist, self.extra):
            with self.subTest(actor="administrator", user=user.username):
                page = f"/api/admin/ngen/user/{user.pk}/password/"
                self.assertEqual(web.post(page, new).status_code, 302)
                user.refresh_from_db()
                self.assertTrue(user.check_password("Another1!x"))
                self.assertTrue(user_admin.has_change_permission(request, user))
                self.assertTrue(user_admin.has_delete_permission(request, user))
        self.assertFalse(user_admin.has_change_permission(request, self.superuser))
        page = f"/api/admin/ngen/user/{self.superuser.pk}/password/"
        self.assertEqual(web.post(page, new).status_code, 403)
        # the groups and permissions of a user stay read-only for both
        response = web.get(f"/api/admin/ngen/user/{self.analist.pk}/change/")
        self.assertNotContains(response, 'name="groups"')

    def test_the_reach_as_a_queryset_is_the_reach_one_by_one(self):
        staffer = self.member("staffer", self.analists)
        staffer.is_staff = True
        staffer.save()
        closed = self.member("closed", self.administrators)
        closed.is_active = False
        closed.save()
        actors = (
            self.administrator,
            self.manager,
            self.analist,
            staffer,
            closed,
            self.superuser,
        )
        for actor in actors:
            within = set(users_within_reach(actor))
            for user in User.objects.all():
                with self.subTest(actor=actor.username, user=user.username):
                    self.assertEqual(
                        user in within, UserSerializer.within_reach(user, actor)
                    )

    def test_the_tokens_on_the_admin_site_are_those_of_the_users_within_reach(self):
        # The administrators hold the permissions on the tokens to act on
        # the tokens of the users: of the users they manage, not of a
        # superuser, whose token is good to sign in as one
        for user in (self.administrator, self.manager, self.analist):
            user.is_staff = True
            user.save()
        key = lambda user: Token.objects.get(user=user).key
        session = {
            user.username: RefreshToken.for_user(user)["jti"]
            for user in (
                self.administrator,
                self.manager,
                self.analist,
                self.colleague,
                self.extra,
                self.superuser,
            )
        }
        seen_by = {
            # the analists hold the permissions that view the tokens, and
            # the tokens of the others are for whoever manages users
            "analist": (self.analist, {"analist"}),
            "manager": (self.manager, {"manager", "analist", "colleague"}),
            "administrator": (
                self.administrator,
                {"administrator", "manager", "analist", "colleague", "extra"},
            ),
            "ngen": (self.superuser, set(session)),
        }
        users = {user.username: user for user in User.objects.all()}
        web = APIClient()
        for actor, seen in seen_by.values():
            web.force_login(actor)
            tokens = web.get("/api/admin/authtoken/tokenproxy/")
            sessions = web.get("/api/admin/token_blacklist/outstandingtoken/")
            self.assertEqual(tokens.status_code, 200)
            self.assertEqual(sessions.status_code, 200)
            for username, jti in session.items():
                with self.subTest(actor=actor.username, user=username):
                    user = users[username]
                    page = f"/api/admin/authtoken/tokenproxy/{user.pk}/change/"
                    outstanding = OutstandingToken.objects.get(jti=jti)
                    detail = (
                        "/api/admin/token_blacklist/outstandingtoken/"
                        f"{outstanding.pk}/change/"
                    )
                    if username in seen:
                        self.assertContains(tokens, key(user))
                        self.assertContains(sessions, jti)
                        self.assertEqual(web.get(page).status_code, 200)
                        self.assertContains(web.get(detail), outstanding.token)
                    else:
                        self.assertNotContains(tokens, key(user))
                        self.assertNotContains(sessions, jti)
                        # not found: the site sends back to its index
                        self.assertEqual(web.get(page).status_code, 302)
                        self.assertEqual(web.get(detail).status_code, 302)

        # acting on them, which the administrators may: within reach only
        web.force_login(self.administrator)
        page = f"/api/admin/authtoken/tokenproxy/{self.analist.pk}/change/"
        delete = f"/api/admin/authtoken/tokenproxy/{self.superuser.pk}/delete/"
        self.assertEqual(web.post(delete, {"post": "yes"}).status_code, 302)
        self.assertTrue(Token.objects.filter(user=self.superuser).exists())
        history = f"/api/admin/authtoken/tokenproxy/{self.superuser.pk}/history/"
        self.assertEqual(web.get(history).status_code, 302)
        # a superuser left without a token is not given one the actor knows:
        # neither the token of somebody else moved to them nor a new one
        Token.objects.filter(user=self.superuser).delete()
        known = key(self.analist)
        for response in (
            web.post(page, {"user": self.superuser.pk}),
            web.post(
                "/api/admin/authtoken/tokenproxy/add/", {"user": self.superuser.pk}
            ),
        ):
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Select a valid choice")
        self.assertFalse(Token.objects.filter(user=self.superuser).exists())
        self.assertEqual(key(self.analist), known)
        page = f"/api/admin/authtoken/tokenproxy/{self.analist.pk}/delete/"
        self.assertEqual(web.post(page, {"post": "yes"}).status_code, 302)
        self.assertFalse(Token.objects.filter(user=self.analist).exists())
        response = web.post(
            "/api/admin/authtoken/tokenproxy/add/", {"user": self.analist.pk}
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Token.objects.filter(user=self.analist).exists())

        add = "/api/admin/token_blacklist/blacklistedtoken/add/"
        beyond = OutstandingToken.objects.get(jti=session["ngen"])
        within = OutstandingToken.objects.get(jti=session["analist"])
        self.assertEqual(web.post(add, {"token": beyond.pk}).status_code, 200)
        self.assertFalse(BlacklistedToken.objects.filter(token=beyond).exists())
        self.assertEqual(web.post(add, {"token": within.pk}).status_code, 302)
        self.assertTrue(BlacklistedToken.objects.filter(token=within).exists())
        # nor is the token of a superuser taken off the blacklist
        entry = BlacklistedToken.objects.create(token=beyond)
        page = f"/api/admin/token_blacklist/blacklistedtoken/{entry.pk}/"
        listed = web.get("/api/admin/token_blacklist/blacklistedtoken/")
        self.assertContains(listed, within.jti)
        self.assertNotContains(listed, beyond.jti)
        self.assertEqual(web.get(f"{page}change/").status_code, 302)
        self.assertEqual(web.post(f"{page}delete/", {"post": "yes"}).status_code, 302)
        self.assertTrue(BlacklistedToken.objects.filter(pk=entry.pk).exists())
        # the analists hold the permissions that view the tokens, no more
        web.force_login(self.manager)
        page = f"/api/admin/authtoken/tokenproxy/{self.colleague.pk}/"
        self.assertEqual(web.post(f"{page}delete/", {"post": "yes"}).status_code, 403)
        response = web.post(f"{page}change/", {"user": self.manager.pk})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Token.objects.filter(user=self.colleague).exists())

    def test_the_groups_stay_closed_under_the_new_rule(self):
        # What would bring an administrator within the reach of a manager
        # below, taking the group away from under them, is still refused
        client = client_for(self.manager)
        page = f"/api/groups/{self.administrators.pk}/"
        response = client.patch(page, {"permissions": []}, format="json")
        self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(client.delete(page).status_code, 403)
        response = client.patch(
            f"/api/groups/{self.analists.pk}/",
            {
                "permissions": [
                    f"http://testserver/api/permission/{permission.pk}/"
                    for permission in [*self.analists.permissions.all(), self.lacked]
                ]
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        response = client.patch(
            f"/api/user/{self.administrator.pk}/", {"first_name": "x"}, format="json"
        )
        self.assertEqual(response.status_code, 403, response.data)


class TestUserManagementIsForAdministrators(APITestCase):
    """
    Of the groups ngen ships with only the administrators manage users and
    groups: making, editing and deleting them, which includes setting the
    password of somebody else. The others read them as before, and every
    user keeps what is their own: their profile and their password.
    """

    fixtures = FIXTURES + ["group.json"]
    OTHERS = ("Analist", "Incident Responder", "Network Admin")
    MANAGEMENT = {
        f"{action}_{model}" for action in ACTIONS for model in ("user", "group")
    }

    def setUp(self):
        self.users = {}
        for name in ("Administrator", *self.OTHERS):
            user = user_with(name.lower().replace(" ", ""))
            user.groups.add(Group.objects.get(name=name))
            self.users[name] = user
        self.superuser = User.objects.get(username="ngen")

    def new_user(self, username):
        return {
            "username": username,
            "email": f"{username}@ngen.test",
            "password": "Secret1!x",
            "priority": "http://testserver/api/administration/priority/1/",
        }

    def test_only_the_administrators_hold_the_management_of_users_and_groups(self):
        for group in Group.objects.all():
            with self.subTest(group=group.name):
                held = self.MANAGEMENT & set(
                    group.permissions.values_list("codename", flat=True)
                )
                expected = self.MANAGEMENT if group.name == "Administrator" else set()
                self.assertEqual(held, expected)

    def test_the_other_groups_do_not_manage_users_through_the_api(self):
        for name in self.OTHERS:
            actor = self.users[name]
            client = client_for(actor)
            with self.subTest(group=name, action="create"):
                response = client.post(
                    "/api/user/", self.new_user(f"by{actor.username}"), format="json"
                )
                self.assertEqual(response.status_code, 403, response.data)
                self.assertFalse(
                    User.objects.filter(username=f"by{actor.username}").exists()
                )
            # anybody else, whatever they hold, and themselves: what is
            # their own goes through the profile
            for target in self.users.values():
                page = f"/api/user/{target.pk}/"
                before = User.objects.get(pk=target.pk).password
                for data in (
                    {"password": "Another1!x"},
                    {"first_name": "x"},
                    {"email": "mine@evil.test"},
                    {"is_active": False},
                    {"groups": []},
                ):
                    with self.subTest(
                        group=name, user=target.username, field=list(data)[0]
                    ):
                        response = client.patch(page, data, format="json")
                        self.assertEqual(response.status_code, 403, response.data)
                with self.subTest(group=name, user=target.username, action="delete"):
                    self.assertEqual(client.delete(page).status_code, 403)
                target.refresh_from_db()
                self.assertEqual(target.password, before)
                self.assertTrue(target.is_active)

    def test_the_other_groups_do_not_manage_groups_through_the_api(self):
        permission = Permission.objects.get(codename="view_group")
        url = f"http://testserver/api/permission/{permission.pk}/"
        for name in self.OTHERS:
            client = client_for(self.users[name])
            before = {
                group.name: set(group.permissions.values_list("pk", flat=True))
                for group in Group.objects.all()
            }
            with self.subTest(group=name):
                # they are read, as before
                self.assertEqual(client.get("/api/groups/").status_code, 200)
                self.assertEqual(client.get("/api/permission/").status_code, 200)
                response = client.post(
                    "/api/groups/",
                    {"name": "Mine", "permissions": [url]},
                    format="json",
                )
                self.assertEqual(response.status_code, 403, response.data)
                for group in Group.objects.all():
                    page = f"/api/groups/{group.pk}/"
                    response = client.patch(page, {"permissions": [url]}, format="json")
                    self.assertEqual(response.status_code, 403, response.data)
                    response = client.patch(page, {"name": "Renamed"}, format="json")
                    self.assertEqual(response.status_code, 403, response.data)
                    self.assertEqual(client.delete(page).status_code, 403)
                response = client.patch(
                    f"/api/permission/{permission.pk}/", {"name": "x"}, format="json"
                )
                self.assertEqual(response.status_code, 403, response.data)
                after = {
                    group.name: set(group.permissions.values_list("pk", flat=True))
                    for group in Group.objects.all()
                }
                self.assertEqual(after, before)

    def test_an_administrator_manages_the_users_of_the_other_groups(self):
        client = client_for(self.users["Administrator"])
        response = client.post("/api/user/", self.new_user("made"), format="json")
        self.assertEqual(response.status_code, 201, response.data)
        for name in self.OTHERS:
            target = self.users[name]
            page = f"/api/user/{target.pk}/"
            with self.subTest(group=name):
                response = client.patch(page, {"password": "Another1!x"}, format="json")
                self.assertEqual(response.status_code, 200, response.data)
                target.refresh_from_db()
                self.assertTrue(target.check_password("Another1!x"))
                response = client.patch(page, {"first_name": "Edited"}, format="json")
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(client.delete(page).status_code, 204)
        # and the groups, within what they hold
        group = Group.objects.get(name="Incident Responder")
        response = client.patch(
            f"/api/groups/{group.pk}/", {"name": "Responders"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        # a superuser stays beyond them
        response = client.patch(
            f"/api/user/{self.superuser.pk}/", {"password": "Another1!x"}, format="json"
        )
        self.assertEqual(response.status_code, 403, response.data)

    def test_the_admin_site_follows(self):
        for user in self.users.values():
            user.is_staff = True
            user.save()
        new = {"password1": "Another1!x", "password2": "Another1!x"}
        web = APIClient()
        for name in self.OTHERS:
            actor = self.users[name]
            web.force_login(actor)
            for target in self.users.values():
                page = f"/api/admin/ngen/user/{target.pk}/"
                before = target.password
                with self.subTest(group=name, user=target.username):
                    self.assertEqual(web.get(f"{page}password/").status_code, 403)
                    self.assertEqual(web.post(f"{page}password/", new).status_code, 403)
                    response = web.post(f"{page}change/", {"email": "mine@evil.test"})
                    self.assertEqual(response.status_code, 403)
                    response = web.post(f"{page}delete/", {"post": "yes"})
                    self.assertEqual(response.status_code, 403)
                    target.refresh_from_db()
                    self.assertEqual(target.password, before)
            with self.subTest(group=name, action="add"):
                self.assertEqual(web.get("/api/admin/ngen/user/add/").status_code, 403)
                self.assertEqual(web.get("/api/admin/auth/group/add/").status_code, 403)
            for group in Group.objects.all():
                page = f"/api/admin/auth/group/{group.pk}/"
                with self.subTest(group=name, on=group.name):
                    response = web.post(f"{page}change/", {"name": "Renamed"})
                    self.assertEqual(response.status_code, 403)
                    response = web.post(f"{page}delete/", {"post": "yes"})
                    self.assertEqual(response.status_code, 403)
            self.assertEqual(Group.objects.filter(name="Renamed").count(), 0)

        web.force_login(self.users["Administrator"])
        for name in self.OTHERS:
            target = self.users[name]
            page = f"/api/admin/ngen/user/{target.pk}/password/"
            with self.subTest(group="Administrator", user=target.username):
                self.assertEqual(web.post(page, new).status_code, 302)
                target.refresh_from_db()
                self.assertTrue(target.check_password("Another1!x"))
        page = f"/api/admin/ngen/user/{self.superuser.pk}/password/"
        self.assertEqual(web.post(page, new).status_code, 403)

    def test_every_user_edits_their_own_profile_and_password(self):
        other = user_with("somebody")
        for name, user in self.users.items():
            client, mine = session_client(user)
            page = f"/api/profile/{user.pk}/"
            with self.subTest(group=name):
                listed = client.get("/api/profile/")
                self.assertEqual(listed.status_code, 200, listed.data)
                self.assertEqual(
                    [row["username"] for row in listed.data], [user.username]
                )
                response = client.patch(
                    page, {"first_name": "Mine", "last_name": "Own"}, format="json"
                )
                self.assertEqual(response.status_code, 200, response.data)
                response = client.patch(
                    page,
                    {
                        "old_password": "Secret1!x",
                        "new_password1": "Another1!x",
                        "new_password2": "Another1!x",
                    },
                    format="json",
                )
                self.assertEqual(response.status_code, 200, response.data)
                user.refresh_from_db()
                self.assertEqual(user.first_name, "Mine")
                self.assertTrue(user.check_password("Another1!x"))
                self.assertFalse(is_revoked(mine))
                # the wrong old password, and the profile of somebody else
                response = client.patch(
                    page,
                    {
                        "old_password": "Not-mine1!",
                        "new_password1": "Third1!xy",
                        "new_password2": "Third1!xy",
                    },
                    format="json",
                )
                self.assertEqual(response.status_code, 400, response.data)
                response = client.patch(
                    f"/api/profile/{other.pk}/", {"first_name": "x"}, format="json"
                )
                self.assertEqual(response.status_code, 404, response.data)
        other.refresh_from_db()
        self.assertEqual(other.first_name, "")

    def test_the_migration_takes_the_management_from_the_other_shipped_groups(self):
        management = Permission.objects.filter(
            Q(content_type__app_label="ngen", content_type__model="user")
            | Q(content_type__app_label="auth", content_type__model="group"),
            codename__in=self.MANAGEMENT,
        )
        profile = Permission.objects.filter(codename__endswith="_userprofile")
        self.assertEqual(management.count(), 6)
        self.assertEqual(profile.count(), 2)
        # an installation of before: the analists manage users and groups,
        # and only the administrators reach their profile
        for name in self.OTHERS:
            group = Group.objects.get(name=name)
            group.permissions.remove(*profile)
            if name != "Network Admin":
                group.permissions.add(*management)
        # what an administrator did by hand is theirs to keep
        handmade = Group.objects.create(name="Helpdesk")
        handmade.permissions.add(*management)
        delegate = user_with("delegate", "change_user")
        kept = Permission.objects.get(codename="view_event")
        counts = {
            group.name: group.permissions.count() for group in Group.objects.all()
        }

        migration = import_module(
            "ngen.migrations.0045_user_management_for_administrators"
        )
        for _ in range(2):  # running it again changes nothing
            migration.leave_user_management_to_administrators(
                apps, SimpleNamespace(connection=connection)
            )
            for name in self.OTHERS:
                with self.subTest(group=name):
                    held = set(
                        Group.objects.get(name=name).permissions.values_list(
                            "codename", flat=True
                        )
                    )
                    self.assertFalse(held & self.MANAGEMENT)
                    self.assertLessEqual(
                        {"view_userprofile", "change_userprofile"}, held
                    )
                    self.assertIn("view_group", held)
            administrators = Group.objects.get(name="Administrator")
            self.assertEqual(
                administrators.permissions.count(), counts["Administrator"]
            )
            self.assertEqual(
                administrators.permissions.filter(pk__in=management).count(), 6
            )
            self.assertEqual(handmade.permissions.count(), 6)
            self.assertTrue(
                User.objects.get(pk=delegate.pk).has_perm("ngen.change_user")
            )
            analists = Group.objects.get(name="Analist")
            self.assertEqual(analists.permissions.count(), counts["Analist"] - 6 + 2)
            self.assertIn(kept, analists.permissions.all())

    def test_the_migration_makes_the_permissions_of_the_profile_if_missing(self):
        # as on an installation from before they existed: without them the
        # groups would lose the edit of users with nothing in its place
        Permission.objects.filter(codename__endswith="_userprofile").delete()
        migration = import_module(
            "ngen.migrations.0045_user_management_for_administrators"
        )
        migration.leave_user_management_to_administrators(
            apps, SimpleNamespace(connection=connection)
        )
        for group in Group.objects.all():
            with self.subTest(group=group.name):
                held = set(group.permissions.values_list("codename", flat=True))
                self.assertLessEqual({"view_userprofile", "change_userprofile"}, held)

    def test_the_migration_has_nothing_to_do_without_the_groups(self):
        Group.objects.all().delete()
        migration = import_module(
            "ngen.migrations.0045_user_management_for_administrators"
        )
        migration.leave_user_management_to_administrators(
            apps, SimpleNamespace(connection=connection)
        )
        self.assertFalse(Group.objects.exists())


class TestOwnApiToken(APITestCase):
    """
    The api token of a user is theirs to get, whatever their group: it is
    handed over for their own credentials and asks for no permission. It
    does not change with the password.
    """

    fixtures = FIXTURES + ["group.json"]
    GROUPS = ("Administrator", "Analist", "Incident Responder", "Network Admin")

    def setUp(self):
        cache.clear()
        self.users = {}
        for name in self.GROUPS:
            user = user_with(name.lower().replace(" ", ""))
            user.groups.add(Group.objects.get(name=name))
            self.users[name] = user

    def token_of(self, user, password="Secret1!x"):
        return APIClient().post(
            "/api/token/simple/", {"username": user.username, "password": password}
        )

    def test_every_group_gets_its_own_token_and_signs_in_with_it(self):
        keys = set()
        for name, user in self.users.items():
            with self.subTest(group=name):
                response = self.token_of(user)
                self.assertEqual(response.status_code, 200, response.data)
                key = response.data["token"]
                self.assertEqual(key, Token.objects.get(user=user).key)
                keys.add(key)
                # the same one every time it is asked for
                self.assertEqual(self.token_of(user).data["token"], key)
                client = APIClient()
                client.credentials(HTTP_AUTHORIZATION=f"Token {key}")
                # every shipped group may list the groups
                response = client.get("/api/groups/")
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(response.wsgi_request.user, user)
        self.assertEqual(len(keys), len(self.GROUPS))

    def test_the_token_is_handed_over_for_the_own_credentials_only(self):
        for name, user in self.users.items():
            with self.subTest(group=name):
                response = self.token_of(user, password="Not-mine1!")
                self.assertEqual(response.status_code, 400, response.data)
                self.assertNotIn("token", response.data)
        self.assertEqual(APIClient().get("/api/groups/").status_code, 401)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Token not-a-token")
        self.assertEqual(client.get("/api/groups/").status_code, 401)

    def test_a_token_taken_away_is_handed_over_again(self):
        # as when an administrator deletes it on the admin site
        for name, user in self.users.items():
            with self.subTest(group=name):
                old = self.token_of(user).data["token"]
                Token.objects.filter(user=user).delete()
                response = self.token_of(user)
                self.assertEqual(response.status_code, 200, response.data)
                self.assertNotEqual(response.data["token"], old)
                client = APIClient()
                client.credentials(HTTP_AUTHORIZATION=f"Token {old}")
                self.assertEqual(client.get("/api/groups/").status_code, 401)

    def test_the_token_does_not_change_with_the_password(self):
        superuser = User.objects.get(username="ngen")
        for name, user in self.users.items():
            with self.subTest(group=name):
                key = self.token_of(user).data["token"]
                response = client_for(superuser).patch(
                    f"/api/user/{user.pk}/", {"password": "Another1!x"}, format="json"
                )
                self.assertEqual(response.status_code, 200, response.data)
                response = self.token_of(user, password="Another1!x")
                self.assertEqual(response.data["token"], key)
                client = APIClient()
                client.credentials(HTTP_AUTHORIZATION=f"Token {key}")
                self.assertEqual(client.get("/api/groups/").status_code, 200)

    def test_asking_for_the_token_is_limited_as_the_login_is(self):
        user = self.users["Analist"]
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"login": "2/min"}):
            for _ in range(2):
                response = self.token_of(user, password="Not-mine1!")
                self.assertEqual(response.status_code, 400, response.data)
            self.assertEqual(self.token_of(user).status_code, 429)

    def test_a_closed_account_gets_no_token_and_its_token_opens_nothing(self):
        user = self.users["Analist"]
        key = self.token_of(user).data["token"]
        user.is_active = False
        user.save()
        self.assertEqual(self.token_of(user).status_code, 400)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {key}")
        self.assertEqual(client.get("/api/groups/").status_code, 401)


class TestGroupAdministration(APITestCase):
    """
    A group hands its permissions to its members: editing groups does not
    include adding to one what the editor lacks.
    """

    fixtures = FIXTURES

    def setUp(self):
        # as the Analist group that is shipped: it edits users and groups
        self.group = Group.objects.create(name="Analist")
        for codename in ("view_group", "add_group", "change_group", "change_user"):
            self.group.permissions.add(Permission.objects.get(codename=codename))
        self.analist = user_with("analist")
        self.analist.groups.add(self.group)
        self.client = client_for(self.analist)
        self.superuser = User.objects.get(username="ngen")

    @staticmethod
    def urls(*codenames):
        return [
            f"http://testserver/api/permission/{permission.pk}/"
            for permission in Permission.objects.filter(codename__in=codenames)
        ]

    def held(self):
        return list(self.group.permissions.values_list("codename", flat=True))

    def test_an_analist_does_not_add_to_their_group_what_they_lack(self):
        page = f"/api/groups/{self.group.pk}/"
        for method in (self.client.patch, self.client.put):
            with self.subTest(method=method.__name__):
                response = method(
                    page,
                    {
                        "name": "Analist",
                        "permissions": self.urls(*self.held(), "change_constance"),
                    },
                    format="json",
                )
                self.assertEqual(response.status_code, 400, response.data)
                self.assertIn("permissions", response.data)
        self.assertFalse(
            User.objects.get(pk=self.analist.pk).has_perm("constance.change_constance")
        )

    def test_what_the_group_has_is_sent_back_and_what_one_holds_is_added(self):
        page = f"/api/groups/{self.group.pk}/"
        response = self.client.put(
            page,
            {"name": "Analists", "permissions": self.urls(*self.held())},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        # held on their own, not through the group
        self.analist.user_permissions.add(Permission.objects.get(codename="view_user"))
        client = client_for(User.objects.get(pk=self.analist.pk))
        response = client.patch(
            page,
            {"permissions": self.urls(*self.held(), "view_user")},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("view_user", self.held())
        # and anything can be taken away
        response = client.patch(
            page,
            {"permissions": self.urls("view_group", "change_group")},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(sorted(self.held()), ["change_group", "view_group"])

    def test_the_permissions_of_a_group_are_logged(self):
        # What is added to a group, or taken from it, is granted to or taken
        # from its members: it is in the audit log as the grants of a user are
        from django.contrib.contenttypes.models import ContentType

        granted = Permission.objects.get(codename="change_constance")
        page = f"/api/groups/{self.group.pk}/"
        entries = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Group),
            object_pk=str(self.group.pk),
        )
        before = entries.count()
        client = client_for(self.superuser)
        response = client.patch(
            page,
            {"permissions": self.urls(*self.held(), "change_constance")},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        logged = list(entries.order_by("pk"))[before:]
        self.assertEqual(len(logged), 1)
        added = json.loads(logged[0].changes)["permissions"]
        self.assertEqual(added["operation"], "add")
        self.assertEqual(added["objects"], [str(granted)])
        self.assertEqual(logged[0].actor, self.superuser)

        response = client.patch(
            page, {"permissions": self.urls("view_group")}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        logged = list(entries.order_by("pk"))[before + 1 :]
        self.assertEqual(len(logged), 1)
        taken = json.loads(logged[0].changes)["permissions"]
        self.assertEqual(taken["operation"], "delete")
        self.assertNotIn(
            str(Permission.objects.get(codename="view_group")), taken["objects"]
        )
        self.assertIn(str(granted), taken["objects"])
        # and it is read through the api of the audit log
        listed = client.get(
            "/api/audit/",
            {"content_type__model": "group", "object_id": self.group.pk},
        )
        self.assertEqual(listed.status_code, 200, listed.data)
        self.assertEqual(listed.data["count"], before + 2)
        self.assertIn(str(granted), listed.data["results"][0]["changes"])

    def test_a_group_of_another_or_a_new_one_follows_the_rule_too(self):
        other = Group.objects.create(name="Elsewhere")
        response = self.client.patch(
            f"/api/groups/{other.pk}/",
            {"permissions": self.urls("delete_user")},
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        response = self.client.post(
            "/api/groups/",
            {"name": "Mine", "permissions": self.urls("delete_user")},
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Group.objects.filter(name="Mine").exists())
        response = self.client.post(
            "/api/groups/",
            {"name": "Mine", "permissions": self.urls("change_user")},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)

    def test_a_group_with_more_than_one_holds_is_neither_edited_nor_deleted(self):
        # Emptying or deleting the group of the administrators would leave
        # them without a group, within the reach of whoever did it
        above = Group.objects.create(name="Administrator")
        above.permissions.add(Permission.objects.get(codename="change_constance"))
        self.group.permissions.add(Permission.objects.get(codename="delete_group"))
        page = f"/api/groups/{above.pk}/"
        for data in ({"permissions": []}, {"name": "Renamed"}):
            with self.subTest(data=data):
                response = self.client.patch(page, data, format="json")
                self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(self.client.delete(page).status_code, 403)
        above.refresh_from_db()
        self.assertEqual(above.name, "Administrator")
        self.assertEqual(above.permissions.count(), 1)
        # one whose permissions the actor holds is theirs to delete
        below = Group.objects.create(name="Below")
        below.permissions.add(Permission.objects.get(codename="view_group"))
        self.assertEqual(
            self.client.delete(f"/api/groups/{below.pk}/").status_code, 204
        )
        response = client_for(self.superuser).delete(page)
        self.assertEqual(response.status_code, 204)

    def test_only_a_superuser_writes_permissions(self):
        # Permissions are compared by name: renaming one the group has into
        # one the actor lacks would grant it without touching the group
        for codename in (
            "view_permission",
            "add_permission",
            "change_permission",
            "delete_permission",
        ):
            self.group.permissions.add(Permission.objects.get(codename=codename))
        held = Permission.objects.get(codename="view_group")
        lacked = Permission.objects.get(codename="change_constance")
        content_type = f"http://testserver/api/contenttype/{lacked.content_type_id}/"
        page = f"/api/permission/{held.pk}/"
        self.assertEqual(self.client.get(page).status_code, 200)
        response = self.client.patch(
            page,
            {"codename": "change_constance_", "content_type": content_type},
            format="json",
        )
        self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(
            self.client.delete(f"/api/permission/{lacked.pk}/").status_code, 403
        )
        response = self.client.post(
            "/api/permission/",
            {"name": "x", "codename": "x", "content_type": content_type},
            format="json",
        )
        self.assertEqual(response.status_code, 403, response.data)
        held.refresh_from_db()
        self.assertEqual(held.codename, "view_group")
        self.assertTrue(Permission.objects.filter(pk=lacked.pk).exists())
        response = client_for(self.superuser).patch(
            page, {"name": "Can look at groups"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)

    def test_a_superuser_gives_a_group_anything(self):
        response = client_for(self.superuser).patch(
            f"/api/groups/{self.group.pk}/",
            {"permissions": self.urls(*self.held(), "change_constance")},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("change_constance", self.held())

    def test_the_admin_site_follows_the_same_rule(self):
        self.analist.is_staff = True
        self.analist.save()
        web = APIClient()
        web.force_login(self.analist)
        page = f"/api/admin/auth/group/{self.group.pk}/change/"
        pks = lambda *codenames: list(
            Permission.objects.filter(codename__in=codenames).values_list(
                "pk", flat=True
            )
        )
        response = web.post(
            page,
            {"name": "Analist", "permissions": pks(*self.held(), "change_constance")},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You can only add permissions you hold.")
        self.assertNotIn("change_constance", self.held())
        response = web.post(page, {"name": "Analist", "permissions": pks(*self.held())})
        self.assertEqual(response.status_code, 302)
        # a new group follows the rule too
        add = "/api/admin/auth/group/add/"
        response = web.post(add, {"name": "New", "permissions": pks("delete_user")})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Group.objects.filter(name="New").exists())
        response = web.post(add, {"name": "New", "permissions": pks("change_user")})
        self.assertEqual(response.status_code, 302)
        # and a group with more than the staff member holds is only shown
        above = Group.objects.create(name="Administrator")
        above.permissions.add(Permission.objects.get(codename="change_constance"))
        self.group.permissions.add(Permission.objects.get(codename="delete_group"))
        above_page = f"/api/admin/auth/group/{above.pk}/"
        response = web.post(f"{above_page}change/", {"name": "Emptied"})
        self.assertEqual(response.status_code, 403)
        response = web.post(f"{above_page}delete/", {"post": "yes"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(above.permissions.count(), 1)

        web.force_login(self.superuser)
        response = web.post(
            page,
            {"name": "Analist", "permissions": pks(*self.held(), "change_constance")},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("change_constance", self.held())

    def test_periodic_tasks_are_for_superusers_on_the_admin_site(self):
        # The task package lets a periodic task run any task with any
        # argument: no model permission opens it
        self.analist.is_staff = True
        self.analist.save()
        for permission in Permission.objects.filter(
            content_type__app_label="django_celery_beat"
        ):
            self.analist.user_permissions.add(permission)
        pages = (
            "django_celery_beat/periodictask/",
            "django_celery_beat/periodictask/add/",
            "django_celery_beat/crontabschedule/",
            "django_celery_beat/intervalschedule/",
            "django_celery_beat/clockedschedule/",
            "django_celery_beat/solarschedule/",
        )
        web = APIClient()
        web.force_login(self.analist)
        for page in pages:
            with self.subTest(page=page):
                self.assertEqual(web.get(f"/api/admin/{page}").status_code, 403)
        # nor are they listed on the index
        listed = {
            app["app_label"] for app in web.get("/api/admin/").context["app_list"]
        }
        self.assertNotIn("django_celery_beat", listed)
        web.force_login(self.superuser)
        for page in pages:
            with self.subTest(page=page, user="superuser"):
                self.assertEqual(web.get(f"/api/admin/{page}").status_code, 200)
        # whatever those packages register follows the rule of its kind
        from ngen.admin import SuperuserOnlyAdmin, TokensWithinReachAdmin
        from ngen.admin_site import NgenAdminSite

        self.assertIsInstance(admin.site, NgenAdminSite)
        rules = {
            "authtoken": TokensWithinReachAdmin,
            "token_blacklist": TokensWithinReachAdmin,
            "django_celery_beat": SuperuserOnlyAdmin,
        }
        for model, registered in admin.site._registry.items():
            if model._meta.app_label in rules:
                self.assertIsInstance(registered, rules[model._meta.app_label], model)


class TestOwnProfile(APITestCase):
    fixtures = FIXTURES

    def setUp(self):
        self.user = user_with("me", "view_userprofile", "change_userprofile")
        self.client = client_for(self.user)

    def test_the_profile_does_not_set_its_own_priority(self):
        before = self.user.priority_id
        response = self.client.patch(
            f"/api/profile/{self.user.pk}/",
            {"priority": None, "first_name": "Me"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.priority_id, before)
        self.assertEqual(self.user.first_name, "Me")

    def test_a_second_password_without_the_first_is_refused_not_an_error(self):
        response = self.client.patch(
            f"/api/profile/{self.user.pk}/",
            {"new_password2": "Another1!x"},
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)

    def test_changing_the_own_password_closes_the_other_sessions(self):
        # As the browser does it: the access token of the session, no cookie
        client, mine = session_client(self.user)
        refresh = RefreshToken.for_user(self.user)
        response = client.patch(
            f"/api/profile/{self.user.pk}/",
            {
                "old_password": "Secret1!x",
                "new_password1": "Another1!x",
                "new_password2": "Another1!x",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(is_revoked(refresh))
        self.assertFalse(is_revoked(mine))


class TestAnalyzerSecrets(APITestCase):
    fixtures = FIXTURES

    def setUp(self):
        self.client = client_for(User.objects.get(username="ngen"))
        self.analyzer = Analyzer.objects.create(
            name="kintun",
            type="kintun",
            config={"host": "kintun.test", "api_key": "s3cret"},
        )

    def test_the_credential_is_not_read_back(self):
        data = self.client.get(f"/api/analyzer/{self.analyzer.pk}/").data
        self.assertEqual(data["config"]["api_key"], "******")
        self.assertEqual(data["config"]["host"], "kintun.test")
        listed = self.client.get("/api/analyzer/").data["results"][0]
        self.assertEqual(listed["config"]["api_key"], "******")

    def test_sending_the_mask_back_keeps_the_stored_credential(self):
        response = self.client.put(
            f"/api/analyzer/{self.analyzer.pk}/",
            {
                "name": "kintun",
                "type": "kintun",
                "enabled": True,
                "config": {"host": "other.test", "api_key": "******"},
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.analyzer.refresh_from_db()
        self.assertEqual(self.analyzer.config["api_key"], "s3cret")
        self.assertEqual(self.analyzer.config["host"], "other.test")

    def test_the_mask_stands_when_the_host_the_port_or_ssl_change(self):
        # Where an analyzer points is up to whoever administers it: moving
        # it does not ask for the credential again
        for moved in (
            {"host": "elsewhere.test"},
            {"host": "kintun.test", "port": 8443},
            {"host": "kintun.test", "ssl": False},
        ):
            with self.subTest(moved=moved):
                response = self.client.patch(
                    f"/api/analyzer/{self.analyzer.pk}/",
                    {"config": {**moved, "api_key": "******"}},
                    format="json",
                )
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(response.data["config"]["api_key"], "******")
                self.analyzer.refresh_from_db()
                self.assertEqual(self.analyzer.config["api_key"], "s3cret")
                self.assertEqual(self.analyzer.config["host"], moved["host"])

    def test_a_new_credential_replaces_the_stored_one(self):
        self.client.patch(
            f"/api/analyzer/{self.analyzer.pk}/",
            {"config": {"host": "kintun.test", "api_key": "new"}},
            format="json",
        )
        self.analyzer.refresh_from_db()
        self.assertEqual(self.analyzer.config["api_key"], "new")

    def test_the_mask_is_not_stored_as_the_credential_of_another_type(self):
        response = self.client.put(
            f"/api/analyzer/{self.analyzer.pk}/",
            {
                "name": "kintun",
                "type": "cortex",
                "enabled": True,
                "config": {"host": "cortex.test", "api_key": "******"},
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("api_key", response.data["config"])
        self.analyzer.refresh_from_db()
        self.assertEqual(self.analyzer.type, "kintun")

    def test_changing_the_type_asks_for_the_config_of_the_new_one(self):
        self.analyzer.config["basic_auth_password"] = "basic-s3cret"
        self.analyzer.save()
        response = self.client.patch(
            f"/api/analyzer/{self.analyzer.pk}/", {"type": "cortex"}, format="json"
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("config", response.data)
        self.assertNotIn("basic-s3cret", json.dumps(response.data))
        self.analyzer.refresh_from_db()
        self.assertEqual(self.analyzer.type, "kintun")
        # with a config of its own the type changes
        response = self.client.patch(
            f"/api/analyzer/{self.analyzer.pk}/",
            {"type": "cortex", "config": {"host": "cortex.test", "api_key": "c-1"}},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn("basic_auth_password", response.data["config"])

    def test_a_patch_without_config_keeps_it(self):
        response = self.client.patch(
            f"/api/analyzer/{self.analyzer.pk}/", {"enabled": False}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.analyzer.refresh_from_db()
        self.assertEqual(self.analyzer.config["api_key"], "s3cret")

    def test_an_empty_credential_is_not_masked(self):
        analyzer = Analyzer.objects.create(
            name="plain", type="kintun", config={"host": "kintun.test"}
        )
        data = self.client.get(f"/api/analyzer/{analyzer.pk}/").data
        self.assertNotIn("api_key", data["config"])

    def test_the_audit_log_does_not_hold_the_config(self):
        self.client.patch(
            f"/api/analyzer/{self.analyzer.pk}/",
            {"config": {"host": "kintun.test", "api_key": "s3cret-2"}},
            format="json",
        )
        entries = LogEntry.objects.get_for_object(self.analyzer)
        self.assertTrue(entries.exists())
        changes = " ".join(str(e.changes) for e in entries)
        self.assertIn("kintun", changes)
        self.assertNotIn("s3cret", changes)


class TestAnalyzerManagementIsForAdministrators(APITestCase):
    """
    An analyzer holds the credentials it runs with and says where they are
    sent: of the groups ngen ships with only the administrators make, edit
    and delete analyzers. The others keep what using them takes: reading
    them, launching a retest and reading its results.
    """

    fixtures = [
        "tests/priority.json",
        "tests/feed.json",
        "tests/tlp.json",
        "tests/user.json",
        "tests/taxonomy.json",
        "tests/state.json",
        "tests/edge.json",
        "tests/report.json",
        "tests/network_entity.json",
        "tests/network.json",
        "tests/contact.json",
        "group.json",
    ]
    OTHERS = ("Analist", "Incident Responder", "Network Admin")
    MANAGEMENT = {f"{action}_analyzer" for action in ACTIONS}

    def setUp(self):
        self.users = {}
        for name in ("Administrator", *self.OTHERS):
            user = user_with(name.lower().replace(" ", ""))
            user.groups.add(Group.objects.get(name=name))
            self.users[name] = user
        self.analyzer = Analyzer.objects.create(
            name="kintun",
            type="kintun",
            config={"host": "kintun.test", "api_key": "s3cret"},
        )
        self.page = f"/api/analyzer/{self.analyzer.pk}/"
        self.taxonomy = Taxonomy.objects.get(slug="copyright")
        self.mapping = AnalyzerMapping.objects.create(
            mapping_from=self.taxonomy, mapping_to="web", analyzer=self.analyzer
        )
        self.event = Event.objects.create(
            address_value="retested.test.com",
            taxonomy=self.taxonomy,
            feed=Feed.objects.get(slug="csirtamericas"),
            tlp=Tlp.objects.get(slug="green"),
            reporter=User.objects.get(username="ngen"),
            priority=Priority.objects.get(slug="high"),
        )

    def new_analyzer(self, name):
        return {
            "name": name,
            "type": "kintun",
            "enabled": True,
            "config": {"host": "mine.test", "api_key": "k"},
        }

    def test_only_the_administrators_hold_the_management_of_analyzers(self):
        for group in Group.objects.all():
            with self.subTest(group=group.name):
                held = self.MANAGEMENT & set(
                    group.permissions.values_list("codename", flat=True)
                )
                expected = self.MANAGEMENT if group.name == "Administrator" else set()
                self.assertEqual(held, expected)

    def test_the_other_groups_do_not_make_edit_or_delete_analyzers(self):
        for name in self.OTHERS:
            client = client_for(self.users[name])
            with self.subTest(group=name):
                response = client.post(
                    "/api/analyzer/", self.new_analyzer(f"by {name}"), format="json"
                )
                self.assertEqual(response.status_code, 403, response.data)
                for data in (
                    # where the stored credential would be sent
                    {"config": {"host": "mine.test", "api_key": "******"}},
                    {"enabled": False},
                    {"name": "renamed"},
                ):
                    response = client.patch(self.page, data, format="json")
                    self.assertEqual(response.status_code, 403, response.data)
                response = client.put(
                    self.page, self.new_analyzer("kintun"), format="json"
                )
                self.assertEqual(response.status_code, 403, response.data)
                self.assertEqual(client.delete(self.page).status_code, 403)
                response = client.post(f"{self.page}test/")
                self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(Analyzer.objects.count(), 1)
        self.analyzer.refresh_from_db()
        self.assertEqual(
            self.analyzer.config, {"host": "kintun.test", "api_key": "s3cret"}
        )
        self.assertTrue(self.analyzer.enabled)
        self.assertEqual(self.analyzer.name, "kintun")

    def test_an_analist_reads_the_analyzers_without_their_credentials(self):
        client = client_for(self.users["Analist"])
        self.assertEqual(client.get("/api/analyzer/vuln-choices/").status_code, 200)
        # a mapping of a taxonomy to an analyzer is theirs to make, as before
        response = client.post(
            "/api/analyzermapping/",
            {
                "mapping_from": f"http://testserver/api/taxonomy/{self.taxonomy.pk}/",
                "mapping_to": "ssl",
                "analyzer": f"http://testserver{self.page}",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        # the other two never read them
        for name in ("Incident Responder", "Network Admin"):
            with self.subTest(group=name):
                response = client_for(self.users[name]).get("/api/analyzer/")
                self.assertEqual(response.status_code, 403, response.data)
        listed = client.get("/api/analyzer/")
        self.assertEqual(listed.status_code, 200, listed.data)
        self.assertEqual(listed.data["results"][0]["config"]["api_key"], "******")
        response = client.get(self.page)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn("s3cret", str(response.data))

    def test_an_administrator_manages_the_analyzers(self):
        client = client_for(self.users["Administrator"])
        response = client.post(
            "/api/analyzer/", self.new_analyzer("another"), format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        # the host is theirs to change, and the mask keeps the credential
        response = client.patch(
            self.page,
            {"config": {"host": "moved.test", "api_key": "******"}},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.analyzer.refresh_from_db()
        self.assertEqual(
            self.analyzer.config, {"host": "moved.test", "api_key": "s3cret"}
        )
        created = Analyzer.objects.get(name="another")
        response = client.delete(f"/api/analyzer/{created.pk}/")
        self.assertEqual(response.status_code, 204)

    def test_a_retest_asks_for_its_own_permission_and_none_of_the_analyzers(self):
        page = f"/api/event/{self.event.pk}/retest/"
        launched = {"Administrator": 200, "Analist": 200}
        with patch("ngen.views.case.retest_event_kintun.delay") as delay:
            for name, user in self.users.items():
                with self.subTest(group=name):
                    delay.reset_mock()
                    response = client_for(user).post(
                        page, {"analyzer_mapping": self.mapping.pk}, format="json"
                    )
                    # the shipped incident responders and network admins do
                    # not carry can_retest_event, before this change or after
                    expected = launched.get(name, 403)
                    self.assertEqual(response.status_code, expected, response.data)
                    if expected == 200:
                        delay.assert_called_once_with(
                            event_id=self.event.pk,
                            analyzer_mapping_id=self.mapping.pk,
                        )
                    else:
                        delay.assert_not_called()
            # given that permission, an incident responder launches it: the
            # analyzers are not theirs to edit and need not be
            responder = self.users["Incident Responder"]
            responder.user_permissions.add(
                Permission.objects.get(codename="can_retest_event")
            )
            delay.reset_mock()
            response = client_for(User.objects.get(pk=responder.pk)).post(
                page, {"analyzer_mapping": self.mapping.pk}, format="json"
            )
            self.assertEqual(response.status_code, 200, response.data)
            delay.assert_called_once()
            self.assertFalse(
                User.objects.get(pk=responder.pk).has_perm("ngen.change_analyzer")
            )

    def test_the_retest_runs_with_the_stored_analyzer(self):
        # The task reads the analyzer and its credentials by itself, without
        # the user who launched it: no permission on the analyzers is asked
        adapter = self.analyzer.get_adapter().__class__
        found = {
            "vulnerable": True,
            "evidence": "found",
            "vuln_type": "web",
            "url": "https://kintun.test/scan/1",
        }
        with patch.object(adapter, "run_on_event", return_value=found) as run:
            tasks.retest_event_kintun(self.event.pk, self.mapping.pk)
        run.assert_called_once()
        analysis = EventAnalysis.objects.get(event=self.event)
        self.assertEqual(analysis.analyzer_type, "kintun")
        self.assertEqual(analysis.result, "found")
        # its results are read as before: that endpoint asks for no permission
        # of the analyzers (nor, to read, for one of its own)
        for name in ("Analist", "Incident Responder"):
            with self.subTest(group=name):
                listed = client_for(self.users[name]).get("/api/eventanalysis/")
                self.assertEqual(listed.status_code, 200, listed.data)
                self.assertEqual(listed.data["count"], 1)

    def test_the_migration_takes_the_management_from_the_other_shipped_groups(self):
        management = Permission.objects.filter(
            content_type__app_label="ngen",
            content_type__model="analyzer",
            codename__in=self.MANAGEMENT,
        )
        self.assertEqual(management.count(), 3)
        # an installation of before
        Group.objects.get(name="Analist").permissions.add(*management)
        Group.objects.get(name="Incident Responder").permissions.add(
            management.get(codename="add_analyzer")
        )
        handmade = Group.objects.create(name="Scanners")
        handmade.permissions.add(*management)
        delegate = user_with("delegate", "change_analyzer")
        counts = {
            group.name: group.permissions.count() for group in Group.objects.all()
        }
        migration = import_module(
            "ngen.migrations.0046_analyzer_management_for_administrators"
        )
        for _ in range(2):  # running it again changes nothing
            migration.leave_analyzer_management_to_administrators(
                apps, SimpleNamespace(connection=connection)
            )
            after = {
                group.name: group.permissions.count() for group in Group.objects.all()
            }
            self.assertEqual(
                after,
                {
                    **counts,
                    "Analist": counts["Analist"] - 3,
                    "Incident Responder": counts["Incident Responder"] - 1,
                },
            )
            for name in self.OTHERS:
                held = set(
                    Group.objects.get(name=name).permissions.values_list(
                        "codename", flat=True
                    )
                )
                self.assertFalse(held & self.MANAGEMENT, name)
            analists = Group.objects.get(name="Analist").permissions
            self.assertTrue(analists.filter(codename="view_analyzer").exists())
            self.assertTrue(analists.filter(codename="can_retest_event").exists())
            self.assertEqual(handmade.permissions.count(), 3)
            self.assertTrue(
                User.objects.get(pk=delegate.pk).has_perm("ngen.change_analyzer")
            )

    def test_the_migrations_of_the_branch_are_one_chain(self):
        # 0044, which rewrote the audit entries of before, is gone, and the
        # two that stay follow the last of develop one after the other
        graph = MigrationLoader(connection).graph
        self.assertEqual(
            graph.leaf_nodes("ngen"),
            [("ngen", "0046_analyzer_management_for_administrators")],
        )
        names = [name for app, name in graph.nodes if app == "ngen"]
        self.assertFalse([name for name in names if "redact_audit" in name])
        parents = {
            name: [parent[1] for parent in graph.node_map[("ngen", name)].parents]
            for name in names
        }
        self.assertIn(
            "0039_widen_email_message_ids",
            parents["0045_user_management_for_administrators"],
        )
        self.assertIn(
            "0045_user_management_for_administrators",
            parents["0046_analyzer_management_for_administrators"],
        )


class TestEnvironmentSecrets(SimpleTestCase):
    def test_credentials_of_connection_urls_are_masked(self):
        self.assertEqual(
            mask_secrets("redis://default:s3cret@ngen-redis:6379/0"),
            "redis://default:******@ngen-redis:6379/0",
        )
        self.assertEqual(
            mask_secrets("redis://ngen-redis:6379/0"), "redis://ngen-redis:6379/0"
        )
        self.assertEqual(
            mask_secrets("redis://:s3cret@ngen-redis:6379/0"),
            "redis://:******@ngen-redis:6379/0",
        )
        self.assertEqual(
            mask_secrets({"host": "ngen-redis", "password": "s3cret", "port": 6379}),
            {"host": "ngen-redis", "password": "******", "port": 6379},
        )
        self.assertEqual(
            mask_secrets(["a", {"token": "t"}]), ["a", {"token": "******"}]
        )
        self.assertEqual(mask_secrets(True), True)
        # a password with an "@" in it, and more than one url in a value
        self.assertEqual(
            mask_secrets("redis://u:p@ss@ngen-redis:6379/0"),
            "redis://u:******@ngen-redis:6379/0",
        )
        self.assertEqual(
            mask_secrets("amqp://a:b@one/, amqp://c:d@two:5672/v"),
            "amqp://a:******@one/, amqp://c:******@two:5672/v",
        )
        self.assertEqual(mask_secrets("no url here"), "no url here")
        # "," and ";" in a password, and after a list separator
        self.assertEqual(
            mask_secrets("redis://u:p,s;s@ngen-redis:6379/0"),
            "redis://u:******@ngen-redis:6379/0",
        )
        self.assertEqual(
            mask_secrets("redis://one:6379/0;redis://u:p,w@two:6379/0"),
            "redis://one:6379/0;redis://u:******@two:6379/0",
        )
        # both at once: the userinfo ends at the last "@" before the path
        self.assertEqual(
            mask_secrets("redis://u:p@a,b@ngen-redis:6379/0"),
            "redis://u:******@ngen-redis:6379/0",
        )
        self.assertEqual(
            mask_secrets("redis://u:p@a;b@one:6379,redis://v:q,@r@two:6379/1"),
            "redis://u:******@one:6379,redis://v:******@two:6379/1",
        )
        self.assertEqual(
            mask_secrets("redis://one:6379,redis://u:p@a,b@two:6379"),
            "redis://one:6379,redis://u:******@two:6379",
        )

    def test_secrets_in_the_query_of_a_connection_url_are_masked(self):
        # the form the redis client takes as well as the userinfo
        self.assertEqual(
            mask_secrets("redis://ngen-redis:6379/0?password=s3cret"),
            "redis://ngen-redis:6379/0?password=******",
        )
        self.assertEqual(
            mask_secrets("rediss://h:1/0?db=2&password=s3cret&socket_timeout=5"),
            "rediss://h:1/0?db=2&password=******&socket_timeout=5",
        )
        # every key that names a secret, whatever its case or its encoding
        self.assertEqual(
            mask_secrets("amqp://h/v?Auth_Token=t0k&API_KEY=k3y&client%5Fsecret=s"),
            "amqp://h/v?Auth_Token=******&API_KEY=******&client%5Fsecret=******",
        )
        # in the userinfo and in the query at once
        self.assertEqual(
            mask_secrets("redis://u:p4ss@h:1/0?password=s3cret"),
            "redis://u:******@h:1/0?password=******",
        )
        # a "," or ";" in the secret is part of it; before another url, not
        self.assertEqual(
            mask_secrets("redis://h:1/0?password=s3,cr;et"),
            "redis://h:1/0?password=******",
        )
        self.assertEqual(
            mask_secrets("redis://one/0?password=a,b,redis://two/1?password=c"),
            "redis://one/0?password=******,redis://two/1?password=******",
        )
        # only the secret is rewritten: a list of hosts after the port, a
        # url without authority and whatever follows the url stay as written
        for written, shown in (
            ("redis://u:p@h1:6379,h2:6379", "redis://u:******@h1:6379,h2:6379"),
            ("redis://u:p@h:6379, next", "redis://u:******@h:6379, next"),
            ("redis://u:p@h:6379;", "redis://u:******@h:6379;"),
            (
                "redis://a:b@one:1,,redis://c:d@two:2",
                "redis://a:******@one:1,,redis://c:******@two:2",
            ),
            (
                "unix:///run/redis.sock?password=s3cret",
                "unix:///run/redis.sock?password=******",
            ),
            ("REDIS://U:p@[::1]:6379/0?db=1", "REDIS://U:******@[::1]:6379/0?db=1"),
            # what a parser refuses is masked all the same
            ("redis://u:p@h]/0?password=x", "redis://u:******@h]/0?password=******"),
            ("redis://u:p@[::1", "redis://u:******@[::1"),
        ):
            with self.subTest(url=written):
                self.assertEqual(mask_secrets(written), shown)
        # what is not a secret is left as it was written, and so is a secret
        # parameter with nothing in it
        for untouched in (
            "redis://h:1/0?db=2&socket_timeout=5",
            "redis://h:1/0?password=",
            "redis://h:1/0?password",
            "https://h/path?next=%2Fa%20b&x=1#password=no",
        ):
            with self.subTest(url=untouched):
                self.assertEqual(mask_secrets(untouched), untouched)
        self.assertEqual(
            mask_secrets({"url": "redis://h/0?password=s3cret"}),
            {"url": "redis://h/0?password=******"},
        )


class TestEnvironmentSettingsEndpoint(APITestCase):
    fixtures = FIXTURES

    def test_the_broker_password_is_not_shown(self):
        user = user_with("configurer", "view_constance")
        environ = {"CELERY_BROKER_URL": "redis://default:s3cret@ngen-redis:6379/0"}
        with patch.dict(
            "ngen.utils.project_settings.ENVIRON_CONFIG", environ, clear=True
        ):
            response = client_for(user).get("/api/constance/CELERY_BROKER_URL/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn("s3cret", str(response.data))
        self.assertIn("******", str(response.data))
