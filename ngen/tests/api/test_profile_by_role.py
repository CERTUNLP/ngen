"""
What a user of each group ngen ships with finds in their own profile.
"""

import importlib

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.urls import NoReverseMatch, reverse
from rest_framework import status
from rest_framework.test import APITestCase

from ngen.models import Priority, User

SHIPPED_GROUPS = ("Administrator", "Analist", "Incident Responder", "Network Admin")
LIST_PERMISSIONS = ("view_minified_group", "view_minified_permission")

migration = importlib.import_module(
    "ngen.migrations.0041_list_groups_and_permissions_for_shipped_groups"
)


def migrate():
    """
    What the migration runs, on the database of the test
    """
    with connection.schema_editor() as schema_editor:
        migration.grant_list_permissions(apps, schema_editor)


class ProfileOfEveryShippedGroupTestCase(APITestCase):
    """
    The groups as the fixture ships them, with a user in each one.
    """

    fixtures = ["tests/priority.json", "group.json"]

    @classmethod
    def setUpTestData(cls):
        cls.users = {}
        for position, name in enumerate(SHIPPED_GROUPS):
            user = User.objects.create_user(
                username=f"user{position}",
                email=f"user{position}@example.com",
                password="a password",
            )
            user.groups.add(Group.objects.get(name=name))
            cls.users[name] = user

    def each_role(self):
        for name, user in self.users.items():
            with self.subTest(group=name):
                self.client.force_authenticate(user=user)
                yield name, user

    def test_the_fixture_ships_the_four_groups(self):
        self.assertEqual(
            set(Group.objects.values_list("name", flat=True)), set(SHIPPED_GROUPS)
        )

    def test_reads_the_own_profile(self):
        for name, user in self.each_role():
            response = self.client.get(reverse("profile-list"))
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assertEqual([p["username"] for p in response.data], [user.username])

    def test_finds_the_name_of_the_own_groups(self):
        """
        The profile tells the groups by url, and the list of groups names it
        """
        for name, _ in self.each_role():
            profile = self.client.get(reverse("profile-list")).data[0]
            response = self.client.get(reverse("minified-group-list"))
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            names = {group["url"]: group["name"] for group in response.data}
            self.assertEqual([names.get(url) for url in profile["groups"]], [name])

    def test_finds_the_name_of_the_own_permissions(self):
        """
        The same for the permissions given to the user directly
        """
        permission = Permission.objects.get(
            codename="view_dashboard", content_type__app_label="ngen"
        )
        for _, user in self.each_role():
            user.user_permissions.add(permission)
            profile = self.client.get(reverse("profile-list")).data[0]
            response = self.client.get(reverse("minified-permission-list"))
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            names = {entry["url"]: entry["name"] for entry in response.data}
            self.assertEqual(
                [names.get(url) for url in profile["user_permissions"]],
                [permission.name],
            )

    def test_the_lists_of_groups_and_permissions_take_no_write(self):
        """
        They are lists and nothing else: nothing is added to them, and they
        have no route for one of their entries to be changed or deleted
        """
        for basename in ("minified-group", "minified-permission"):
            with self.assertRaises(NoReverseMatch):
                reverse(f"{basename}-detail", args=[1])
        for _ in self.each_role():
            for url in (
                reverse("minified-group-list"),
                reverse("minified-permission-list"),
            ):
                response = self.client.post(url, data={"name": "New"}, format="json")
                self.assertEqual(
                    response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED, url
                )

    def test_changes_the_own_priority(self):
        """
        The priority of a user is theirs to choose, whatever their group
        """
        for _, user in self.each_role():
            target = Priority.objects.exclude(pk=user.priority_id).first()
            response = self.client.patch(
                reverse("profile-detail", args=[user.pk]),
                data={"priority": reverse("priority-detail", args=[target.pk])},
                format="json",
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            user.refresh_from_db()
            self.assertEqual(user.priority, target)

    def test_does_not_reach_the_profile_of_another_user(self):
        other = self.users["Administrator"]
        for name, user in self.each_role():
            if user == other:
                continue
            url = reverse("profile-detail", args=[other.pk])
            self.assertEqual(self.client.get(url).status_code, 404)
            response = self.client.patch(url, data={"first_name": "X"}, format="json")
            self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)


class ListGroupsAndPermissionsTestCase(APITestCase):
    """
    What the two permissions open by themselves: reading the two lists, and
    nothing else. The user holds them and no other permission.
    """

    fixtures = ["tests/priority.json"]

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="reader", email="reader@example.com", password="a password"
        )
        cls.other = User.objects.create_user(
            username="other", email="other@example.com", password="a password"
        )
        cls.user.user_permissions.set(
            Permission.objects.filter(
                content_type__app_label="ngen", codename__in=LIST_PERMISSIONS
            )
        )
        cls.group = Group.objects.create(name="Some group")
        cls.permission = Permission.objects.get(
            codename="view_case", content_type__app_label="ngen"
        )

    def setUp(self):
        self.client.force_authenticate(user=self.user)

    def test_reads_the_two_lists(self):
        response = self.client.get(reverse("minified-group-list"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # the name and the url of each group, and nothing about its members
        self.assertEqual([set(group) for group in response.data], [{"url", "name"}])
        response = self.client.get(reverse("minified-permission-list"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_changes_no_group(self):
        detail = reverse("group-detail", args=[self.group.pk])
        attempts = [("post", reverse("group-list"))] + [
            (method, detail) for method in ("put", "patch", "delete")
        ]
        for method, url in attempts:
            response = getattr(self.client, method)(
                url, data={"name": "Changed", "permissions": []}, format="json"
            )
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN, f"{method} {url}"
            )
        self.assertEqual(list(Group.objects.values_list("name", flat=True)), ["Some group"])

    def test_changes_no_permission(self):
        count = Permission.objects.count()
        detail = reverse("permission-detail", args=[self.permission.pk])
        attempts = [("post", reverse("permission-list"))] + [
            (method, detail) for method in ("put", "patch", "delete")
        ]
        for method, url in attempts:
            response = getattr(self.client, method)(
                url, data={"name": "Changed"}, format="json"
            )
            self.assertEqual(
                response.status_code, status.HTTP_403_FORBIDDEN, f"{method} {url}"
            )
        self.permission.refresh_from_db()
        self.assertNotEqual(self.permission.name, "Changed")
        self.assertEqual(Permission.objects.count(), count)

    def test_reads_neither_the_whole_of_a_group_nor_of_a_permission(self):
        for url in (
            reverse("group-list"),
            reverse("group-detail", args=[self.group.pk]),
            reverse("permission-list"),
            reverse("permission-detail", args=[self.permission.pk]),
        ):
            self.assertEqual(
                self.client.get(url).status_code, status.HTTP_403_FORBIDDEN, url
            )

    def test_lists_no_user(self):
        for url in (
            reverse("user-list"),
            reverse("minified-user-list"),
            reverse("user-detail", args=[self.other.pk]),
        ):
            self.assertEqual(
                self.client.get(url).status_code, status.HTTP_403_FORBIDDEN, url
            )


class ListPermissionsMigrationTestCase(APITestCase):
    """
    The installations already running get the two permissions by migration.
    """

    def codenames(self, group):
        return set(group.permissions.values_list("codename", flat=True))

    def test_grants_them_to_the_shipped_groups_only(self):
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
                self.codenames(Group.objects.get(name=name)),
                {"view_case", *LIST_PERMISSIONS},
                name,
            )
        self.assertEqual(self.codenames(custom), {"view_case"})

    def test_creates_no_group(self):
        migrate()
        self.assertFalse(Group.objects.exists())
