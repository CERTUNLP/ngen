"""
The profile of a user: who reaches it and what its permissions open.
"""

import importlib
import json
from pathlib import Path

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from ngen.models import User

SHIPPED_GROUPS = ("Administrator", "Analist", "Incident Responder", "Network Admin")
PROFILE_PERMISSIONS = ("view_userprofile", "change_userprofile")

migration = importlib.import_module(
    "ngen.migrations.0040_profile_permissions_for_shipped_groups"
)


def migrate():
    """
    What the migration runs, on the database of the test
    """
    with connection.schema_editor() as schema_editor:
        migration.grant_profile_permissions(apps, schema_editor)


def profile_permissions():
    return Permission.objects.filter(
        content_type__app_label="ngen", codename__in=PROFILE_PERMISSIONS
    )


class ProfilePermissionsTestCase(APITestCase):
    """
    The two permissions of the profile only reach the user who holds them.
    """

    fixtures = ["tests/priority.json"]

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="own", email="own@example.com", password="a password"
        )
        cls.other = User.objects.create_user(
            username="other", email="other@example.com", password="a password"
        )
        cls.user.user_permissions.set(profile_permissions())

    def setUp(self):
        self.client.force_authenticate(user=self.user)

    def test_lists_only_the_own_profile(self):
        response = self.client.get(reverse("profile-list"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual([p["username"] for p in response.data], ["own"])

    def test_does_not_read_the_profile_of_another_user(self):
        response = self.client.get(reverse("profile-detail", args=[self.other.pk]))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_does_not_change_the_profile_of_another_user(self):
        response = self.client.patch(
            reverse("profile-detail", args=[self.other.pk]),
            data={"first_name": "Changed"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.other.refresh_from_db()
        self.assertEqual(self.other.first_name, "")

    def test_changes_the_own_name(self):
        response = self.client.patch(
            reverse("profile-detail", args=[self.user.pk]),
            data={"first_name": "Own"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Own")

    def test_does_not_raise_the_own_privileges(self):
        group = Group.objects.create(name="Some group")
        response = self.client.patch(
            reverse("profile-detail", args=[self.user.pk]),
            data={
                "is_superuser": True,
                "is_staff": True,
                "is_active": False,
                "username": "renamed",
                "email": "renamed@example.com",
                "groups": [reverse("group-detail", args=[group.pk])],
                "user_permissions": [
                    reverse("permission-detail", args=[permission.pk])
                    for permission in Permission.objects.all()[:5]
                ],
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_superuser)
        self.assertFalse(self.user.is_staff)
        self.assertTrue(self.user.is_active)
        self.assertEqual(self.user.username, "own")
        self.assertEqual(self.user.email, "own@example.com")
        self.assertFalse(self.user.groups.exists())
        self.assertEqual(
            set(self.user.user_permissions.values_list("codename", flat=True)),
            set(PROFILE_PERMISSIONS),
        )

    def test_the_password_changes_only_with_the_current_one(self):
        url = reverse("profile-detail", args=[self.user.pk])
        new = {"new_password1": "An0ther-passw0rd!", "new_password2": "An0ther-passw0rd!"}

        response = self.client.patch(
            url, data={"old_password": "not the password", **new}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("a password"))

        response = self.client.patch(
            url, data={"old_password": "a password", **new}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("An0ther-passw0rd!"))

    def test_opens_nothing_about_the_other_users(self):
        for name in (
            "user-list",
            "group-list",
            "minified-user-list",
            "minified-group-list",
            "minified-permission-list",
        ):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN, name)
        response = self.client.get(reverse("user-detail", args=[self.other.pk]))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_without_the_permissions_the_profile_is_refused(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.get(reverse("profile-list"))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        response = self.client.patch(
            reverse("profile-detail", args=[self.other.pk]),
            data={"first_name": "Changed"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)


class ProfilePermissionsOfTheShippedGroupsTestCase(APITestCase):
    """
    Every shipped group lets its users reach their profile: by the fixture on
    a new installation, by the migration on the ones already running.
    """

    def test_the_fixture_grants_them_to_every_shipped_group(self):
        path = Path(apps.get_app_config("ngen").path) / "fixtures" / "group.json"
        groups = {
            entry["fields"]["name"]: {
                codename for codename, _, _ in entry["fields"]["permissions"]
            }
            for entry in json.loads(path.read_text(encoding="utf-8"))
        }
        self.assertEqual(set(groups), set(SHIPPED_GROUPS))
        for name, codenames in groups.items():
            self.assertLessEqual(set(PROFILE_PERMISSIONS), codenames, name)

    def test_the_migration_grants_them_to_the_shipped_groups_only(self):
        other = Permission.objects.get(
            codename="view_case", content_type__app_label="ngen"
        )
        for name in SHIPPED_GROUPS:
            Group.objects.create(name=name).permissions.add(other)
        custom = Group.objects.create(name="A group of the installation")
        custom.permissions.add(other)

        # twice: the second time there is nothing left to do
        migrate()
        migrate()

        for name in SHIPPED_GROUPS:
            self.assertEqual(
                set(
                    Group.objects.get(name=name).permissions.values_list(
                        "codename", flat=True
                    )
                ),
                {"view_case", *PROFILE_PERMISSIONS},
                name,
            )
        self.assertEqual(
            list(custom.permissions.values_list("codename", flat=True)), ["view_case"]
        )

    def test_the_migration_creates_no_group(self):
        """
        On a new installation it runs before the fixture is loaded: the
        groups are not there, and it is the fixture that brings them.
        """
        migrate()
        self.assertFalse(Group.objects.exists())
