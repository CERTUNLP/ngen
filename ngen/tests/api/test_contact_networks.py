"""
GET /api/contact/networks/?email=... : the contact behind an email and the
active networks it is directly attached to, for systems that authorize their
own users with ngen's constituency.
"""

from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from ngen import models
from ngen.tests.api.api_test_case_with_login import APITestCaseWithLogin

EMAIL = "soporte@cert.unlp.edu.ar"


class TestContactNetworks(APITestCaseWithLogin):
    fixtures = [
        "tests/priority.json",
        "tests/user.json",
        "tests/network_entity.json",
        "tests/network.json",
        "tests/contact.json",
    ]

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.url = reverse("contact-networks")
        cls.contact = models.Contact.objects.get(username=EMAIL)
        cls.entity = models.NetworkEntity.objects.get(pk=1)
        # A network the contact owns but that is no longer active
        cls.inactive = models.Network.objects.create(
            cidr="10.0.0.0/8", active=False, network_entity=cls.entity
        )
        cls.inactive.contacts.add(cls.contact)
        # A network of somebody else, inside one of the contact's networks
        cls.other = models.Contact.objects.create(
            name="Other", username="other@example.com", type="email", role="abuse"
        )
        cls.foreign = models.Network.objects.create(
            cidr="163.10.5.0/24", network_entity=cls.entity
        )
        cls.foreign.contacts.add(cls.other)

    def setUp(self):
        super().setUp()
        # the throttle counts in the cache, which outlives a test
        cache.clear()

    def lookup(self, email, client=None):
        return (client or self.client).get(self.url, {"email": email})

    def test_returns_the_contact_and_its_active_networks(self):
        response = self.lookup(EMAIL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.contact.pk)
        self.assertEqual(response.data["username"], EMAIL)
        self.assertEqual(response.data["name"], "Soporte CERT")
        self.assertEqual(response.data["type"], "email")
        self.assertEqual(response.data["role"], "administrative")
        self.assertEqual(response.data["priority"], "Very Low")
        self.assertEqual(
            response.data["priority_severity"], self.contact.priority.severity
        )
        networks = {n["id"]: n for n in response.data["networks"]}
        self.assertEqual(set(networks), {4, 5, 6})
        self.assertEqual(networks[4]["cidr"], "163.10.0.0/16")
        self.assertIsNone(networks[4]["domain"])
        self.assertEqual(networks[4]["type"], "internal")
        self.assertEqual(
            networks[4]["network_entity"],
            {"id": self.entity.pk, "name": self.entity.name, "active": True},
        )
        self.assertEqual(networks[6]["domain"], "unlp.edu.ar")
        self.assertIsNone(networks[6]["cidr"])

    def test_inactive_networks_are_left_out(self):
        response = self.lookup(EMAIL)
        self.assertNotIn(self.inactive.pk, [n["id"] for n in response.data["networks"]])

    def test_subnetworks_of_other_contacts_are_not_reported(self):
        response = self.lookup(EMAIL)
        self.assertNotIn(self.foreign.pk, [n["id"] for n in response.data["networks"]])
        response = self.lookup("other@example.com")
        self.assertEqual(
            [n["id"] for n in response.data["networks"]], [self.foreign.pk]
        )

    def test_network_without_entity(self):
        orphan = models.Network.objects.create(cidr="192.168.0.0/16")
        orphan.contacts.add(self.contact)
        response = self.lookup(EMAIL)
        networks = {n["id"]: n for n in response.data["networks"]}
        self.assertIsNone(networks[orphan.pk]["network_entity"])

    def test_inactive_entity_is_reported_not_applied(self):
        inactive_entity = models.NetworkEntity.objects.create(name="Gone", active=False)
        network = models.Network.objects.create(
            cidr="172.16.0.0/12", network_entity=inactive_entity
        )
        network.contacts.add(self.contact)
        response = self.lookup(EMAIL)
        networks = {n["id"]: n for n in response.data["networks"]}
        self.assertIn(network.pk, networks)
        self.assertFalse(networks[network.pk]["network_entity"]["active"])

    def test_answer_carries_no_users_keys_or_links(self):
        response = self.lookup(EMAIL)
        self.assertEqual(
            set(response.data),
            {
                "id",
                "name",
                "username",
                "type",
                "role",
                "priority",
                "priority_severity",
                "networks",
            },
        )
        self.assertEqual(
            set(response.data["networks"][0]),
            {"id", "cidr", "domain", "type", "network_entity"},
        )

    def test_match_ignores_case_and_surrounding_spaces(self):
        response = self.lookup("  Soporte@CERT.unlp.edu.ar ")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.contact.pk)

    def test_match_is_whole_not_partial(self):
        for partial in [
            "oporte@cert.unlp.edu.ar",
            "soporte@unlp.edu.ar",
            "soporte@cert.unlp.edu",
            # what the database would take for a wildcard is just a character
            "%@cert.unlp.edu.ar",
            "s_porte@cert.unlp.edu.ar",
        ]:
            response = self.lookup(partial)
            self.assertEqual(response.status_code, 404, partial)

    def test_unknown_email_is_404(self):
        response = self.lookup("nobody@example.com")
        self.assertEqual(response.status_code, 404)

    def test_contact_of_another_type_is_not_matched(self):
        models.Contact.objects.create(
            name="Phone", username="phone@example.com", type="phone", role="noc"
        )
        response = self.lookup("phone@example.com")
        self.assertEqual(response.status_code, 404)

    def test_exact_spelling_wins_when_two_contacts_differ_only_in_case(self):
        upper = models.Contact.objects.create(
            name="Upper", username=EMAIL.upper(), type="email", role="noc"
        )
        response = self.lookup(EMAIL)
        self.assertEqual(response.data["id"], self.contact.pk)
        response = self.lookup(EMAIL.upper())
        self.assertEqual(response.data["id"], upper.pk)
        # Neither spelling: the oldest contact answers
        response = self.lookup(EMAIL.capitalize())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.contact.pk)

    def test_missing_or_empty_email_is_400(self):
        for response in [
            self.client.get(self.url),
            self.lookup(""),
            self.lookup("   "),
        ]:
            self.assertEqual(response.status_code, 400)
            self.assertIn("email", response.data)

    def test_malformed_email_is_400(self):
        for malformed in [
            "soporte",
            "cert.unlp.edu.ar",
            "soporte@",
            "soporte@cert unlp.edu.ar",
            "soporte@cert.unlp.edu.ar\x00",
            "\x00",
        ]:
            response = self.lookup(malformed)
            self.assertEqual(response.status_code, 400, repr(malformed))
            self.assertIn("email", response.data)

    def test_email_longer_than_a_username_is_400(self):
        domain = "@example.com"
        response = self.lookup("a" * (256 - len(domain)) + domain)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["email"][0].code, "max_length")
        # as long as a username can be: looked up, and nobody has it
        response = self.lookup("a" * (255 - len(domain)) + domain)
        self.assertEqual(response.status_code, 404)

    def test_last_email_counts_when_it_comes_twice(self):
        response = self.client.get(f"{self.url}?email=nobody@example.com&email={EMAIL}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.contact.pk)
        response = self.client.get(f"{self.url}?email={EMAIL}&email=soporte")
        self.assertEqual(response.status_code, 400)

    def test_contact_without_priority(self):
        # the api always gives a contact a priority; one loaded otherwise may
        # have none
        models.Contact.objects.filter(pk=self.contact.pk).update(priority=None)
        response = self.lookup(EMAIL)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["priority"])
        self.assertIsNone(response.data["priority_severity"])
        self.assertEqual(len(response.data["networks"]), 3)

    def test_contact_with_only_inactive_networks(self):
        # a known contact that is responsible for nothing right now is still
        # answered, with no networks: 404 is for the email nobody has
        idle = models.Contact.objects.create(
            name="Idle", username="idle@example.com", type="email", role="noc"
        )
        self.inactive.contacts.add(idle)
        response = self.lookup("idle@example.com")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], idle.pk)
        self.assertEqual(response.data["networks"], [])

    def test_schema_describes_the_lookup(self):
        response = self.client.get(reverse("schema"), {"format": "json"})
        self.assertEqual(response.status_code, 200)
        operation = response.data["paths"]["/api/contact/networks/"]["get"]
        self.assertEqual(set(operation["responses"]), {"200", "400", "404"})
        self.assertEqual([p["name"] for p in operation["parameters"]], ["email"])
        answer = response.data["components"]["schemas"]["ContactNetworks"]
        self.assertEqual(
            set(answer["properties"]),
            {
                "id",
                "name",
                "username",
                "type",
                "role",
                "priority",
                "priority_severity",
                "networks",
            },
        )
        severity = answer["properties"]["priority_severity"]
        self.assertEqual(severity["type"], "integer")
        self.assertTrue(severity["nullable"])
        self.assertTrue(severity["readOnly"])

    def test_only_get_is_allowed(self):
        response = self.client.post(self.url, {"email": EMAIL})
        self.assertEqual(response.status_code, 405)

    def test_anonymous_is_refused(self):
        response = self.lookup(EMAIL, APIClient())
        self.assertEqual(response.status_code, 401)

    def test_needs_the_permission_not_the_contact_or_network_ones(self):
        user = models.User.objects.create_user(
            "integration", "integration@example.com", "x"
        )
        client = APIClient()
        client.force_authenticate(user)
        self.assertEqual(self.lookup(EMAIL, client).status_code, 403)

        for codename in ["view_contact", "view_network"]:
            user.user_permissions.add(
                Permission.objects.get(
                    codename=codename, content_type__app_label="ngen"
                )
            )
        user = models.User.objects.get(pk=user.pk)
        client.force_authenticate(user)
        self.assertEqual(self.lookup(EMAIL, client).status_code, 403)

        user.user_permissions.set(
            [Permission.objects.get(codename="view_contact_networks")]
        )
        user = models.User.objects.get(pk=user.pk)
        client.force_authenticate(user)
        self.assertEqual(self.lookup(EMAIL, client).status_code, 200)
        # ...and that permission opens nothing else of the constituency
        self.assertEqual(client.get(reverse("contact-list")).status_code, 403)
        self.assertEqual(client.get(reverse("network-list")).status_code, 403)

    def test_integration_account_with_api_token(self):
        user = models.User.objects.create_user(
            "integration", "integration@example.com", "x"
        )
        user.user_permissions.add(
            Permission.objects.get(codename="view_contact_networks")
        )
        token, _ = Token.objects.get_or_create(user=user)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        response = self.lookup(EMAIL, client)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["username"], EMAIL)

    # DRF reads the rates once, when it is imported, so overriding the setting
    # afterwards changes nothing: the table it kept is what has to be patched
    @patch.dict(
        "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
        {"contact_networks": "3/min"},
    )
    def test_asking_too_often_is_refused(self):
        user = models.User.objects.create_user(
            "integration", "integration@example.com", "x"
        )
        user.user_permissions.add(
            Permission.objects.get(codename="view_contact_networks")
        )
        client = APIClient()
        client.force_authenticate(user)
        for _ in range(3):
            self.assertEqual(self.lookup(EMAIL, client).status_code, 200)
        self.assertEqual(self.lookup(EMAIL, client).status_code, 429)
        # The limit is per account: another one is not affected
        self.assertEqual(self.lookup(EMAIL).status_code, 200)


