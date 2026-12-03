import shutil
import tempfile
from io import StringIO

from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from ngen.models import (
    Case,
    Contact,
    Evidence,
    Event,
    Feed,
    Network,
    NetworkEntity,
    Priority,
    State,
    Taxonomy,
    Tlp,
    User,
)

# What the "Network Admin" group of the shipped fixture grants: reading what
# belongs to the networks of the user, the dashboard, the catalogs the lists
# need, and marking an event of theirs as solved. Nothing else.
NETWORK_ADMIN_PERMISSIONS = {
    "view_event_network_admin",
    "view_case_network_admin",
    "view_evidence_network_admin",
    "view_network_network_admin",
    "view_networkentity_network_admin",
    "view_contact_network_admin",
    "view_dashboard",
    "can_mark_event_as_solved",
    "view_minified_taxonomy",
    "view_minified_feed",
    "view_minified_tlp",
    "view_minified_priority",
    "view_minified_state",
    "view_minified_tag",
    "view_minified_entity",
}

NETWORK_ADMIN = "/api/networkadmin/"


class NetworkAdminTestCase(APITestCase):
    """
    A network admin is a user who is a contact of some networks: through the
    network admin endpoints they see the events, cases, evidence, networks,
    entities and contacts of those networks, and nothing of anyone else's.

    Not an APITestCaseWithLogin: the client here is the network admin, not
    the administrator of the fixture.
    """

    fixtures = [
        "tests/priority.json",
        "tests/feed.json",
        "tests/tlp.json",
        "tests/user.json",
        "tests/taxonomy.json",
        "tests/state.json",
        "tests/edge.json",
        "tests/network_entity.json",
        "tests/network.json",
        "tests/contact.json",
        "group.json",
    ]

    @classmethod
    def setUpClass(cls):
        media_root = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, media_root, ignore_errors=True)
        cls.enterClassContext(override_settings(MEDIA_ROOT=media_root))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.get(username="ngen")
        cls.group = Group.objects.get(name="Network Admin")
        cls.user = User.objects.create_user(
            username="netadmin", email="netadmin@ngen.test", password="netadmin"
        )
        cls.user.groups.add(cls.group)

        cls.entity = NetworkEntity.objects.create(name="Own entity")
        cls.other_entity = NetworkEntity.objects.create(name="Other entity")
        cls.contact = Contact.objects.create(
            name="Own contact", username="netadmin@ngen.test", type="email"
        )
        cls.contact.users.add(cls.user)
        cls.other_contact = Contact.objects.create(
            name="Other contact", username="other@ngen.test", type="email"
        )
        cls.network = Network.objects.create(
            cidr="10.10.0.0/16", network_entity=cls.entity
        )
        cls.network.contacts.add(cls.contact)
        cls.other_network = Network.objects.create(
            cidr="192.168.0.0/16", network_entity=cls.other_entity
        )
        cls.other_network.contacts.add(cls.other_contact)

        cls.own_events = [cls.create_event(f"10.10.1.{i}") for i in range(1, 4)]
        cls.other_event = cls.create_event("192.168.1.1")
        cls.other_event_2 = cls.create_event("192.168.1.2")
        for event in cls.own_events + [cls.other_event, cls.other_event_2]:
            event.refresh_from_db()

        state = State.objects.get(slug="initial")
        cls.own_case = cls.create_case("own", state, cls.own_events[:2])
        cls.mixed_case = cls.create_case(
            "mixed", state, [cls.own_events[2], cls.other_event]
        )
        cls.other_case = cls.create_case("other", state, [cls.other_event_2])

        cls.own_evidence = cls.create_evidence(cls.own_events[0], "own")
        cls.other_evidence = cls.create_evidence(cls.other_event, "other")

    @classmethod
    def create_event(cls, address=None, domain=None):
        return Event.objects.create(
            cidr=address,
            domain=domain,
            taxonomy=Taxonomy.objects.get(slug="copyright"),
            feed=Feed.objects.get(slug="csirtamericas"),
            tlp=Tlp.objects.get(slug="green"),
            priority=Priority.objects.get(slug="high"),
            reporter=cls.admin,
            date=timezone.now(),
            avoid_auto_merge=True,
        )

    @classmethod
    def create_case(cls, name, state, events):
        case = Case.objects.create(
            name=name,
            state=state,
            priority=Priority.objects.get(slug="high"),
            tlp=Tlp.objects.get(slug="green"),
            date=timezone.now(),
        )
        for event in events:
            event.case = case
            event.save()
        return case

    @classmethod
    def create_evidence(cls, event, name):
        return Evidence.objects.create(
            file=SimpleUploadedFile(f"{name}.txt", f"{name} evidence".encode()),
            content_type=ContentType.objects.get_for_model(Event),
            object_id=event.id,
        )

    def setUp(self):
        self.client = self.client_for("netadmin", "netadmin")

    def client_for(self, username, password):
        client = APIClient()
        response = client.post(
            reverse("token-create"),
            {"username": username, "password": password},
            format="json",
        )
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        return client

    def url(self, path):
        return f"{NETWORK_ADMIN}{path}"

    # The group of the fixture

    def test_group_grants_only_reading_and_marking_solved(self):
        codenames = set(self.group.permissions.values_list("codename", flat=True))
        self.assertEqual(codenames, NETWORK_ADMIN_PERMISSIONS)

    def test_syncgroups_prune_repairs_an_installation_with_the_old_group(self):
        """
        Installations that loaded the previous fixture have a group with the
        permissions of other roles: syncgroups --prune leaves the shipped set
        """
        self.group.permissions.add(
            *Permission.objects.filter(
                codename__in=["delete_event_network_admin", "change_taxonomy"]
            )
        )
        self.group.permissions.remove(
            Permission.objects.get(codename="view_event_network_admin")
        )
        call_command(
            "syncgroups", "--group", "Network Admin", "--prune", stdout=StringIO()
        )
        codenames = set(self.group.permissions.values_list("codename", flat=True))
        self.assertEqual(codenames, NETWORK_ADMIN_PERMISSIONS)

    # Reading what is theirs

    def test_lists_only_what_belongs_to_their_networks(self):
        expected = {
            "event/": {e.uuid for e in self.own_events},
            "case/": {self.own_case.uuid, self.mixed_case.uuid},
            "network/": {self.network.id},
            "networkentity/": {self.entity.id},
            "contact/": {self.contact.id},
            "evidence/": {self.own_evidence.id},
        }
        for path, ids in expected.items():
            with self.subTest(path=path):
                response = self.client.get(self.url(path))
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data["count"], len(ids))
                found = {
                    (
                        str(r["uuid"])
                        if "uuid" in r
                        else r["url"].rstrip("/").split("/")[-1]
                    )
                    for r in response.data["results"]
                }
                self.assertEqual(found, {str(i) for i in ids})

    def test_what_belongs_to_others_is_not_found(self):
        for path in [
            f"event/{self.other_event.id}/",
            f"case/{self.other_case.id}/",
            f"network/{self.other_network.id}/",
            f"networkentity/{self.other_entity.id}/",
            f"contact/{self.other_contact.id}/",
            f"evidence/{self.other_evidence.id}/",
        ]:
            with self.subTest(path=path):
                response = self.client.get(self.url(path))
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_links_point_to_the_network_admin_endpoints(self):
        event = self.client.get(self.url(f"event/{self.own_events[0].id}/")).data
        for field in ["url", "case", "network"]:
            self.assertIn(NETWORK_ADMIN, event[field], field)
        self.assertEqual(len(event["evidence"]), 1)
        self.assertIn(f"{NETWORK_ADMIN}evidence/", event["evidence"][0])

        evidence = self.client.get(self.url(f"evidence/{self.own_evidence.id}/")).data
        self.assertIn(f"{NETWORK_ADMIN}evidence/", evidence["url"])
        self.assertIn(f"{NETWORK_ADMIN}event/", evidence["related"])

        case = self.client.get(self.url(f"case/{self.own_case.id}/")).data
        self.assertIn(f"{NETWORK_ADMIN}case/", case["url"])
        self.assertEqual(len(case["events"]), 2)
        for link in case["events"] + case["evidence_events"]:
            self.assertIn(f"{NETWORK_ADMIN}", link)
        self.assertEqual(len(case["evidence_events"]), 1)

    def test_parent_case_links_to_the_network_admin_endpoint(self):
        # update(): a merge has side effects that are not what is tested here
        Case.objects.filter(pk=self.mixed_case.pk).update(parent=self.own_case)
        response = self.client.get(self.url(f"case/{self.mixed_case.id}/"))
        self.assertEqual(
            response.data["parent"],
            f"http://testserver{NETWORK_ADMIN}case/{self.own_case.id}/",
        )
        response = self.client.get(self.url(f"case/{self.own_case.id}/"))
        self.assertEqual(
            response.data["children"],
            [f"http://testserver{NETWORK_ADMIN}case/{self.mixed_case.id}/"],
        )

    def test_cases_merged_across_networks_are_not_told(self):
        # A merge may cross networks: the parent of a visible case may hold
        # only events of another network, and so may a child
        Case.objects.filter(pk=self.mixed_case.pk).update(parent=self.other_case)
        response = self.client.get(self.url(f"case/{self.mixed_case.id}/"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data["parent"])

        Case.objects.filter(pk=self.mixed_case.pk).update(parent=None)
        Case.objects.filter(pk__in=[self.mixed_case.pk, self.other_case.pk]).update(
            parent=self.own_case
        )
        response = self.client.get(self.url(f"case/{self.own_case.id}/"))
        self.assertEqual(
            response.data["children"],
            [f"http://testserver{NETWORK_ADMIN}case/{self.mixed_case.id}/"],
        )
        self.assertNotIn(f"case/{self.other_case.id}/", str(response.data))

    def test_events_merged_across_networks_are_not_told(self):
        own, own_2, own_3 = self.own_events
        Event.objects.filter(pk=own.pk).update(parent=self.other_event)
        response = self.client.get(self.url(f"event/{own.id}/"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data["parent"])

        Event.objects.filter(pk=own.pk).update(parent=None)
        Event.objects.filter(pk__in=[own_2.pk, self.other_event_2.pk]).update(
            parent=own
        )
        response = self.client.get(self.url(f"event/{own.id}/"))
        self.assertEqual(
            response.data["children"],
            [f"http://testserver{NETWORK_ADMIN}event/{own_2.id}/"],
        )
        self.assertNotIn(f"event/{self.other_event_2.id}/", str(response.data))
        response = self.client.get(self.url(f"event/{own_2.id}/"))
        self.assertEqual(
            response.data["parent"], f"http://testserver{NETWORK_ADMIN}event/{own.id}/"
        )

    def test_search_does_not_match_the_addresses_of_other_networks(self):
        response = self.client.get(self.url("case/"), {"search": "192.168.1.1"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 0)
        response = self.client.get(self.url("case/"), {"search": "mixed"})
        self.assertEqual(response.data["count"], 1)

    def test_the_cidr_filter_does_not_match_the_addresses_of_other_networks(self):
        # The address filters of a case go through its events: a hit on the
        # foreign address of the mixed case would confirm an address they
        # must not see
        response = self.client.get(self.url("case/"), {"event_cidr": "192.168.1.1/32"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 0)
        response = self.client.get(self.url("case/"), {"event_cidr": "10.10.1.0/24"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {c["uuid"] for c in response.data["results"]},
            {str(self.own_case.uuid), str(self.mixed_case.uuid)},
        )

    def test_the_domain_filter_does_not_match_the_domains_of_other_networks(self):
        other_domain_network = Network.objects.create(
            domain="other.test", network_entity=self.other_entity
        )
        other_domain_network.contacts.add(self.other_contact)
        own_domain_network = Network.objects.create(
            domain="own.test", network_entity=self.entity
        )
        own_domain_network.contacts.add(self.contact)
        foreign = self.create_event(domain="www.other.test")
        foreign.refresh_from_db()
        self.assertEqual(foreign.network, other_domain_network)
        theirs = self.create_event(domain="www.own.test")
        theirs.refresh_from_db()
        self.assertEqual(theirs.network, own_domain_network)
        shared = self.create_case(
            "shared domains", self.mixed_case.state, [theirs, foreign]
        )

        response = self.client.get(self.url("case/"), {"event_domain": "other.test"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 0)
        response = self.client.get(self.url("case/"), {"event_domain": "own.test"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [c["uuid"] for c in response.data["results"]], [str(shared.uuid)]
        )

    def test_combined_address_filters_match_the_same_scope(self):
        # Each parameter is its own join on the events; both are scoped to
        # the events of their networks, so a foreign address can be confirmed
        # through neither, alone or combined with a hit on an own address
        other_domain_network = Network.objects.create(
            domain="other.test", network_entity=self.other_entity
        )
        other_domain_network.contacts.add(self.other_contact)
        foreign = self.create_event(domain="www.other.test")
        shared = self.create_case(
            "cidr and domain", self.mixed_case.state, [self.own_events[2], foreign]
        )
        self.assertEqual(self.own_events[2].case_id, shared.id)

        response = self.client.get(
            self.url("case/"),
            {"event_cidr": "10.10.1.0/24", "event_domain": "other.test"},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 0)
        # The administrator does see it with the same two parameters
        response = self.client_for("ngen", "ngen").get(
            reverse("case-list"),
            {"event_cidr": "10.10.1.0/24", "event_domain": "other.test"},
        )
        self.assertEqual(
            [c["uuid"] for c in response.data["results"]], [str(shared.uuid)]
        )

    def test_an_entity_shows_only_their_networks(self):
        # An entity may hold a network of theirs and one of another contact
        foreign_network = Network.objects.create(
            cidr="172.16.0.0/16", network_entity=self.entity
        )
        foreign_network.contacts.add(self.other_contact)

        response = self.client.get(self.url(f"networkentity/{self.entity.id}/"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data["networks"],
            [f"http://testserver{NETWORK_ADMIN}network/{self.network.id}/"],
        )

        # Nor can the filters tie the foreign network to the entity
        for param in ("networks", "network_id"):
            with self.subTest(param=param):
                response = self.client.get(
                    self.url("networkentity/"), {param: foreign_network.id}
                )
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data["count"], 0)
                response = self.client.get(
                    self.url("networkentity/"), {param: self.network.id}
                )
                self.assertEqual(response.data["count"], 1)
        # Nor combined: one parameter with their network and the other with
        # the foreign one is two joins, each scoped to their networks
        response = self.client.get(
            self.url("networkentity/"),
            {"networks": self.network.id, "network_id": foreign_network.id},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 0)
        response = self.client_for("ngen", "ngen").get(
            reverse("networkentity-list"),
            {"networks": self.network.id, "network_id": foreign_network.id},
        )
        self.assertEqual(response.data["count"], 1)

    def test_the_communication_channels_are_not_reachable(self):
        # A channel names the reporter and the internal addresses that the
        # network admin serializers leave out
        for path in [
            f"event/{self.own_events[0].id}/communicationchannels/",
            f"event/{self.own_events[0].id}/communicationchannels/1/",
            f"case/{self.own_case.id}/communicationchannels/",
            f"case/{self.own_case.id}/communicationchannels/1/",
        ]:
            with self.subTest(path=path):
                response = self.client.get(self.url(path))
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
                response = self.client.post(self.url(path), {}, format="json")
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_shared_contact_shows_only_their_networks(self):
        # A contact of one of their networks is also a contact of a network
        # of someone else: the contact is visible, that network is not
        self.network.contacts.add(self.other_contact)

        response = self.client.get(self.url(f"contact/{self.other_contact.id}/"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data["networks"],
            [f"http://testserver{NETWORK_ADMIN}network/{self.network.id}/"],
        )

        # Nor can the filter tie the foreign network to the contact
        response = self.client.get(
            self.url("contact/"), {"network_id": self.other_network.id}
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 0)
        response = self.client.get(
            self.url("contact/"), {"network_id": self.network.id}
        )
        self.assertEqual(response.data["count"], 2)

    def test_a_shared_case_shows_only_their_events(self):
        response = self.client.get(self.url(f"case/{self.mixed_case.id}/"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data["events"],
            [f"http://testserver{NETWORK_ADMIN}event/{self.own_events[2].id}/"],
        )
        self.assertEqual(response.data["evidence_events"], [])

    # Not writing, not reading the rest

    def test_cannot_change_anything_through_the_network_admin_endpoints(self):
        event = self.own_events[0]
        attempts = [
            ("post", "event/", {"address_value": "10.10.9.9"}),
            ("patch", f"event/{event.id}/", {"notes": "x"}),
            ("put", f"event/{event.id}/", {"notes": "x"}),
            ("delete", f"event/{event.id}/", None),
            ("post", "case/", {"name": "x"}),
            ("patch", f"case/{self.own_case.id}/", {"name": "x"}),
            ("delete", f"case/{self.own_case.id}/", None),
            ("patch", f"network/{self.network.id}/", {"cidr": "0.0.0.0/1"}),
            ("delete", f"network/{self.network.id}/", None),
            ("post", "network/", {"cidr": "10.20.0.0/16"}),
            ("patch", f"networkentity/{self.entity.id}/", {"name": "x"}),
            ("patch", f"contact/{self.contact.id}/", {"name": "x"}),
            ("post", "evidence/", {}),
            ("delete", f"evidence/{self.own_evidence.id}/", None),
        ]
        for method, path, data in attempts:
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(
                    self.url(path), data, format="json"
                )
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(Event.objects.filter(pk=event.pk).exists())
        self.network.refresh_from_db()
        self.assertEqual(str(self.network.cidr), "10.10.0.0/16")

    def test_the_rest_of_the_api_is_forbidden(self):
        taxonomy = Taxonomy.objects.get(slug="copyright")
        attempts = [
            ("get", "/api/event/"),
            ("get", f"/api/event/{self.own_events[0].id}/"),
            ("get", "/api/case/"),
            ("get", "/api/network/"),
            ("get", "/api/entity/"),
            ("get", "/api/contact/"),
            ("get", "/api/evidence/"),
            ("get", "/api/user/"),
            ("get", "/api/minified/user/"),
            ("get", "/api/minified/case/"),
            ("get", "/api/emailmessage/"),
            ("get", "/api/taxonomy/"),
            ("get", "/api/groups/"),
            ("get", "/api/permission/"),
            ("get", "/api/edge/"),
            ("patch", f"/api/taxonomy/{taxonomy.id}/"),
            ("delete", f"/api/taxonomy/{taxonomy.id}/"),
            ("post", "/api/edge/"),
            ("patch", f"/api/case/{self.own_case.id}/"),
        ]
        for method, path in attempts:
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(path, {}, format="json")
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    # The one thing they may do

    def test_the_inherited_actions_are_refused(self):
        event = self.own_events[0]
        for path in [
            f"event/{event.id}/retest/",
            f"event/{event.id}/importplaybooktasks/",
            "event/simulate/",
        ]:
            with self.subTest(path=path):
                response = self.client.post(self.url(path), {}, format="json")
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_the_analysts_cannot_be_told_through_filters_or_ordering(self):
        # Their serializers leave the analysts out; a filter or an ordering
        # by them would say who they are, so they are not there to use
        analyst = User.objects.get(username="ngen")
        Case.objects.filter(pk=self.own_case.pk).update(assigned=analyst)
        for path, params in [
            ("case/", {"assigned": analyst.id}),
            ("case/", {"assigned": analyst.id + 1000}),
            ("case/", {"casetemplate_creator": 1}),
            ("event/", {"reporter": analyst.id}),
            ("event/", {"reporter": analyst.id + 1000}),
        ]:
            with self.subTest(path=path, params=params):
                response = self.client.get(self.url(path), params)
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(
                    response.data["count"],
                    self.client.get(self.url(path)).data["count"],
                )
        for path, ordering in [
            ("case/", "assigned"),
            ("case/", "-user_creator"),
            ("case/", "casetemplate_creator"),
            ("event/", "reporter"),
        ]:
            with self.subTest(path=path, ordering=ordering):
                response = self.client.get(self.url(path), {"ordering": ordering})
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                # ignored: the same order as without it
                self.assertEqual(
                    [r["url"] for r in response.data["results"]],
                    [r["url"] for r in self.client.get(self.url(path)).data["results"]],
                )
        case = self.client.get(self.url(f"case/{self.own_case.id}/")).data
        self.assertNotIn("casetemplate_creator", case)

    def test_the_parent_filter_tells_the_merged_apart_but_not_from_whom(self):
        # parent=<id> would confirm the identifier of an event or case of
        # another network one of theirs was merged into; only parent__isnull,
        # which the lists use to leave the merged out, is kept
        Event.objects.filter(pk=self.own_events[1].pk).update(
            parent=self.other_event.pk
        )
        Case.objects.filter(pk=self.mixed_case.pk).update(parent=self.other_case.pk)
        for path, foreign in [
            ("event/", self.other_event.id),
            ("case/", self.other_case.id),
        ]:
            with self.subTest(path=path):
                total = self.client.get(self.url(path)).data["count"]
                by_parent = self.client.get(self.url(path), {"parent": foreign})
                self.assertEqual(by_parent.data["count"], total)
                top_level = self.client.get(self.url(path), {"parent__isnull": "true"})
                self.assertEqual(top_level.data["count"], total - 1)

    def test_networks_of_other_contacts_in_their_tree_are_not_told(self):
        # addresses away from the events, so that no event changes network
        foreign_child = Network.objects.create(
            cidr="10.10.200.0/24", network_entity=self.other_entity
        )
        foreign_child.contacts.add(self.other_contact)
        own_child = Network.objects.create(
            cidr="10.10.100.0/24", network_entity=self.entity
        )
        own_child.contacts.add(self.contact)

        network = self.client.get(self.url(f"network/{self.network.id}/")).data
        self.assertEqual(
            network["children"],
            [f"http://testserver{NETWORK_ADMIN}network/{own_child.id}/"],
        )
        # the parent of their network, if any, is the network of everybody
        self.assertIsNone(network["parent"])
        child = self.client.get(self.url(f"network/{own_child.id}/")).data
        self.assertEqual(
            child["parent"],
            f"http://testserver{NETWORK_ADMIN}network/{self.network.id}/",
        )
        self.assertEqual(
            self.client.get(self.url(f"network/{foreign_child.id}/")).status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_the_evidence_of_a_case_links_to_the_network_admin_endpoints(self):
        evidence = Evidence.objects.create(
            file=SimpleUploadedFile("case.txt", b"case evidence"),
            content_type=ContentType.objects.get_for_model(Case),
            object_id=self.own_case.id,
        )
        case = self.client.get(self.url(f"case/{self.own_case.id}/")).data
        self.assertEqual(
            case["evidence"],
            [f"http://testserver{NETWORK_ADMIN}evidence/{evidence.id}/"],
        )
        detail = self.client.get(self.url(f"evidence/{evidence.id}/")).data
        self.assertEqual(
            detail["related"],
            f"http://testserver{NETWORK_ADMIN}case/{self.own_case.id}/",
        )

    def test_marking_an_event_without_a_network_as_solved_is_refused(self):
        orphan = self.create_event("203.0.113.9")
        # the default network of the fixture takes every address: taken away
        Event.objects.filter(pk=orphan.pk).update(network=None)
        orphan.refresh_from_db()
        self.assertIsNone(orphan.network)
        response = self.client.post(
            self.url(f"event/marksolved/{orphan.uuid}/"), {}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_can_mark_their_own_events_as_solved_only(self):
        own = self.client.post(
            self.url(f"event/marksolved/{self.own_events[0].uuid}/"), {}, format="json"
        )
        self.assertEqual(own.status_code, status.HTTP_200_OK)
        self.assertEqual(self.own_events[0].solved_marks.count(), 1)

        other = self.client.post(
            self.url(f"event/marksolved/{self.other_event.uuid}/"), {}, format="json"
        )
        self.assertEqual(other.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.other_event.solved_marks.count(), 0)

    # Dashboard

    def dashboard(self, client, path):
        return client.get(
            f"/api/dashboard/{path}",
            {"date_from": "2000-01-01T00:00:00Z", "date_to": "2100-01-01T00:00:00Z"},
        )

    def test_dashboard_is_scoped_to_their_networks_without_duplicates(self):
        events = self.dashboard(self.client, "events")
        self.assertEqual(events.status_code, status.HTTP_200_OK)
        self.assertEqual(
            {e["uuid"] for e in events.data["events"]},
            {str(e.uuid) for e in self.own_events},
        )
        self.assertEqual(len(events.data["events"]), len(self.own_events))

        cases = self.dashboard(self.client, "cases")
        self.assertEqual(cases.status_code, status.HTTP_200_OK)
        uuids = [c["uuid"] for c in cases.data["cases"]]
        # a case with two of their events is still one case
        self.assertEqual(
            sorted(uuids), sorted([str(self.own_case.uuid), str(self.mixed_case.uuid)])
        )
        # and the shared case counts their event only
        counts = {c["uuid"]: c["events_count"] for c in cases.data["cases"]}
        self.assertEqual(counts[str(self.mixed_case.uuid)], 1)
        self.assertEqual(counts[str(self.own_case.uuid)], 2)

    def test_dashboard_feeds_and_entities_are_scoped_too(self):
        feeds = self.dashboard(self.client, "feeds")
        self.assertEqual(feeds.status_code, status.HTTP_200_OK)
        self.assertEqual(feeds.data["total_events_count"], len(self.own_events))

        entities = self.dashboard(self.client, "network_entities")
        self.assertEqual(entities.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [e["name"] for e in entities.data["network_entities"]], [self.entity.name]
        )

    def test_dashboard_lists_only_their_networks_of_a_shared_entity(self):
        # An entity may hold a network of theirs and one of another contact:
        # only the former belongs in the response
        foreign_network = Network.objects.create(
            cidr="172.16.0.0/16", network_entity=self.entity
        )
        foreign_network.contacts.add(self.other_contact)
        foreign_event = self.create_event("172.16.1.1")

        entities = self.dashboard(self.client, "network_entities")
        self.assertEqual(entities.status_code, status.HTTP_200_OK)
        self.assertEqual(len(entities.data["network_entities"]), 1)
        entity = entities.data["network_entities"][0]
        self.assertEqual(
            entity["networks"],
            [f"http://testserver{NETWORK_ADMIN}network/{self.network.id}/"],
        )
        self.assertNotIn(str(foreign_event.uuid), {e["uuid"] for e in entity["events"]})

    def test_dashboard_tells_no_analysts_and_links_to_their_endpoints(self):
        Case.objects.filter(pk=self.own_case.pk).update(assigned=self.admin)
        events = self.dashboard(self.client, "events").data["events"]
        self.assertEqual(len(events), len(self.own_events))
        for event in events:
            self.assertNotIn("reporter", event)
            for field in ("url", "case", "network"):
                if event[field]:
                    self.assertIn(NETWORK_ADMIN, event[field], field)
        cases = self.dashboard(self.client, "cases").data["cases"]
        self.assertEqual(len(cases), 2)
        for case in cases:
            self.assertNotIn("assigned", case)
            self.assertIn(f"{NETWORK_ADMIN}case/", case["url"])
        entities = self.dashboard(self.client, "network_entities").data
        entity = entities["network_entities"][0]
        self.assertIn(f"{NETWORK_ADMIN}networkentity/", entity["url"])
        for event in entity["events"]:
            self.assertNotIn("reporter", event)
            self.assertIn(f"{NETWORK_ADMIN}event/", event["url"])

    def test_dashboard_is_not_scoped_for_a_user_who_can_list_every_event(self):
        analyst = User.objects.create_user(
            username="analyst", email="analyst@ngen.test", password="analyst"
        )
        analyst.user_permissions.add(
            *Permission.objects.filter(codename__in=["view_dashboard", "view_event"])
        )
        client = self.client_for("analyst", "analyst")
        events = self.dashboard(client, "events")
        self.assertEqual(events.status_code, status.HTTP_200_OK)
        self.assertEqual(len(events.data["events"]), len(self.own_events) + 2)
        # told as to an analyst: the reporter, links to the analyst endpoints
        self.assertIn("reporter", events.data["events"][0])
        self.assertIn("/api/event/", events.data["events"][0]["url"])
        cases = self.dashboard(client, "cases")
        counts = {c["uuid"]: c["events_count"] for c in cases.data["cases"]}
        # every event of the shared case, counted by the serializer itself
        self.assertEqual(counts[str(self.mixed_case.uuid)], 2)
        self.assertIn("assigned", cases.data["cases"][0])
