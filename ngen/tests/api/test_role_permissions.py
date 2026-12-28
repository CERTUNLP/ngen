"""
What the roles of the fixture reach of the endpoints that started asking for
a permission, and what a network admin cannot do with evidence.
"""

import shutil
import tempfile

from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from ngen.models import (
    Case,
    Contact,
    Event,
    Evidence,
    Feed,
    Network,
    Priority,
    State,
    Taxonomy,
    Tlp,
    User,
)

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

NETWORK_ADMIN = "/api/networkadmin/"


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

    def test_a_network_admin_does_not_identify_addresses(self):
        # The forms that create and edit events, networks and templates call
        # this endpoint. A network admin has no event form, and the network
        # ones write to the analyst endpoints, which are not theirs
        user = member_of("Network Admin", "netadmin")
        self.assertFalse(user.has_perm("ngen.use_stringidentifier"))
        response = client_for(user).post(
            "/api/stringidentifier/", {"input_string": "10.1.2.3"}
        )
        self.assertEqual(response.status_code, 403)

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

    def test_no_permission_to_write_evidence_as_a_network_admin_is_left(self):
        # Only reading it is a permission: nothing would ask for the others
        self.assertEqual(
            list(
                Permission.objects.filter(
                    codename__contains="evidence_network_admin"
                ).values_list("codename", flat=True)
            ),
            ["view_evidence_network_admin"],
        )

    def test_a_network_admin_does_not_reach_the_retests(self):
        client = client_for(member_of("Network Admin", "netadmin"))
        self.assertEqual(client.get("/api/eventanalysis/").status_code, 403)
        self.assertEqual(client.get("/api/analyzermapping/").status_code, 403)