class TestContactNetworksPermissionGrant(APITestCaseWithLogin):
    """
    The roles that already see contacts and networks get the lookup, both in
    the fixture of a new installation and, through the migration, in the
    groups and users of a running one.
    """

    fixtures = ["tests/priority.json", "tests/user.json", "group.json"]

    def test_fixture_grants_it_to_the_roles_that_see_contacts_and_networks(self):
        for name in ["Administrator", "Analist"]:
            group = Group.objects.get(name=name)
            self.assertTrue(
                group.permissions.filter(codename="view_contact_networks").exists(),
                name,
            )
        for name in ["Incident Responder", "Network Admin"]:
            group = Group.objects.get(name=name)
            self.assertFalse(
                group.permissions.filter(codename="view_contact_networks").exists(),
                name,
            )

    def test_migration_grants_it_to_groups_and_users_that_see_both(self):
        lookup = Permission.objects.get(codename="view_contact_networks")

        def ngen_perm(codename):
            return Permission.objects.get(
                codename=codename, content_type__app_label="ngen"
            )

        both = Group.objects.create(name="both")
        both.permissions.set([ngen_perm("view_contact"), ngen_perm("view_network")])
        only_contacts = Group.objects.create(name="only contacts")
        only_contacts.permissions.set([ngen_perm("view_contact")])
        user = models.User.objects.create_user("direct", "direct@example.com", "x")
        user.user_permissions.set(
            [ngen_perm("view_contact"), ngen_perm("view_network")]
        )
        Group.objects.get(name="Analist").permissions.remove(lookup)

        migration = import_module("ngen.migrations.0043_contact_networks_permission")
        migration.grant_to_contact_viewers(apps, None)

        self.assertTrue(both.permissions.filter(pk=lookup.pk).exists())
        self.assertFalse(only_contacts.permissions.filter(pk=lookup.pk).exists())
        self.assertTrue(user.user_permissions.filter(pk=lookup.pk).exists())
        analist = Group.objects.get(name="Analist")
        self.assertTrue(analist.permissions.filter(pk=lookup.pk).exists())

    def test_migration_grants_it_to_users_that_see_both_through_a_mix(self):
        lookup = Permission.objects.get(codename="view_contact_networks")

        def ngen_perm(codename):
            return Permission.objects.get(
                codename=codename, content_type__app_label="ngen"
            )

        def user_in(username, group, *codenames):
            user = models.User.objects.create_user(
                username, f"{username}@example.com", "x"
            )
            user.groups.add(group)
            user.user_permissions.set([ngen_perm(c) for c in codenames])
            return user

        contacts = Group.objects.create(name="contacts")
        contacts.permissions.set([ngen_perm("view_contact")])
        networks = Group.objects.create(name="networks")
        networks.permissions.set([ngen_perm("view_network")])
        both = Group.objects.create(name="both")
        both.permissions.set([ngen_perm("view_contact"), ngen_perm("view_network")])
        # one permission from the group, the other one directly
        mixed = user_in("mixed", networks, "view_contact")
        # one group for each of the two
        two_groups = user_in("two_groups", contacts)
        two_groups.groups.add(networks)
        # covered by the group, so not granted directly as well
        grouped = user_in("grouped", both)
        # sees the contacts twice and the networks never
        contacts_only = user_in("contacts_only", contacts, "view_contact")

        migration = import_module("ngen.migrations.0043_contact_networks_permission")
        migration.grant_to_contact_viewers(apps, None)

        self.assertTrue(mixed.user_permissions.filter(pk=lookup.pk).exists())
        self.assertTrue(two_groups.user_permissions.filter(pk=lookup.pk).exists())
        self.assertTrue(both.permissions.filter(pk=lookup.pk).exists())
        self.assertFalse(grouped.user_permissions.filter(pk=lookup.pk).exists())
        self.assertFalse(contacts_only.user_permissions.filter(pk=lookup.pk).exists())
        for group in (contacts, networks):
            self.assertFalse(group.permissions.filter(pk=lookup.pk).exists())
        for user in (mixed, two_groups, grouped):
            self.assertTrue(user.has_perm("ngen.view_contact_networks"), user)
        self.assertFalse(contacts_only.has_perm("ngen.view_contact_networks"))


