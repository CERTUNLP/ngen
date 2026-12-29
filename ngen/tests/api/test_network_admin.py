import shutil
import tempfile
from importlib import import_module
from io import StringIO
from types import SimpleNamespace

from constance.test import override_config
from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from ngen.models import (
    Artifact,
    ArtifactRelation,
    Case,
    CaseTemplate,
    Contact,
    ContactCheck,
    Evidence,
    Event,
    Feed,
    Network,
    NetworkEntity,
    Playbook,
    Priority,
    Report,
    State,
    Taxonomy,
    TaxonomyGroup,
    Tlp,
    User,
)

# What the "Network Admin" group of the shipped fixture grants here: reading
# what belongs to the networks of the user, the dashboard, the catalogs the
# lists need, the taxonomies, and marking an event of theirs as solved. The
# role is not a read only one: it acts on what is theirs, here by marking
# events as solved, and other changes add permissions of their own to the
# group (editing their own profile), so the tests ask for these and not for
# these alone.
NETWORK_ADMIN_PERMISSIONS = {
    "view_event_network_admin",
    "view_case_network_admin",
    "view_evidence_network_admin",
    "view_network_network_admin",
    "view_networkentity_network_admin",
    "view_contact_network_admin",
    "view_dashboard",
    "can_mark_event_as_solved",
    "view_taxonomy",
    "view_minified_taxonomy",
    "view_minified_feed",
    "view_minified_tlp",
    "view_minified_priority",
    "view_minified_state",
    "view_minified_tag",
    "view_minified_entity",
}

# What the group is not shipped with: the scoped permissions to write, which
# an administrator may still grant
NOT_SHIPPED_TO_NETWORK_ADMIN = {
    f"{action}_{model}_network_admin"
    for action in ("add", "change", "delete")
    for model in ("event", "case", "evidence", "network", "networkentity", "contact")
}

NETWORK_ADMIN = "/api/networkadmin/"

# The catalogs keep the link of the analysts, which the group can follow:
# their endpoints take the minified permission, and the taxonomies, which say
# what an event is about, the group may list
CATALOGS = ("feed", "tlp", "priority", "state", "taxonomy")


