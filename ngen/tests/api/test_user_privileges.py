"""
Editing users does not include making them more than one is, and the
credentials the application stores are written through the api, never read
back from it or from the audit log.
"""

from unittest.mock import patch

from auditlog.models import LogEntry
from django.contrib.auth.models import Group, Permission
from django.test import SimpleTestCase
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

from ngen.models import Analyzer, User
from ngen.utils import mask_secrets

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


def is_revoked(refresh):
    return BlacklistedToken.objects.filter(token__jti=refresh["jti"]).exists()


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

    def test_only_the_groups_one_belongs_to_can_be_given(self):
        mine = Group.objects.create(name="mine")
        other = Group.objects.create(name="other")
        self.admin.groups.add(mine)
        client = client_for(User.objects.get(pk=self.admin.pk))
        group_url = lambda group: f"http://testserver/api/groups/{group.pk}/"

        response = self.patch_target({"groups": [group_url(other)]}, client)
        self.assertEqual(response.status_code, 400)
        self.assertIn("groups", response.data)

        response = self.patch_target({"groups": [group_url(mine)]}, client)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(list(self.target.groups.all()), [mine])

        # A group the user already has stays, even if the editor lacks it
        self.target.groups.add(other)
        response = self.patch_target(
            {"groups": [group_url(mine), group_url(other)]}, client
        )
        self.assertEqual(response.status_code, 200, response.data)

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
        mine = RefreshToken.for_user(self.admin)
        other = RefreshToken.for_user(self.admin)
        self.client.cookies["refresh_token"] = str(mine)
        response = self.client.patch(
            f"/api/user/{self.admin.pk}/", {"password": "Another1!x"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(is_revoked(mine))
        self.assertTrue(is_revoked(other))

    def test_deactivating_closes_the_open_sessions(self):
        refresh = RefreshToken.for_user(self.target)
        self.patch_target({"is_active": False})
        self.assertTrue(is_revoked(refresh))

    def test_an_ordinary_edit_keeps_the_sessions(self):
        refresh = RefreshToken.for_user(self.target)
        self.patch_target({"first_name": "x"})
        self.assertFalse(is_revoked(refresh))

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
        self.assertIn("password", changes)
        self.assertNotIn(self.target.password, changes)
        self.assertNotIn("api_key", changes)
        self.assertNotIn("et-123", changes)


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

    def test_changing_the_own_password_closes_the_other_sessions(self):
        mine = RefreshToken.for_user(self.user)
        refresh = RefreshToken.for_user(self.user)
        self.client.cookies["refresh_token"] = str(mine)
        response = self.client.patch(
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