class TestContactNetworksFactoryRoles(APITestCaseWithLogin):
    """
    The lookup as each of the groups a new installation comes with: the ones
    that see contacts and networks may ask, the others may not. The tests
    above ask as a superuser or with the permission given by hand, which says
    nothing about what a role gets.
    """

    fixtures = [
        "tests/priority.json",
        "tests/user.json",
        "tests/network_entity.json",
        "tests/network.json",
        "tests/contact.json",
        "group.json",
    ]

    def setUp(self):
        super().setUp()
        cache.clear()

    def client_in(self, group_name):
        username = group_name.lower().replace(" ", "_")
        user = models.User.objects.create_user(username, f"{username}@example.com", "x")
        user.groups.set([Group.objects.get(name=group_name)])
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.user_permissions.exists())
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_the_groups_of_a_new_installation_are_the_ones_tested(self):
        self.assertEqual(
            set(Group.objects.values_list("name", flat=True)),
            {"Administrator", "Analist", "Incident Responder", "Network Admin"},
        )

    def test_roles_that_see_contacts_and_networks_may_look_up(self):
        url = reverse("contact-networks")
        for name in ["Administrator", "Analist"]:
            client = self.client_in(name)
            response = client.get(url, {"email": EMAIL})
            self.assertEqual(response.status_code, 200, name)
            self.assertEqual(response.data["username"], EMAIL, name)
            self.assertEqual(len(response.data["networks"]), 3, name)
            # an email nobody has is told apart from one that may not be asked
            response = client.get(url, {"email": "nobody@example.com"})
            self.assertEqual(response.status_code, 404, name)

    def test_the_other_roles_may_not(self):
        url = reverse("contact-networks")
        for name in ["Incident Responder", "Network Admin"]:
            client = self.client_in(name)
            for email in [EMAIL, "nobody@example.com", "soporte"]:
                response = client.get(url, {"email": email})
                self.assertEqual(response.status_code, 403, f"{name} {email}")
                self.assertNotIn("networks", response.data)