def api_links(data):
    """
    Every link to the api found in a response, however deep.
    """
    if isinstance(data, dict):
        data = list(data.values())
    if isinstance(data, (list, tuple)):
        return [link for item in data for link in api_links(item)]
    if isinstance(data, str) and "/api/" in data:
        return [data]
    return []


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
    def create_event(cls, address=None, domain=None, avoid_auto_merge=True):
        return Event.objects.create(
            cidr=address,
            domain=domain,
            taxonomy=Taxonomy.objects.get(slug="copyright"),
            feed=Feed.objects.get(slug="csirtamericas"),
            tlp=Tlp.objects.get(slug="green"),
            priority=Priority.objects.get(slug="high"),
            reporter=cls.admin,
            date=timezone.now(),
            avoid_auto_merge=avoid_auto_merge,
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

    def test_group_grants_what_is_theirs_and_nothing_of_the_other_roles(self):
        codenames = set(self.group.permissions.values_list("codename", flat=True))
        self.assertLessEqual(NETWORK_ADMIN_PERMISSIONS, codenames)
        # neither what it was shipped with by mistake, nor writing on the
        # events, cases, evidence, networks, entities and contacts
        migration = import_module(
            "ngen.migrations.0040_network_admin_group_permissions"
        )
        mistaken = {codename for codename, _, _ in migration.SHIPPED_BY_MISTAKE}
        self.assertEqual(codenames & mistaken, set())
        self.assertEqual(codenames & NOT_SHIPPED_TO_NETWORK_ADMIN, set())
        # nor the permissions of the analysts over the same models
        for model in (
            "event",
            "case",
            "evidence",
            "network",
            "networkentity",
            "contact",
            "user",
        ):
            for action in ("view", "add", "change", "delete"):
                self.assertNotIn(f"{action}_{model}", codenames)
        # the taxonomies are theirs to list, not to write
        for action in ("add", "change", "delete"):
            self.assertNotIn(f"{action}_taxonomy", codenames)

    def test_syncgroups_prune_repairs_an_installation_with_the_old_group(self):
        """
        Installations that loaded the previous fixture have a group with the
        permissions of other roles: syncgroups --prune leaves the shipped set
        """
        shipped = set(self.group.permissions.values_list("codename", flat=True))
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
        self.assertEqual(codenames, shipped)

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

    def test_merged_cases_are_told_downwards_and_not_upwards(self):
        # Seeing a child does not give the parent: a case of theirs merged
        # into one that holds only events of another network
        Case.objects.filter(pk=self.mixed_case.pk).update(parent=self.other_case)
        response = self.client.get(self.url(f"case/{self.mixed_case.id}/"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data["parent"])
        self.assertEqual(
            self.client.get(self.url(f"case/{self.other_case.id}/")).status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # The cases merged into one of theirs are theirs to read, whatever
        # they hold: of the events of other networks nothing is told. Set
        # with update(), so the children keep events a merge would have moved
        Case.objects.filter(pk=self.mixed_case.pk).update(parent=None)
        Case.objects.filter(pk__in=[self.mixed_case.pk, self.other_case.pk]).update(
            parent=self.own_case
        )
        response = self.client.get(self.url(f"case/{self.own_case.id}/"))
        self.assertEqual(
            response.data["children"],
            [
                f"http://testserver{NETWORK_ADMIN}case/{self.mixed_case.id}/",
                f"http://testserver{NETWORK_ADMIN}case/{self.other_case.id}/",
            ],
        )
        child = self.client.get(self.url(f"case/{self.other_case.id}/"))
        self.assertEqual(child.status_code, status.HTTP_200_OK)
        self.assertEqual(child.data["events"], [])
        self.assertEqual(child.data["evidence_events"], [])
        self.assertEqual(
            child.data["parent"],
            f"http://testserver{NETWORK_ADMIN}case/{self.own_case.id}/",
        )
        self.assertEqual(
            self.client.get(self.url(f"event/{self.other_event_2.id}/")).status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_the_cases_merged_into_their_case_are_theirs(self):
        # A merge as the model does it: the events of the child move to the
        # parent, and the child is left with none
        self.other_case.parent = self.own_case
        self.other_case.save()
        self.assertEqual(self.other_case.events.count(), 0)
        self.assertEqual(self.own_case.events.count(), 3)

        parent = self.client.get(self.url(f"case/{self.own_case.id}/")).data
        self.assertEqual(
            parent["children"],
            [f"http://testserver{NETWORK_ADMIN}case/{self.other_case.id}/"],
        )
        # the event that came with the merged case is of another network
        self.assertEqual(
            sorted(parent["events"]),
            sorted(
                f"http://testserver{NETWORK_ADMIN}event/{e.id}/"
                for e in self.own_events[:2]
            ),
        )
        child = self.client.get(self.url(f"case/{self.other_case.id}/"))
        self.assertEqual(child.status_code, status.HTTP_200_OK)
        self.assertEqual(child.data["events"], [])
        self.assertEqual(
            child.data["parent"],
            f"http://testserver{NETWORK_ADMIN}case/{self.own_case.id}/",
        )
        listed = self.client.get(self.url("case/")).data
        self.assertEqual(listed["count"], 3)
        # and so is the evidence added to the merged case afterwards
        evidence = Evidence.objects.create(
            file=SimpleUploadedFile("merged.txt", b"merged case evidence"),
            content_type=ContentType.objects.get_for_model(Case),
            object_id=self.other_case.id,
        )
        link = f"http://testserver{NETWORK_ADMIN}evidence/{evidence.id}/"
        child = self.client.get(self.url(f"case/{self.other_case.id}/")).data
        self.assertEqual(child["evidence"], [link])
        detail = self.client.get(self.url(f"evidence/{evidence.id}/"))
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(
            detail.data["related"],
            f"http://testserver{NETWORK_ADMIN}case/{self.other_case.id}/",
        )
        self.assertIn(
            link,
            [e["url"] for e in self.client.get(self.url("evidence/")).data["results"]],
        )
        merged_out = self.client.get(self.url("case/"), {"parent__isnull": "true"})
        self.assertEqual(merged_out.data["count"], 2)
        self.assertEqual(
            self.client.get(self.url(f"event/{self.other_event_2.id}/")).status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_their_case_merged_into_the_case_of_others_makes_it_shared(self):
        # The other way round: their event moves to the case of another
        # network, which they now see as any shared case, with their event only
        own_event = self.create_event("10.10.1.9")
        own_event.refresh_from_db()
        state = State.objects.get(slug="initial")
        single = self.create_case("single", state, [own_event])
        single.parent = self.other_case
        single.save()

        shared = self.client.get(self.url(f"case/{self.other_case.id}/"))
        self.assertEqual(shared.status_code, status.HTTP_200_OK)
        self.assertEqual(
            shared.data["events"],
            [f"http://testserver{NETWORK_ADMIN}event/{own_event.id}/"],
        )
        self.assertEqual(
            shared.data["children"],
            [f"http://testserver{NETWORK_ADMIN}case/{single.id}/"],
        )
        self.assertNotIn(f"event/{self.other_event_2.id}/", str(shared.data))

    @override_config(
        AUTO_MERGE_EVENTS=True,
        AUTO_MERGE_BY_FEED=False,
        AUTO_MERGE_TIME_WINDOW_MINUTES=0,
    )
    def test_the_occurrences_merged_into_their_event_are_theirs(self):
        # The merge of events groups occurrences: the oldest is the parent of
        # the similar ones that follow, one level deep
        first = self.create_event("10.10.7.7", avoid_auto_merge=False)
        occurrences = [
            self.create_event("10.10.7.7", avoid_auto_merge=False) for _ in range(2)
        ]
        for occurrence in occurrences:
            occurrence.refresh_from_db()
            self.assertEqual(occurrence.parent_id, first.id)

        parent = self.client.get(self.url(f"event/{first.id}/"))
        self.assertEqual(parent.status_code, status.HTTP_200_OK)
        self.assertEqual(
            sorted(parent.data["children"]),
            sorted(
                f"http://testserver{NETWORK_ADMIN}event/{o.id}/" for o in occurrences
            ),
        )
        for occurrence in occurrences:
            child = self.client.get(self.url(f"event/{occurrence.id}/"))
            self.assertEqual(child.status_code, status.HTTP_200_OK)
            self.assertEqual(
                child.data["parent"],
                f"http://testserver{NETWORK_ADMIN}event/{first.id}/",
            )
            self.assertEqual(child.data["children"], [])

    def test_a_shared_case_tells_that_there_are_other_events_and_nothing_of_them(
        self,
    ):
        # That the case holds events of others is no secret; what they are is
        other = self.other_event
        case = self.client.get(self.url(f"case/{self.mixed_case.id}/"))
        self.assertEqual(case.status_code, status.HTTP_200_OK)
        told = str(case.data)
        for secret in ("192.168.1.1", str(other.uuid), f"event/{other.id}/"):
            self.assertNotIn(secret, told)
        self.assertNotIn(f"evidence/{self.other_evidence.id}/", told)
        for path in [f"event/{other.id}/", f"evidence/{self.other_evidence.id}/"]:
            self.assertEqual(
                self.client.get(self.url(path)).status_code,
                status.HTTP_404_NOT_FOUND,
            )
        of_the_case = self.client.get(self.url("event/"), {"case": self.mixed_case.id})
        self.assertEqual(
            [e["uuid"] for e in of_the_case.data["results"]],
            [str(self.own_events[2].uuid)],
        )
        for params in ({"search": "192.168.1.1"}, {"cidr": "192.168.1.1/32"}):
            self.assertEqual(
                self.client.get(self.url("event/"), params).data["count"], 0
            )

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

    def test_the_answer_to_an_update_shows_only_their_networks(self):
        # Should someone be granted the permission to change: the answer is
        # serialized without what the view prefetched for the reading
        self.user.user_permissions.add(
            *Permission.objects.filter(
                codename__in=[
                    "change_contact_network_admin",
                    "change_networkentity_network_admin",
                ]
            )
        )
        foreign_network = Network.objects.create(
            cidr="172.16.0.0/16", network_entity=self.entity
        )
        foreign_network.contacts.add(self.other_contact)
        # the other contact is shared: on a network of theirs as well
        self.network.contacts.add(self.other_contact)
        own = [f"http://testserver{NETWORK_ADMIN}network/{self.network.id}/"]
        for path in [
            f"contact/{self.other_contact.id}/",
            f"networkentity/{self.entity.id}/",
        ]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(self.url(path)).data["networks"], own)
                response = self.client.patch(
                    self.url(path), {"name": "renamed"}, format="json"
                )
                self.assertEqual(
                    response.status_code, status.HTTP_200_OK, response.data
                )
                self.assertEqual(response.data["networks"], own)

    def test_a_shared_case_shows_only_their_events(self):
        response = self.client.get(self.url(f"case/{self.mixed_case.id}/"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data["events"],
            [f"http://testserver{NETWORK_ADMIN}event/{self.own_events[2].id}/"],
        )
        self.assertEqual(response.data["evidence_events"], [])

    def test_the_case_level_evidence_of_a_shared_case_is_theirs_to_read(self):
        # The evidence of a case belongs to the case, not to a network: who
        # sees the case through an event of theirs sees it, even though the
        # case also holds events of other networks
        evidence = Evidence.objects.create(
            file=SimpleUploadedFile("shared.txt", b"shared case evidence"),
            content_type=ContentType.objects.get_for_model(Case),
            object_id=self.mixed_case.id,
        )
        link = f"http://testserver{NETWORK_ADMIN}evidence/{evidence.id}/"
        case = self.client.get(self.url(f"case/{self.mixed_case.id}/")).data
        self.assertEqual(case["evidence"], [link])
        detail = self.client.get(self.url(f"evidence/{evidence.id}/"))
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(
            detail.data["related"],
            f"http://testserver{NETWORK_ADMIN}case/{self.mixed_case.id}/",
        )
        listed = self.client.get(self.url("evidence/")).data["results"]
        self.assertIn(link, [e["url"] for e in listed])
        # the evidence of a case with no event of theirs stays out of reach
        foreign = Evidence.objects.create(
            file=SimpleUploadedFile("foreign.txt", b"foreign case evidence"),
            content_type=ContentType.objects.get_for_model(Case),
            object_id=self.other_case.id,
        )
        self.assertEqual(
            self.client.get(self.url(f"evidence/{foreign.id}/")).status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_no_link_leads_to_an_endpoint_of_the_analysts(self):
        Evidence.objects.create(
            file=SimpleUploadedFile("case.txt", b"case evidence"),
            content_type=ContentType.objects.get_for_model(Case),
            object_id=self.mixed_case.id,
        )
        self.client.post(
            self.url(f"event/marksolved/{self.own_events[0].uuid}/"), {}, format="json"
        )
        artifact = Artifact.objects.create(type="ip", value="10.10.1.1")
        for related in (self.own_events[0], self.mixed_case):
            ArtifactRelation.objects.create(artifact=artifact, related=related)
        left_out = {
            f"event/{self.own_events[0].id}/": ["history", "artifacts", "solved_marks"],
            f"case/{self.mixed_case.id}/": ["history", "artifacts"],
            f"network/{self.network.id}/": ["history"],
            f"networkentity/{self.entity.id}/": ["history"],
            f"contact/{self.contact.id}/": ["history", "last_check"],
            f"evidence/{self.own_evidence.id}/": ["history"],
        }
        # besides theirs and the catalogs, the file of an evidence
        allowed = tuple(
            f"http://testserver{prefix}"
            for prefix in [NETWORK_ADMIN, settings.MEDIA_URL]
            + [reverse(f"{c}-list") for c in CATALOGS]
        )
        for path, fields in left_out.items():
            with self.subTest(path=path):
                response = self.client.get(self.url(path))
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                for field in fields:
                    self.assertNotIn(field, response.data)
                for link in api_links(response.data):
                    self.assertTrue(link.startswith(allowed), link)
                    # and every one of them can be followed
                    if not link.startswith(f"http://testserver{settings.MEDIA_URL}"):
                        self.assertEqual(
                            self.client.get(link).status_code,
                            status.HTTP_200_OK,
                            link,
                        )
        for path in ["event/", "case/", "network/", "networkentity/", "contact/"]:
            with self.subTest(path=path):
                response = self.client.get(self.url(path))
                self.assertGreater(response.data["count"], 0)
                for link in api_links(response.data["results"]):
                    self.assertTrue(link.startswith(allowed), link)

    def test_network_filters_do_not_confirm_the_networks_of_others(self):
        # The tree is shared: a network of theirs under the network of
        # another contact, with a child of their own and one of another
        Network.objects.filter(pk=self.network.pk).update(parent=self.other_network)
        own_child = Network.objects.create(
            cidr="10.10.100.0/24", network_entity=self.entity
        )
        own_child.contacts.add(self.contact)
        foreign_child = Network.objects.create(
            cidr="10.10.200.0/24", network_entity=self.other_entity
        )
        foreign_child.contacts.add(self.other_contact)
        Network.objects.filter(pk__in=[own_child.pk, foreign_child.pk]).update(
            parent=self.network
        )
        # two more of another contact, and a second contact on their child
        for cidr in ("10.10.201.0/24", "10.10.202.0/24"):
            more = Network.objects.create(cidr=cidr, network_entity=self.other_entity)
            more.contacts.add(self.other_contact)
            Network.objects.filter(pk=more.pk).update(parent=self.network)
        own_child.contacts.add(self.other_contact)
        admin = self.client_for("ngen", "ngen")

        def ordered(ordering):
            response = self.client.get(self.url("network/"), {"ordering": ordering})
            return [
                int(r["url"].rstrip("/").split("/")[-1])
                for r in response.data["results"]
            ]

        # the count of contacts is the count of contacts: one against two,
        # however many children of others hang from the first
        self.assertEqual(ordered("-contact_count"), [own_child.id, self.network.id])
        self.assertEqual(ordered("contact_count"), [self.network.id, own_child.id])

        def found(client, base, **params):
            response = client.get(base, params)
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            return {
                int(r["url"].rstrip("/").split("/")[-1])
                for r in response.data["results"]
            }

        def own(**params):
            return found(self.client, self.url("network/"), **params)

        self.assertEqual(own(), {self.network.id, own_child.id})
        # listed in a stable order
        self.assertEqual(ordered(""), sorted([self.network.id, own_child.id]))
        # their own tree can be walked
        self.assertEqual(own(parent=self.network.id), {own_child.id})
        self.assertEqual(own(children=own_child.id), {self.network.id})
        # a network of another contact answers as one that does not exist,
        # whether it is the parent or a child of one of theirs
        self.assertEqual(own(parent=self.other_network.id), set())
        self.assertEqual(own(parent=987654), set())
        self.assertEqual(own(children=foreign_child.id), set())
        self.assertEqual(own(children=987654), set())
        # which the analyst filter does tell
        self.assertIn(
            self.network.id,
            found(admin, "/api/network/", parent=self.other_network.id),
        )
        self.assertEqual(
            found(admin, "/api/network/", children=foreign_child.id),
            {self.network.id},
        )
        # a network under the network of another contact is a top-level one
        # to them, as its detail tells it
        self.assertEqual(own(parent__isnull="true"), {self.network.id})
        self.assertEqual(own(parent__isnull="false"), {own_child.id})
        self.assertNotIn(
            self.network.id, found(admin, "/api/network/", parent__isnull="true")
        )
        # having children means having children of their own
        self.assertEqual(own(children__isnull="false"), {self.network.id})
        self.assertEqual(own(children__isnull="true"), {own_child.id})
        Network.objects.filter(pk=own_child.pk).update(parent=None)
        self.assertEqual(own(children__isnull="false"), set())
        self.assertEqual(own(children__isnull="true"), {self.network.id, own_child.id})
        self.assertEqual(own(parent__isnull="true"), {self.network.id, own_child.id})
        # nor are they ordered by a count that includes the children of others
        self.assertEqual(
            [
                r["url"]
                for r in self.client.get(
                    self.url("network/"), {"ordering": "-children_count"}
                ).data["results"]
            ],
            [r["url"] for r in self.client.get(self.url("network/")).data["results"]],
        )

    def test_the_taxonomies_can_be_listed_and_not_changed(self):
        # They say what an event is about
        taxonomy = Taxonomy.objects.get(slug="copyright")
        listed = self.client.get("/api/taxonomy/")
        self.assertEqual(listed.status_code, status.HTTP_200_OK)
        self.assertEqual(listed.data["count"], Taxonomy.objects.count())
        event = self.client.get(self.url(f"event/{self.own_events[0].id}/")).data
        detail = self.client.get(event["taxonomy"])
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data["slug"], taxonomy.slug)
        for method, path, data in [
            ("post", "/api/taxonomy/", {"name": "x", "type": "incident"}),
            ("patch", f"/api/taxonomy/{taxonomy.id}/", {"name": "x"}),
            ("put", f"/api/taxonomy/{taxonomy.id}/", {"name": "x"}),
            ("delete", f"/api/taxonomy/{taxonomy.id}/", None),
        ]:
            with self.subTest(method=method):
                response = getattr(self.client, method)(path, data, format="json")
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        taxonomy.refresh_from_db()
        self.assertEqual(taxonomy.slug, "copyright")

    # What is not theirs to do, and the rest of the api

    def test_cannot_unlink_an_event_from_a_case(self):
        event = self.own_events[2]
        linked = {event.id, self.other_event.id}

        def events_of_the_case():
            return set(self.mixed_case.events.values_list("id", flat=True))

        def attempts():
            # by emptying the case, by sending it without the event, and from
            # the event itself; through their endpoints and the analysts' ones
            for base in (NETWORK_ADMIN, "/api/"):
                case = f"{base}case/{self.mixed_case.id}/"
                yield "patch", case, {"events": []}
                yield "put", case, {"name": "mixed", "events": []}
                yield "patch", f"{base}event/{event.id}/", {"case": None}

        for method, path, data in attempts():
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(path, data, format="json")
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(events_of_the_case(), linked)

        # Nor with the permissions to change a case and an event of theirs,
        # should an administrator grant them: the events of a case and the
        # case of an event are not theirs to set
        self.user.user_permissions.add(
            *Permission.objects.filter(
                codename__in=["change_case_network_admin", "change_event_network_admin"]
            )
        )
        for method, path, data in attempts():
            if not path.startswith(NETWORK_ADMIN):
                continue
            with self.subTest(method=method, path=path, granted=True):
                if method == "put":
                    read = self.client.get(path).data
                    data = {k: v for k, v in read.items() if v is not None}
                    data["events"] = []
                response = getattr(self.client, method)(path, data, format="json")
                # accepted, and the event stays where it was
                self.assertEqual(
                    response.status_code, status.HTTP_200_OK, response.data
                )
                self.assertEqual(events_of_the_case(), linked)
        event.refresh_from_db()
        self.assertEqual(event.case_id, self.mixed_case.id)

    def test_cannot_delete_or_create_events_nor_delete_evidence(self):
        events = Event.objects.count()
        evidence = Evidence.objects.count()
        refused = (status.HTTP_403_FORBIDDEN, status.HTTP_405_METHOD_NOT_ALLOWED)
        # one by one, which is how the interface deletes many at once
        for event in self.own_events:
            for base in (NETWORK_ADMIN, "/api/"):
                with self.subTest(event=event.id, base=base):
                    response = self.client.delete(f"{base}event/{event.id}/")
                    self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        # nor the list as a whole, with or without a selection
        for base in (NETWORK_ADMIN, "/api/"):
            for query in ("", f"?id={self.own_events[0].id}"):
                with self.subTest(base=base, query=query):
                    response = self.client.delete(f"{base}event/{query}")
                    self.assertIn(response.status_code, refused)
        for base in (NETWORK_ADMIN, "/api/"):
            with self.subTest(base=base):
                response = self.client.delete(f"{base}evidence/{self.own_evidence.id}/")
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                response = self.client.post(
                    f"{base}event/",
                    {
                        "address_value": "10.10.9.9",
                        "taxonomy": "copyright",
                        "feed": "csirtamericas",
                        "tlp": "green",
                        "priority": "high",
                    },
                    format="json",
                )
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Event.objects.count(), events)
        self.assertEqual(Evidence.objects.count(), evidence)

    def test_cannot_add_or_edit_evidence(self):
        # Neither through the evidence endpoint nor with the files of an
        # event or a case. Edited (PUT, PATCH) evidence is by nobody
        def upload(name):
            return SimpleUploadedFile(name, b"not theirs to add")

        before = Evidence.objects.count()
        event = self.own_events[0]
        response = self.client.post(
            self.url("evidence/"), {"file": upload("post.txt")}, format="multipart"
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        refused = (status.HTTP_403_FORBIDDEN, status.HTTP_405_METHOD_NOT_ALLOWED)
        for method in ("put", "patch"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    self.url(f"evidence/{self.own_evidence.id}/"),
                    {"file": upload(f"{method}.txt")},
                    format="multipart",
                )
                self.assertIn(response.status_code, refused)
        for method, path in [
            ("patch", f"event/{event.id}/"),
            ("put", f"event/{event.id}/"),
            ("post", "event/"),
            ("patch", f"case/{self.own_case.id}/"),
            ("put", f"case/{self.own_case.id}/"),
            ("post", "case/"),
        ]:
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(
                    self.url(path),
                    {"evidence": upload("with-the-object.txt")},
                    format="multipart",
                )
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Evidence.objects.count(), before)
        stored = self.own_evidence.file.name
        self.own_evidence.refresh_from_db()
        self.assertEqual(self.own_evidence.file.name, stored)

    def test_an_update_keeps_the_events_and_artifacts_they_do_not_see(self):
        # The group is not shipped with the permission to change them. Should
        # an administrator grant it, a case or an event sent back as it was read (without the
        # events of other networks, without the artifacts) must not lose them
        self.user.user_permissions.add(
            *Permission.objects.filter(
                codename__in=["change_case_network_admin", "change_event_network_admin"]
            )
        )
        artifact = Artifact.objects.create(type="domain", value="manual.example.com")
        event = self.own_events[2]
        for related in (self.mixed_case, event):
            ArtifactRelation.objects.create(
                artifact=artifact, related=related, auto_created=False
            )

        def manual_relations(related):
            return ArtifactRelation.objects.filter(
                artifact=artifact,
                object_id=related.id,
                content_type=ContentType.objects.get_for_model(related),
                auto_created=False,
            ).count()

        case_url = self.url(f"case/{self.mixed_case.id}/")
        event_url = self.url(f"event/{event.id}/")
        for url, related in [(case_url, self.mixed_case), (event_url, event)]:
            for method in ("put", "patch"):
                with self.subTest(url=url, method=method):
                    read = self.client.get(url).data
                    data = {k: v for k, v in read.items() if v is not None}
                    response = getattr(self.client, method)(url, data, format="json")
                    self.assertEqual(
                        response.status_code, status.HTTP_200_OK, response.data
                    )
                    self.assertEqual(manual_relations(related), 1)
                    self.assertEqual(
                        set(self.mixed_case.events.values_list("id", flat=True)),
                        {event.id, self.other_event.id},
                    )
        # and the events cannot be chosen: the list sent is not read
        response = self.client.patch(case_url, {"events": []}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.mixed_case.events.count(), 2)

    def test_the_group_is_not_shipped_with_writing_on_what_they_read(self):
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
            ("get", "/api/groups/"),
            ("get", "/api/permission/"),
            ("get", "/api/edge/"),
            # what a taxonomy links to: its audit log, reports, playbooks, group
            ("get", "/api/audit/"),
            ("get", "/api/report/"),
            ("get", "/api/playbook/"),
            ("get", "/api/taxonomygroup/"),
            ("patch", f"/api/taxonomy/{taxonomy.id}/"),
            ("delete", f"/api/taxonomy/{taxonomy.id}/"),
            ("post", "/api/edge/"),
            ("patch", f"/api/case/{self.own_case.id}/"),
        ]
        for method, path in attempts:
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(path, {}, format="json")
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    # What they may do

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

    def user_with(self, username, *codenames, group=None):
        user = User.objects.create_user(
            username=username, email=f"{username}@ngen.test", password=username
        )
        permissions = Permission.objects.filter(
            codename__in=codenames, content_type__app_label="ngen"
        )
        self.assertEqual(permissions.count(), len(codenames))
        user.user_permissions.add(*permissions)
        if group:
            user.groups.add(Group.objects.get(name=group))
        return self.client_for(username, username)

    def assert_dashboard(self, client, events=None, cases=None, entities=None):
        """
        What each section of the dashboard tells: everything there is (True)
        or the share of the user, which for someone who is a contact of no
        network is nothing (False).
        """
        if events is not None:
            data = self.dashboard(client, "events").data["events"]
            self.assertEqual(len(data), len(self.own_events) + 2 if events else 0)
            feeds = self.dashboard(client, "feeds").data
            self.assertEqual(
                feeds["total_events_count"], len(self.own_events) + 2 if events else 0
            )
            if events:
                # told as to an analyst: the reporter, their endpoints
                self.assertIn("reporter", data[0])
                self.assertIn("/api/event/", data[0]["url"])
        if cases is not None:
            data = self.dashboard(client, "cases").data["cases"]
            self.assertEqual(len(data), 3 if cases else 0)
            if cases:
                counts = {c["uuid"]: c["events_count"] for c in data}
                # every event of the shared case, counted by the serializer
                self.assertEqual(counts[str(self.mixed_case.uuid)], 2)
                self.assertIn("assigned", data[0])
                self.assertIn("/api/case/", data[0]["url"])
        if entities is not None:
            response = self.dashboard(client, "network_entities")
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            names = {e["name"] for e in response.data["network_entities"]}
            if entities:
                self.assertLessEqual({self.entity.name, self.other_entity.name}, names)
            else:
                self.assertEqual(names, set())

    def test_each_section_of_the_dashboard_is_unscoped_by_its_own_permission(self):
        # Listing every event does not give every case, nor every entity
        # with the links to its networks
        client = self.user_with("events", "view_dashboard", "view_event")
        self.assert_dashboard(client, events=True, cases=False, entities=False)
        client = self.user_with("cases", "view_dashboard", "view_case")
        self.assert_dashboard(client, events=False, cases=True, entities=False)
        # the entities come with their networks and the events of those
        client = self.user_with(
            "entities", "view_dashboard", "view_networkentity", "view_network"
        )
        self.assert_dashboard(client, events=False, cases=False, entities=False)
        client = self.user_with(
            "analyst",
            "view_dashboard",
            "view_event",
            "view_case",
            "view_networkentity",
            "view_network",
        )
        self.assert_dashboard(client, events=True, cases=True, entities=True)

    def test_dashboard_of_an_incident_responder(self):
        # The shipped role lists events and cases, not entities nor networks:
        # their dashboard tells no more than their endpoints do
        client = self.user_with("responder", group="Incident Responder")
        for path, expected in [
            ("/api/event/", status.HTTP_200_OK),
            ("/api/case/", status.HTTP_200_OK),
            ("/api/entity/", status.HTTP_403_FORBIDDEN),
            ("/api/network/", status.HTTP_403_FORBIDDEN),
        ]:
            self.assertEqual(client.get(path).status_code, expected, path)
        self.assert_dashboard(client, events=True, cases=True, entities=False)
        told = str(self.dashboard(client, "network_entities").data)
        for secret in (self.entity.name, self.other_entity.name, "/network/"):
            self.assertNotIn(secret, told)

    def test_dashboard_of_a_network_admin_granted_every_event(self):
        # Their share of each section, and when an administrator lets one
        # list every event, only the events stop being their share
        events = self.dashboard(self.client, "events").data["events"]
        self.assertEqual(len(events), len(self.own_events))
        self.assertIn(f"{NETWORK_ADMIN}event/", events[0]["url"])

        self.user.user_permissions.add(Permission.objects.get(codename="view_event"))
        events = self.dashboard(self.client, "events").data["events"]
        self.assertEqual(len(events), len(self.own_events) + 2)
        cases = self.dashboard(self.client, "cases").data["cases"]
        self.assertEqual(
            sorted(c["uuid"] for c in cases),
            sorted([str(self.own_case.uuid), str(self.mixed_case.uuid)]),
        )
        for case in cases:
            self.assertIn(f"{NETWORK_ADMIN}case/", case["url"])
            self.assertNotIn("assigned", case)
        entities = self.dashboard(self.client, "network_entities").data
        self.assertEqual(
            [e["name"] for e in entities["network_entities"]], [self.entity.name]
        )
        self.assertIn(
            f"{NETWORK_ADMIN}networkentity/", entities["network_entities"][0]["url"]
        )

    # The browsable api

    def html(self, path):
        response = self.client.get(path, HTTP_ACCEPT="text/html")
        self.assertEqual(response.status_code, status.HTTP_200_OK, path)
        self.assertIn("text/html", response["Content-Type"])
        return response.content.decode()

    def test_the_filter_forms_of_the_browsable_api_list_only_what_is_theirs(self):
        # The page of a list comes with the form of its filters, and a
        # filter by a related object lists the objects to choose from
        playbook = Playbook.objects.create(name="Playbook of the analysts")
        playbook.taxonomy.add(Taxonomy.objects.get(slug="copyright"))
        group = TaxonomyGroup.objects.create(name="Group of the analysts")
        foreign = [
            self.other_contact.username,
            self.other_contact.name,
            self.other_entity.name,
            playbook.name,
            group.name,
        ]
        # of the fixtures, none of them theirs
        foreign += list(
            Contact.objects.exclude(pk=self.contact.pk).values_list(
                "username", flat=True
            )
        )
        foreign += list(
            NetworkEntity.objects.exclude(pk=self.entity.pk).values_list(
                "name", flat=True
            )
        )
        foreign = [secret for secret in foreign if secret]
        pages = {
            path: self.html(path)
            for path in [
                self.url("network/"),
                self.url("networkentity/"),
                self.url("contact/"),
                self.url("event/"),
                self.url("case/"),
                self.url("evidence/"),
                "/api/taxonomy/",
            ]
        }
        for path, page in pages.items():
            for secret in foreign:
                with self.subTest(path=path, secret=secret):
                    self.assertNotIn(secret, page)
        # the form is there, and its filters by a related object take an id
        # instead of listing what there is to choose from
        networks = pages[self.url("network/")]
        for name in ("contacts", "network_entity"):
            self.assertRegex(networks, rf'<input[^>]*name="{name}"')
            self.assertNotRegex(networks, rf'<select[^>]*name="{name}"')
        self.assertRegex(pages[self.url("event/")], r'<input[^>]*name="case"')
        # nor does the page of an action they may take come with more
        response = self.client.get(
            self.url(f"event/marksolved/{self.own_events[0].uuid}/"),
            HTTP_ACCEPT="text/html",
        )
        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        for secret in foreign:
            self.assertNotIn(secret, response.content.decode())
        # and for whoever may list them, the choices are all there
        admin = self.client_for("ngen", "ngen")
        page = admin.get("/api/taxonomy/", HTTP_ACCEPT="text/html").content.decode()
        self.assertIn(playbook.name, page)
        self.assertIn(group.name, page)
        page = admin.get("/api/network/", HTTP_ACCEPT="text/html").content.decode()
        self.assertIn(self.other_contact.username, page)
        self.assertIn(self.other_entity.name, page)

    def test_filters_by_a_related_object_match_only_what_is_theirs(self):
        # The id of what belongs to others matches nothing, as one that does
        # not exist
        accepted = [
            ("network/", {"contacts": self.other_contact.id}, 0),
            ("network/", {"contacts": 987654}, 0),
            ("network/", {"network_entity": self.other_entity.id}, 0),
            ("network/", {"network_entity": 987654}, 0),
            ("event/", {"case": self.other_case.id}, 0),
            ("event/", {"case": 987654}, 0),
            ("network/", {"contacts": self.contact.id}, 1),
            ("network/", {"network_entity": self.entity.id}, 1),
            ("event/", {"case": self.mixed_case.id}, 1),
            ("event/", {"case": self.own_case.id}, 2),
            ("event/", {"case__isnull": "true"}, 0),
        ]
        for path, params, count in accepted:
            with self.subTest(path=path, params=params):
                response = self.client.get(self.url(path), params)
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data["count"], count)
        playbook = Playbook.objects.create(name="Playbook of the analysts")
        response = self.client.get("/api/taxonomy/", {"playbooks": playbook.id})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_no_filter_by_template_nor_ordering_by_the_checks_of_a_contact(self):
        # Which case templates apply to their events, and whether a contact
        # was checked, are not theirs to know: neither is there to use
        template = CaseTemplate.objects.create(
            cidr="10.10.0.0/16",
            event_taxonomy=Taxonomy.objects.get(slug="copyright"),
            event_feed=Feed.objects.get(slug="csirtamericas"),
            case_tlp=Tlp.objects.get(slug="green"),
            case_state=State.objects.get(slug="initial"),
            case_priority=Priority.objects.get(slug="high"),
        )
        total = self.client.get(self.url("event/")).data["count"]
        for template_id in (template.id, 987654):
            response = self.client.get(self.url("event/"), {"template_id": template_id})
            self.assertEqual(response.data["count"], total)
        admin = self.client_for("ngen", "ngen")
        self.assertEqual(
            admin.get("/api/event/", {"template_id": 987654}).data["count"], 0
        )

        # two contacts of theirs, one of them checked: ordered by the checks,
        # ascending and descending tell them apart
        self.network.contacts.add(self.other_contact)
        check = ContactCheck.objects.create(contact=self.other_contact, confirmed=True)
        Contact.objects.filter(pk=self.other_contact.pk).update(last_check=check)
        by_check = [
            [
                r["url"]
                for r in admin.get(
                    "/api/contact/",
                    {"ordering": ordering, "network_id": self.network.id},
                ).data["results"]
            ]
            for ordering in ("last_check", "-last_check")
        ]
        self.assertNotEqual(by_check[0], by_check[1])
        default = [
            r["url"] for r in self.client.get(self.url("contact/")).data["results"]
        ]
        self.assertEqual(len(default), 2)
        for ordering in (
            "last_check",
            "-last_check",
            "last_check__confirmed",
            "-last_check__confirmed",
        ):
            with self.subTest(ordering=ordering):
                response = self.client.get(self.url("contact/"), {"ordering": ordering})
                self.assertEqual([r["url"] for r in response.data["results"]], default)

    def test_what_a_taxonomy_links_to_is_not_theirs_to_read(self):
        # The detail of a taxonomy links to its audit log, reports, playbooks
        # and group. That they see the links is fine; what is behind is not
        taxonomy = Taxonomy.objects.get(slug="copyright")
        playbook = Playbook.objects.create(name="Playbook of the analysts")
        playbook.taxonomy.add(taxonomy)
        Report.objects.get_or_create(
            taxonomy=taxonomy, lang="en", defaults={"problem": "A problem"}
        )
        # update(): the group of a taxonomy in a tree is not changed by save()
        group = TaxonomyGroup.objects.create(name="Group of the analysts")
        Taxonomy.objects.filter(pk=taxonomy.pk).update(group=group)

        detail = self.client.get(f"/api/taxonomy/{taxonomy.id}/")
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        links = {
            "history": detail.data["history"],
            "reports": detail.data["reports"],
            "playbooks": detail.data["playbooks"],
            "group": [detail.data["group"]],
        }
        for field, targets in links.items():
            self.assertTrue(targets and all(targets), field)
            for link in targets:
                with self.subTest(field=field, link=link):
                    self.assertEqual(
                        self.client.get(link).status_code, status.HTTP_403_FORBIDDEN
                    )


class NetworkAdminGroupMigrationTestCase(TestCase):
    """
    The migration that repairs the "Network Admin" group of the installations
    already running: only the permissions the shipped group got wrong change.
    """

    # What the group of the previous fixture held
    OLD = {
        "view_group",
        "view_permission",
        "add_artifact",
        "add_communicationchanneltyperelation",
        "change_communicationchanneltyperelation",
        "delete_communicationchanneltyperelation",
        "view_communicationchanneltyperelation",
        "view_minified_artifact",
        "view_minified_case",
        "view_minified_user",
        "add_edge",
        "view_emailmessage",
        "delete_event_network_admin",
        "change_network_network_admin",
        "change_taxonomy",
        "delete_taxonomy",
        "view_case_network_admin",
        "view_dashboard",
        "can_mark_event_as_solved",
        "view_minified_entity",
        "view_minified_feed",
        "view_minified_priority",
        "view_minified_taxonomy",
        "view_minified_tlp",
    }

    def setUp(self):
        self.migration = import_module(
            "ngen.migrations.0040_network_admin_group_permissions"
        )

    def migrate(self):
        self.migration.repair_network_admin_group(
            apps, SimpleNamespace(connection=connection)
        )

    def group_with(self, name, codenames):
        group = Group.objects.create(name=name)
        permissions = Permission.objects.filter(
            codename__in=codenames, content_type__app_label__in=["ngen", "auth"]
        )
        self.assertEqual(permissions.count(), len(codenames))
        group.permissions.set(permissions)
        return group

    def codenames(self, group):
        return set(group.permissions.values_list("codename", flat=True))

    def test_the_lists_of_the_migration_are_the_change_of_the_fixture(self):
        mistaken = {codename for codename, _, _ in self.migration.SHIPPED_BY_MISTAKE}
        missing = {codename for codename, _, _ in self.migration.MISSING}
        self.assertEqual(mistaken, self.OLD - NETWORK_ADMIN_PERMISSIONS)
        self.assertEqual(missing, NETWORK_ADMIN_PERMISSIONS - self.OLD)
        # every one of them names a permission that exists
        for codename, app_label, model in (
            self.migration.SHIPPED_BY_MISTAKE + self.migration.MISSING
        ):
            with self.subTest(codename=codename):
                self.assertTrue(
                    Permission.objects.filter(
                        codename=codename,
                        content_type__app_label=app_label,
                        content_type__model=model,
                    ).exists()
                )

    def test_an_installation_with_the_old_group_is_repaired(self):
        group = self.group_with("Network Admin", self.OLD)
        self.migrate()
        self.assertEqual(self.codenames(group), NETWORK_ADMIN_PERMISSIONS)

    def test_what_an_administrator_added_by_hand_is_kept(self):
        added = {"view_minified_contact", "add_evidence_network_admin"}
        group = self.group_with("Network Admin", self.OLD | added)
        self.migrate()
        self.assertEqual(self.codenames(group), NETWORK_ADMIN_PERMISSIONS | added)

    def test_other_groups_are_not_touched(self):
        # A group made to measure, a copy of the shipped one under another
        # name, and a role that holds some of the same permissions by design
        custom = self.group_with("Network Admin of the campus", self.OLD)
        other = self.group_with("Taxonomists", {"change_taxonomy", "delete_taxonomy"})
        self.group_with("Network Admin", self.OLD)
        self.migrate()
        self.assertEqual(self.codenames(custom), self.OLD)
        self.assertEqual(self.codenames(other), {"change_taxonomy", "delete_taxonomy"})

    def test_a_renamed_or_deleted_group_is_nothing_to_repair(self):
        renamed = self.group_with("Administradores de red", self.OLD)
        self.migrate()
        self.assertEqual(self.codenames(renamed), self.OLD)
        self.assertFalse(Group.objects.filter(name="Network Admin").exists())

    def test_a_new_installation_is_left_alone(self):
        # No groups when the migrations run: none is created
        self.migrate()
        self.assertFalse(Group.objects.exists())
        # and the group the fixture loads afterwards is already as it should
        call_command("loaddata", "group", verbosity=0)
        group = Group.objects.get(name="Network Admin")
        shipped = self.codenames(group)
        self.assertLessEqual(NETWORK_ADMIN_PERMISSIONS, shipped)
        others = {g.name: self.codenames(g) for g in Group.objects.exclude(pk=group.pk)}
        self.migrate()
        self.assertEqual(self.codenames(group), shipped)
        self.assertEqual(
            others,
            {g.name: self.codenames(g) for g in Group.objects.exclude(pk=group.pk)},
        )

    def test_running_it_twice_changes_nothing(self):
        group = self.group_with("Network Admin", self.OLD | {"view_minified_contact"})
        self.migrate()
        once = self.codenames(group)
        self.migrate()
        self.assertEqual(self.codenames(group), once)

    def test_a_permission_of_the_same_name_on_another_model_is_kept(self):
        group = self.group_with("Network Admin", self.OLD)
        homonym = Permission.objects.create(
            codename="change_taxonomy",
            name="Not the one of the taxonomies",
            content_type=ContentType.objects.get_for_model(Feed),
        )
        group.permissions.add(homonym)
        self.migrate()
        self.assertTrue(group.permissions.filter(pk=homonym.pk).exists())
        self.assertEqual(
            self.codenames(group), NETWORK_ADMIN_PERMISSIONS | {"change_taxonomy"}
        )
        self.assertEqual(
            group.permissions.filter(codename="change_taxonomy").count(), 1
        )

    def test_a_permission_that_does_not_exist_yet_is_created(self):
        # An installation several releases behind: the permissions of the
        # models are created once the migrations have run, after this one
        group = self.group_with("Network Admin", self.OLD)
        Permission.objects.filter(
            codename__in=["view_minified_tag", "view_minified_state"]
        ).delete()
        self.migrate()
        self.assertEqual(self.codenames(group), NETWORK_ADMIN_PERMISSIONS)

    def test_the_migration_runs_with_the_historical_models(self):
        # As migrate runs it: with the models of the migration, not the
        # current ones, on the old group and a permission not there yet. The
        # schema is not moved, later migrations may not be reversible
        group = self.group_with("Network Admin", self.OLD | {"view_minified_contact"})
        custom = self.group_with("Network Admin of the campus", self.OLD)
        Permission.objects.filter(codename="view_minified_tag").delete()

        state = MigrationExecutor(connection).loader.project_state(
            ("ngen", "0040_network_admin_group_permissions")
        )
        self.migration.repair_network_admin_group(
            state.apps, SimpleNamespace(connection=connection)
        )

        self.assertEqual(
            self.codenames(group),
            NETWORK_ADMIN_PERMISSIONS | {"view_minified_contact"},
        )
        self.assertEqual(self.codenames(custom), self.OLD)
        # as post_migrate would have left it: one permission of each
        self.assertEqual(
            Permission.objects.filter(codename="view_minified_tag").count(), 1
        )
