"""
What the roles of the fixture reach of the endpoints that started asking for
a permission.
"""

from django.contrib.auth.models import Group
from rest_framework.test import APIClient, APITestCase

from ngen.models import User

FIXTURES = [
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
]


def member_of(group_name, username):
    user = User.objects.create_user(
        username=username, email=f"{username}@ngen.test", password="Secret1!x"
    )
    user.groups.add(Group.objects.get(name=group_name))
    return user


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


class TestTheGroupsOfTheFixture(APITestCase):
    """
    The groups a new installation gets, as ngen/fixtures/group.json has them
    """

    fixtures = FIXTURES + ["group.json"]

    def test_a_network_admin_identifies_the_address_of_a_form(self):
        # The event and network forms identify what is typed in the address
        # field through this endpoint, the network admin ones as well
        user = member_of("Network Admin", "netadmin")
        self.assertTrue(user.has_perm("ngen.use_stringidentifier"))
        response = client_for(user).post(
            "/api/stringidentifier/", {"input_string": "10.1.2.3"}
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["artifact_type"], "IP")

    def test_an_analist_identifies_the_address_of_a_form(self):
        response = client_for(member_of("Analist", "analist")).post(
            "/api/stringidentifier/", {"input_string": "10.1.2.3"}
        )
        self.assertEqual(response.status_code, 201)

    def test_an_analist_sees_the_card_of_the_retests(self):
        # ReadEvent.jsx shows the card to whoever holds both permissions; the
        # card lists the results and the analyzer mappings it offers to run
        user = member_of("Analist", "analist")
        for permission in (
            "ngen.view_eventanalysis",
            "ngen.view_analyzermapping",
            "ngen.can_retest_event",
        ):
            self.assertTrue(user.has_perm(permission), permission)
        client = client_for(user)
        self.assertEqual(client.get("/api/eventanalysis/").status_code, 200)
        self.assertEqual(client.get("/api/analyzermapping/").status_code, 200)

    def test_a_network_admin_does_not_reach_the_retests(self):
        client = client_for(member_of("Network Admin", "netadmin"))
        self.assertEqual(client.get("/api/eventanalysis/").status_code, 403)
        self.assertEqual(client.get("/api/analyzermapping/").status_code, 403)