class TestNetworkAdminEvidence(APITestCase):
    """
    A network admin reads the evidence of their events and cases. They do not
    add, edit or delete a piece of evidence, whatever network admin
    permissions their role holds: not through the evidence endpoint, not as
    files sent with an event or a case.
    """

    fixtures = FIXTURES + ["group.json"]

    @classmethod
    def setUpTestData(cls):
        cls.media_root = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.media_root, ignore_errors=True)

        # Every network admin permission there is, the most a role could hold
        cls.user = User.objects.create_user(
            username="netadmin", email="netadmin@ngen.test", password="Secret1!x"
        )
        cls.user.user_permissions.set(
            Permission.objects.filter(
                content_type__app_label="ngen", codename__endswith="_network_admin"
            )
        )
        contact = Contact.objects.create(
            name="Net admin", username="netadmin@ngen.test", type="email"
        )
        contact.users.add(cls.user)
        cls.network = Network.objects.create(cidr="10.77.0.0/16", type="internal")
        cls.network.contacts.add(contact)

        with override_settings(MEDIA_ROOT=cls.media_root):
            cls.event = Event.objects.create(
                cidr="10.77.1.1/32",
                taxonomy=Taxonomy.objects.get(slug="copyright"),
                feed=Feed.objects.get(slug="csirtamericas"),
                tlp=Tlp.objects.get(slug="green"),
                priority=Priority.objects.get(slug="high"),
                reporter=User.objects.get(username="ngen"),
            )
            cls.case = Case.objects.create(
                name="theirs",
                tlp=Tlp.objects.get(slug="green"),
                priority=Priority.objects.get(slug="high"),
                state=State.objects.get(slug="open"),
            )
            cls.event.case = cls.case
            cls.event.save()
            cls.evidence = Evidence.objects.create(
                file=SimpleUploadedFile("own.txt", b"own evidence"),
                content_object=cls.event,
            )

    def setUp(self):
        settings = override_settings(MEDIA_ROOT=self.media_root)
        settings.enable()
        self.addCleanup(settings.disable)
        self.client = client_for(User.objects.get(pk=self.user.pk))
        self.evidence_count = Evidence.objects.count()

    @staticmethod
    def a_file():
        return SimpleUploadedFile("new.txt", b"new evidence")

    def assertNoNewEvidence(self):
        self.assertEqual(Evidence.objects.count(), self.evidence_count)

    def test_the_setup_is_a_network_admin_of_the_event(self):
        self.assertEqual(self.event.network, self.network)
        response = self.client.get(f"{NETWORK_ADMIN}event/{self.event.id}/")
        self.assertEqual(response.status_code, 200)

    def test_they_read_the_evidence(self):
        response = self.client.get(f"{NETWORK_ADMIN}evidence/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        response = self.client.get(f"{NETWORK_ADMIN}evidence/{self.evidence.id}/")
        self.assertEqual(response.status_code, 200)

    def test_they_cannot_add_evidence_through_its_endpoint(self):
        response = self.client.post(
            f"{NETWORK_ADMIN}evidence/", {"file": self.a_file()}, format="multipart"
        )
        self.assertEqual(response.status_code, 403)
        self.assertNoNewEvidence()

    def test_they_cannot_edit_evidence(self):
        url = f"{NETWORK_ADMIN}evidence/{self.evidence.id}/"
        for method in ("put", "patch"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    url, {"file": self.a_file()}, format="multipart"
                )
                self.assertEqual(response.status_code, 403)
        self.evidence.refresh_from_db()
        self.assertEqual(self.evidence.original_filename, "own.txt")
        self.assertNoNewEvidence()

    def test_they_cannot_delete_evidence(self):
        url = f"{NETWORK_ADMIN}evidence/{self.evidence.id}/"
        self.assertEqual(self.client.delete(url).status_code, 403)
        # nor through the analyst endpoint, which is not theirs
        response = self.client.delete(f"/api/evidence/{self.evidence.id}/")
        self.assertEqual(response.status_code, 403)
        # not a matter of role: the method is not listed in the view
        superuser = client_for(User.objects.get(username="ngen"))
        self.assertEqual(superuser.delete(url).status_code, 403)
        self.assertTrue(Evidence.objects.filter(pk=self.evidence.pk).exists())

    def test_an_analist_still_deletes_evidence(self):
        # one of its own: deleting it removes the file from the disk too
        evidence = Evidence.objects.create(
            file=SimpleUploadedFile("spare.txt", b"spare evidence"),
            content_object=self.event,
        )
        client = client_for(member_of("Analist", "analist"))
        response = client.delete(f"/api/evidence/{evidence.id}/")
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Evidence.objects.filter(pk=evidence.pk).exists())

    def test_not_even_a_superuser_adds_evidence_through_that_endpoint(self):
        # The methods are not listed in the view: it is not a matter of role
        client = client_for(User.objects.get(username="ngen"))
        response = client.post(
            f"{NETWORK_ADMIN}evidence/", {"file": self.a_file()}, format="multipart"
        )
        self.assertEqual(response.status_code, 403)
        self.assertNoNewEvidence()

    def test_they_cannot_add_evidence_by_editing_an_event(self):
        url = f"{NETWORK_ADMIN}event/{self.event.id}/"
        response = self.client.patch(
            url,
            {"notes": "with a file", "tags": ["sneaked"], "evidence": self.a_file()},
            format="multipart",
        )
        self.assertEqual(response.status_code, 403)
        self.assertNoNewEvidence()
        # refused as a whole: nothing of the request was saved on the way
        self.event.refresh_from_db()
        self.assertNotEqual(self.event.notes, "with a file")
        self.assertEqual(self.event.tags.count(), 0)

        # the same edition without the file goes through
        response = self.client.patch(url, {"notes": "no file"}, format="multipart")
        self.assertEqual(response.status_code, 200)
        self.event.refresh_from_db()
        self.assertEqual(self.event.notes, "no file")

    def test_they_cannot_add_evidence_by_creating_an_event(self):
        def url(name, model, slug):
            pk = model.objects.get(slug=slug).pk
            return "http://testserver" + reverse(f"{name}-detail", kwargs={"pk": pk})

        data = {
            "cidr": "10.77.2.2/32",
            "priority": url("priority", Priority, "high"),
            "tlp": url("tlp", Tlp, "green"),
            "taxonomy": url("taxonomy", Taxonomy, "copyright"),
            "feed": url("feed", Feed, "csirtamericas"),
        }
        events = Event.objects.count()
        response = self.client.post(
            f"{NETWORK_ADMIN}event/",
            {**data, "evidence": self.a_file()},
            format="multipart",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Event.objects.count(), events)
        self.assertNoNewEvidence()

    def test_they_cannot_add_evidence_by_editing_a_case(self):
        url = f"{NETWORK_ADMIN}case/{self.case.id}/"
        response = self.client.patch(
            url,
            {"name": "renamed", "tags": ["sneaked"], "evidence": self.a_file()},
            format="multipart",
        )
        self.assertEqual(response.status_code, 403)
        self.assertNoNewEvidence()
        self.case.refresh_from_db()
        self.assertEqual(self.case.name, "theirs")
        self.assertEqual(self.case.tags.count(), 0)

        # the same edition without the file goes through
        response = self.client.patch(url, {"name": "renamed"}, format="multipart")
        self.assertEqual(response.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.name, "renamed")

    def test_an_analist_still_adds_evidence_to_events_and_cases(self):
        client = client_for(member_of("Analist", "analist"))
        for url in (f"/api/event/{self.event.id}/", f"/api/case/{self.case.id}/"):
            with self.subTest(url=url):
                count = Evidence.objects.count()
                response = client.patch(
                    url, {"evidence": self.a_file()}, format="multipart"
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(Evidence.objects.count(), count + 1)


class TestNetworkAdminMergedEvents(APITestCase):
    """
    What a network admin sees of merged events, as it is on develop: the
    events of their networks, whether parents or children. Being the contact
    of a child does not open a parent of another network.
    """

    fixtures = FIXTURES

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="netadmin", email="netadmin@ngen.test", password="Secret1!x"
        )
        cls.user.user_permissions.set(
            Permission.objects.filter(
                content_type__app_label="ngen", codename__endswith="_network_admin"
            )
        )
        contact = Contact.objects.create(
            name="Net admin", username="netadmin@ngen.test", type="email"
        )
        contact.users.add(cls.user)
        network = Network.objects.create(cidr="10.77.0.0/16", type="internal")
        network.contacts.add(contact)
        Network.objects.create(cidr="10.88.0.0/16", type="internal")

        cls.own_parent = cls.event("10.77.1.1/32")
        cls.own_child = cls.event("10.77.1.2/32", parent=cls.own_parent)
        cls.foreign_parent = cls.event("10.88.1.1/32")
        cls.child_of_foreign = cls.event("10.77.2.2/32", parent=cls.foreign_parent)

    @staticmethod
    def event(cidr, parent=None):
        event = Event.objects.create(
            cidr=cidr,
            taxonomy=Taxonomy.objects.get(slug="copyright"),
            feed=Feed.objects.get(slug="csirtamericas"),
            tlp=Tlp.objects.get(slug="green"),
            priority=Priority.objects.get(slug="high"),
            reporter=User.objects.get(username="ngen"),
        )
        if parent is not None:
            event.parent = parent
            event.save()
        return event

    def setUp(self):
        self.client = client_for(User.objects.get(pk=self.user.pk))

    def url(self, event):
        return f"{NETWORK_ADMIN}event/{event.id}/"

    def test_they_see_their_event_and_its_children(self):
        response = self.client.get(self.url(self.own_parent))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["children"],
            [f"http://testserver{self.url(self.own_child)}"],
        )
        self.assertEqual(self.client.get(self.url(self.own_child)).status_code, 200)

    def test_seeing_a_child_does_not_open_its_parent(self):
        self.assertEqual(
            self.client.get(self.url(self.child_of_foreign)).status_code, 200
        )
        self.assertEqual(
            self.client.get(self.url(self.foreign_parent)).status_code, 404
        )

    def test_the_list_has_their_events_and_not_the_parent_of_another_network(self):
        response = self.client.get(f"{NETWORK_ADMIN}event/", {"page_size": 100})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            sorted(result["url"] for result in response.data["results"]),
            sorted(
                f"http://testserver{self.url(event)}"
                for event in (self.own_parent, self.own_child, self.child_of_foreign)
            ),
        )
