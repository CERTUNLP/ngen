from importlib import import_module
from unittest import mock

from constance.test import override_config
from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.core import mail
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from ngen.models import (
    Case,
    Contact,
    Event,
    Feed,
    Network,
    NetworkEntity,
    Priority,
    SolvedMark,
    State,
    Taxonomy,
    Tlp,
    User,
)


class EventSolvedMarkTestCase(APITestCase):
    """
    The solved mark of an event: a date on the event that stands for its
    merged ones, set and taken away by whoever may interact with the event.
    A network admin does it on the events of their networks, an analyst on
    any event. Nothing is written on the merged events and nothing of the
    case changes.

    Not an APITestCaseWithLogin: the clients here are a network admin and an
    analyst, not the administrator of the fixture.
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
    def setUpTestData(cls):
        cls.admin = User.objects.get(username="ngen")
        cls.user = cls.create_user("netadmin", "Network Admin")
        cls.other_user = cls.create_user("othernetadmin", "Network Admin")
        cls.analyst = cls.create_user("analyst", "Analist")
        cls.administrator = cls.create_user("administrator", "Administrator")
        cls.responder = cls.create_user("responder", "Incident Responder")
        cls.superuser = User.objects.create_superuser(
            username="root", email="root@ngen.test", password="root"
        )
        # An analyst who is a contact of a network too
        cls.dual = cls.create_user("dual", "Analist")

        cls.contact, cls.network = cls.create_network(
            "10.10.0.0/16", "Own entity", cls.user
        )
        cls.other_contact, cls.other_network = cls.create_network(
            "192.168.0.0/16", "Other entity", cls.other_user
        )
        cls.contact.users.add(cls.dual)

        cls.own_event = cls.create_event("10.10.1.1")
        cls.own_event_2 = cls.create_event("10.10.1.2")
        cls.own_event_3 = cls.create_event("10.10.1.3")
        cls.other_event = cls.create_event("192.168.1.1")
        cls.other_event_2 = cls.create_event("192.168.1.2")

        cls.open = State.objects.get(slug="open")
        cls.own_case = cls.create_case("own", [cls.own_event, cls.own_event_2])
        cls.shared_case = cls.create_case("shared", [cls.own_event_3, cls.other_event])
        cls.other_case = cls.create_case("other", [cls.other_event_2])

    @classmethod
    def create_user(cls, username, group):
        user = User.objects.create_user(
            username=username, email=f"{username}@ngen.test", password=username
        )
        user.groups.add(Group.objects.get(name=group))
        return user

    @classmethod
    def create_network(cls, cidr, entity_name, user):
        contact = Contact.objects.create(
            name=f"Contact of {entity_name}", username=user.email, type="email"
        )
        contact.users.add(user)
        network = Network.objects.create(
            cidr=cidr, network_entity=NetworkEntity.objects.create(name=entity_name)
        )
        network.contacts.add(contact)
        return contact, network

    @classmethod
    def create_event(cls, address, **kwargs):
        event = Event.objects.create(
            cidr=address,
            taxonomy=Taxonomy.objects.get(slug="copyright"),
            feed=Feed.objects.get(slug="csirtamericas"),
            tlp=Tlp.objects.get(slug="green"),
            priority=Priority.objects.get(slug="high"),
            reporter=cls.admin,
            date=timezone.now(),
            **kwargs,
        )
        event.refresh_from_db()
        return event

    @classmethod
    def create_case(cls, name, events):
        case = Case.objects.create(
            name=name,
            state=cls.open,
            priority=Priority.objects.get(slug="high"),
            tlp=Tlp.objects.get(slug="green"),
            date=timezone.now(),
        )
        for event in events:
            event.case = case
            event.save()
        return case

    def setUp(self):
        self.client = self.client_for(self.user)
        self.other_client = self.client_for(self.other_user)
        self.analyst_client = self.client_for(self.analyst)
        self.dual_client = self.client_for(self.dual)

    @staticmethod
    def client_for(user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    # Urls: the network admin goes through their own API, the analyst
    # through the one of the analysts

    @staticmethod
    def event_url(event, action="mark", network_admin=True):
        basename = "networkadminevent" if network_admin else "event"
        return reverse(f"{basename}-{action}_solved", kwargs={"uuid": event.uuid})

    @staticmethod
    def case_url(case, action="mark", network_admin=True):
        basename = "networkadmincase" if network_admin else "case"
        return reverse(f"{basename}-{action}_solved", kwargs={"pk": case.pk})

    @staticmethod
    def detail(client, event, network_admin=True):
        basename = "networkadminevent" if network_admin else "event"
        return client.get(reverse(f"{basename}-detail", kwargs={"pk": event.pk})).data

    def mark(self, event, client=None):
        return (client or self.client).post(self.event_url(event))

    @staticmethod
    def solved_entry(event):
        """
        The last entry of the audit log about the solved date of the event.
        """
        return event.history.filter(changes__contains="solved_date").latest()

    def assert_solved(self, event, solved=True):
        event.refresh_from_db()
        self.assertEqual(event.solved_date is not None, solved)
        self.assertEqual(event.solved_marks.count(), 1 if solved else 0)
        self.assertEqual("solved" in event.tags.names(), solved)

    # The scenario

    def test_events_landed_in_the_network_of_their_address(self):
        for event in (self.own_event, self.own_event_2, self.own_event_3):
            self.assertEqual(event.network, self.network)
        for event in (self.other_event, self.other_event_2):
            self.assertEqual(event.network, self.other_network)

    # Marking an event

    def test_network_admin_marks_an_event_of_their_networks(self):
        before = timezone.now()

        response = self.mark(self.own_event)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_solved(self.own_event)
        self.assertGreaterEqual(self.own_event.solved_date, before)
        self.assertEqual(response.data["solved_date"], self.own_event.solved_date)
        mark = self.own_event.solved_marks.get()
        self.assertEqual(mark.user, self.user)
        self.assertEqual(mark.contact, self.contact)

    def test_event_tells_when_it_was_marked(self):
        self.assertIsNone(self.detail(self.client, self.own_event)["solved_date"])

        self.mark(self.own_event)

        data = self.detail(self.client, self.own_event)
        self.assertIsNotNone(data["solved_date"])
        self.assertEqual(data["solved_recurrences"], 0)

    def test_network_admin_is_not_told_who_marked_nor_the_marks(self):
        self.mark(self.own_event)

        data = self.detail(self.client, self.own_event)

        self.assertNotIn("solved_by", data)
        self.assertNotIn("solved_marks", data)

    def test_analyst_is_told_who_marked(self):
        self.mark(self.own_event)

        data = self.detail(self.analyst_client, self.own_event, network_admin=False)

        self.assertEqual(data["solved_by"], "netadmin")
        self.assertIsNone(
            self.detail(self.analyst_client, self.own_event_2, network_admin=False)[
                "solved_by"
            ]
        )

    def test_marking_twice_keeps_the_first_mark(self):
        self.mark(self.own_event)
        self.own_event.refresh_from_db()
        solved_date = self.own_event.solved_date

        response = self.mark(self.own_event)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["detail"], "Event already marked as solved")
        self.assert_solved(self.own_event)
        self.assertEqual(self.own_event.solved_date, solved_date)

    def test_network_admin_cannot_mark_an_event_of_another_network(self):
        response = self.mark(self.other_event)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_solved(self.other_event, False)

    def test_network_admin_cannot_mark_through_the_api_of_the_analysts_either(self):
        response = self.client.post(
            self.event_url(self.other_event, network_admin=False)
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_solved(self.other_event, False)

    def test_event_without_a_network_is_of_no_network_admin(self):
        Event.objects.filter(pk=self.own_event.pk).update(network=None)

        response = self.mark(self.own_event)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_solved(self.own_event, False)

    def test_mark_needs_the_permission(self):
        """
        Being a contact of the network is not enough without the permission
        to mark, nor is editing events.
        """
        permission = Permission.objects.get(codename="can_mark_event_as_solved")
        for group in ("Network Admin", "Analist"):
            Group.objects.get(name=group).permissions.remove(permission)

        for client in (self.client, self.analyst_client, self.dual_client):
            for action in ("mark", "unmark"):
                for network_admin in (True, False):
                    for url in (
                        self.event_url(self.own_event, action, network_admin),
                        self.case_url(self.own_case, action, network_admin),
                    ):
                        response = client.post(url)
                        self.assertEqual(
                            response.status_code, status.HTTP_403_FORBIDDEN
                        )
        self.assert_solved(self.own_event, False)

    def test_anonymous_cannot_mark(self):
        self.mark(self.own_event_2)

        for action in ("mark", "unmark"):
            for network_admin in (True, False):
                for url in (
                    self.event_url(self.own_event, action, network_admin),
                    self.event_url(self.own_event_2, action, network_admin),
                    self.case_url(self.own_case, action, network_admin),
                ):
                    response = APIClient().post(url)
                    self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assert_solved(self.own_event, False)
        self.assert_solved(self.own_event_2)

    def test_mark_only_answers_post(self):
        for action in ("mark", "unmark"):
            response = self.client.get(self.event_url(self.own_event, action))
            self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_mark_is_audited_to_whoever_marked(self):
        self.mark(self.own_event)

        entry = self.solved_entry(self.own_event)
        self.assertEqual(entry.actor, self.user)
        self.assertIn("solved_date", entry.changes_dict)

        self.analyst_client.post(
            self.event_url(self.own_event, "unmark", network_admin=False)
        )

        entry = self.solved_entry(self.own_event)
        self.assertEqual(entry.actor, self.analyst)
        self.assertEqual(entry.changes_dict["solved_date"][1], "None")

    # Taking the mark away

    def test_network_admin_unmarks_an_event_of_their_networks(self):
        self.mark(self.own_event)

        response = self.client.post(self.event_url(self.own_event, "unmark"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data["solved_date"])
        self.assert_solved(self.own_event, False)

    def test_unmarking_an_event_that_is_not_marked_changes_nothing(self):
        response = self.client.post(self.event_url(self.own_event, "unmark"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["detail"], "Event was not marked as solved")
        self.assert_solved(self.own_event, False)

    def test_network_admin_cannot_unmark_an_event_of_another_network(self):
        self.mark(self.other_event, self.other_client)

        response = self.client.post(self.event_url(self.other_event, "unmark"))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_solved(self.other_event)

    def test_marking_again_after_unmarking_names_the_new_author(self):
        self.mark(self.own_event)
        self.client.post(self.event_url(self.own_event, "unmark"))

        self.analyst_client.post(self.event_url(self.own_event, network_admin=False))

        self.assert_solved(self.own_event)
        mark = self.own_event.solved_marks.get()
        self.assertEqual(mark.user, self.analyst)
        self.assertIsNone(mark.contact)

    # The analyst: any event, no networks of their own

    def test_analyst_marks_and_unmarks_any_event(self):
        for event in (self.own_event, self.other_event):
            response = self.analyst_client.post(
                self.event_url(event, network_admin=False)
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assert_solved(event)

            response = self.analyst_client.post(
                self.event_url(event, "unmark", network_admin=False)
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assert_solved(event, False)

    def test_analyst_unmarks_what_a_network_admin_marked(self):
        self.mark(self.own_event)

        response = self.analyst_client.post(
            self.event_url(self.own_event, "unmark", network_admin=False)
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_solved(self.own_event, False)

    # The other roles: whoever edits events marks as the analyst does, and
    # whoever only reads them sees the marks

    def test_administrator_and_superuser_mark_and_unmark_any_event(self):
        for user in (self.administrator, self.superuser):
            client = self.client_for(user)
            for event in (self.own_event, self.other_event):
                response = client.post(self.event_url(event, network_admin=False))
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assert_solved(event)
                mark = event.solved_marks.get()
                self.assertEqual(mark.user, user)
                self.assertIsNone(mark.contact)
                data = self.detail(client, event, network_admin=False)
                self.assertEqual(data["solved_by"], user.username)

                response = client.post(
                    self.event_url(event, "unmark", network_admin=False)
                )
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assert_solved(event, False)

            response = client.post(self.case_url(self.shared_case, network_admin=False))
            self.assertEqual(
                response.data, {"marked": 2, "already_solved": 0, "skipped": 0}
            )
            response = client.post(
                self.case_url(self.shared_case, "unmark", network_admin=False)
            )
            self.assertEqual(
                response.data, {"unmarked": 2, "not_solved": 0, "skipped": 0}
            )
            self.assert_solved(self.other_event, False)

    def test_administrator_and_superuser_unmark_what_a_network_admin_marked(self):
        for user in (self.administrator, self.superuser):
            self.mark(self.own_event)

            response = self.client_for(user).post(
                self.event_url(self.own_event, "unmark", network_admin=False)
            )

            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assert_solved(self.own_event, False)

    def test_incident_responder_sees_the_marks_and_does_not_set_them(self):
        """
        An incident responder reads events and cases and holds no permission
        to mark: they see the mark, who set it and the counters, and every
        action refuses them.
        """
        client = self.client_for(self.responder)
        self.mark(self.own_event)
        self.create_event("10.10.1.1")

        for action in ("mark", "unmark"):
            for network_admin in (True, False):
                for url in (
                    self.event_url(self.own_event, action, network_admin),
                    self.event_url(self.own_event_2, action, network_admin),
                    self.case_url(self.own_case, action, network_admin),
                ):
                    response = client.post(url)
                    self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_solved(self.own_event)
        self.assert_solved(self.own_event_2, False)

        data = self.detail(client, self.own_event, network_admin=False)
        self.assertIsNotNone(data["solved_date"])
        self.assertEqual(data["solved_recurrences"], 1)
        self.assertEqual(data["solved_by"], "netadmin")
        case = client.get(reverse("case-detail", kwargs={"pk": self.own_case.pk})).data
        self.assertEqual((case["events_solved"], case["events_total"]), (1, 2))
        # The marks themselves are of the analysts
        mark = self.own_event.solved_marks.get()
        for response in (
            client.get(reverse("solvedmark-list")),
            client.get(reverse("solvedmark-detail", kwargs={"pk": mark.pk})),
            client.delete(reverse("solvedmark-detail", kwargs={"pk": mark.pk})),
            self.post_mark(self.own_event_2, client),
        ):
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_solved(self.own_event)
        self.assert_solved(self.own_event_2, False)

    # The network admin API is used as a network admin, whatever else the
    # user may do: an analyst who is a contact of a network reaches there the
    # events of their networks, and the rest through the API of the analysts

    def test_analyst_marks_only_the_events_of_their_networks_as_network_admin(self):
        response = self.dual_client.post(self.event_url(self.own_event))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_solved(self.own_event)
        mark = self.own_event.solved_marks.get()
        self.assertEqual((mark.user, mark.contact), (self.dual, self.contact))

        for action in ("mark", "unmark"):
            response = self.dual_client.post(self.event_url(self.other_event, action))
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_solved(self.other_event, False)

        # As an analyst, any event
        response = self.dual_client.post(
            self.event_url(self.other_event, network_admin=False)
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_solved(self.other_event)

        # And the mark of another network is not taken away as a network admin
        response = self.dual_client.post(self.event_url(self.other_event, "unmark"))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_solved(self.other_event)

    def test_superuser_and_administrator_reach_only_their_networks_as_network_admin(
        self,
    ):
        """
        Not even a superuser acts on the events of others through the
        network admin API: a contact of no network finds nothing there, and
        a contact of one reaches its events.
        """
        for user in (self.superuser, self.administrator):
            client = self.client_for(user)
            for action in ("mark", "unmark"):
                response = client.post(self.event_url(self.own_event, action))
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                response = client.post(self.case_url(self.own_case, action))
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
            self.assert_solved(self.own_event, False)

            self.contact.users.add(user)
            response = client.post(self.case_url(self.shared_case))
            self.assertEqual(
                response.data, {"marked": 1, "already_solved": 0, "skipped": 1}
            )
            self.assert_solved(self.own_event_3)
            self.assert_solved(self.other_event, False)
            self.assertEqual(
                client.post(self.event_url(self.other_event)).status_code,
                status.HTTP_403_FORBIDDEN,
            )
            response = client.post(self.case_url(self.shared_case, "unmark"))
            self.assertEqual(
                response.data, {"unmarked": 1, "not_solved": 0, "skipped": 1}
            )

    def test_case_listed_to_a_network_admin_with_nothing_to_mark_answers_zeros(self):
        """
        A case whose only event of theirs is a merged one is listed to the
        network admin: the actions answer that there was nothing to mark,
        not that the case does not exist.
        """
        child = self.create_event("10.10.1.1")
        self.assertEqual(child.parent, self.own_event)
        Event.objects.filter(pk=child.pk).update(case=self.other_case)
        listed = self.client.get(reverse("networkadmincase-list")).data["results"]
        self.assertIn(str(self.other_case.uuid), {c["uuid"] for c in listed})

        response = self.client.post(self.case_url(self.other_case))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data, {"marked": 0, "already_solved": 0, "skipped": 1}
        )
        response = self.client.post(self.case_url(self.other_case, "unmark"))
        self.assertEqual(response.data, {"unmarked": 0, "not_solved": 0, "skipped": 1})
        self.assert_solved(self.other_event_2, False)
        self.assert_solved(child, False)

    def test_analyst_marks_only_their_events_of_a_case_as_network_admin(self):
        response = self.dual_client.post(self.case_url(self.shared_case))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data, {"marked": 1, "already_solved": 0, "skipped": 1}
        )
        self.assert_solved(self.own_event_3)
        self.assert_solved(self.other_event, False)
        self.assertEqual(self.own_event_3.solved_marks.get().contact, self.contact)

        self.mark(self.other_event, self.other_client)
        response = self.dual_client.post(self.case_url(self.shared_case, "unmark"))

        self.assertEqual(response.data, {"unmarked": 1, "not_solved": 0, "skipped": 1})
        self.assert_solved(self.own_event_3, False)
        self.assert_solved(self.other_event)

        # As an analyst, every event of the case
        response = self.dual_client.post(
            self.case_url(self.shared_case, "unmark", network_admin=False)
        )
        self.assertEqual(response.data, {"unmarked": 1, "not_solved": 1, "skipped": 0})
        self.assert_solved(self.other_event, False)

    def test_analyst_is_counted_their_events_of_a_case_as_network_admin(self):
        """
        What the network admin API tells and what its action does go
        together: the counters are of the events of their networks.
        """
        response = self.dual_client.post(self.case_url(self.shared_case))
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        def counts(basename):
            data = self.dual_client.get(
                reverse(f"{basename}-detail", kwargs={"pk": self.shared_case.pk})
            ).data
            return data["events_solved"], data["events_total"]

        self.assertEqual(counts("networkadmincase"), (1, 1))
        self.assertEqual(counts("case"), (1, 2))

    def test_case_of_another_network_does_not_exist_as_network_admin(self):
        """
        Nor for an analyst: the network admin API holds the cases with an
        event of the networks of the user. A plain analyst, a contact of no
        network, finds nothing there.
        """
        for client in (self.dual_client, self.analyst_client):
            for action in ("mark", "unmark"):
                response = client.post(self.case_url(self.other_case, action))
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        for action in ("mark", "unmark"):
            self.assertEqual(
                self.analyst_client.post(
                    self.case_url(self.own_case, action)
                ).status_code,
                status.HTTP_404_NOT_FOUND,
            )
            self.assertEqual(
                self.analyst_client.post(
                    self.event_url(self.own_event, action)
                ).status_code,
                status.HTTP_403_FORBIDDEN,
            )
        self.assert_solved(self.other_event_2, False)
        self.assert_solved(self.own_event, False)

        # Through the API of the analysts the case is there
        response = self.dual_client.post(
            self.case_url(self.other_case, network_admin=False)
        )
        self.assertEqual(
            response.data, {"marked": 1, "already_solved": 0, "skipped": 0}
        )

    # Merged events: the mark is of the event that stands for them

    def test_merged_events_are_not_written(self):
        child = self.create_event("10.10.1.1")
        self.assertEqual(child.parent, self.own_event)
        modified = child.modified

        self.mark(self.own_event)

        child.refresh_from_db()
        self.assertIsNone(child.solved_date)
        self.assertEqual(child.solved_marks.count(), 0)
        self.assertNotIn("solved", child.tags.names())
        self.assertEqual(child.modified, modified)

    def test_merged_event_is_not_marked_on_its_own(self):
        child = self.create_event("10.10.1.1")

        response = self.client.post(self.event_url(child))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assert_solved(child, False)
        self.assert_solved(self.own_event, False)

    def test_unmarking_a_merged_event_without_a_mark_changes_nothing(self):
        child = self.create_event("10.10.1.1")
        self.mark(self.own_event)

        response = self.client.post(self.event_url(child, "unmark"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["detail"], "Event was not marked as solved")
        self.assert_solved(child, False)
        # The mark of the event that stands for it is another one
        self.assert_solved(self.own_event)

    def test_new_detection_keeps_the_mark_and_counts_as_recurrence(self):
        """
        A detection equal to an event already marked as solved is merged into
        it: the event keeps its mark, the detection carries none, and the
        event tells how many arrived after the mark.
        """
        before = self.create_event("10.10.1.1")
        self.mark(self.own_event)
        self.own_event.refresh_from_db()
        solved_date = self.own_event.solved_date

        recurrences = [self.create_event("10.10.1.1") for _ in range(2)]

        for recurrence in recurrences:
            self.assertEqual(recurrence.parent, self.own_event)
            self.assertIsNone(recurrence.solved_date)
        self.assert_solved(self.own_event)
        self.assertEqual(self.own_event.solved_date, solved_date)
        self.assertEqual(before.parent, self.own_event)
        self.assertEqual(self.own_event.solved_recurrences, 2)
        self.assertEqual(
            self.detail(self.client, self.own_event)["solved_recurrences"], 2
        )
        self.assertEqual(
            self.detail(self.analyst_client, self.own_event, network_admin=False)[
                "solved_recurrences"
            ],
            2,
        )

    def test_recurrences_are_told_in_the_lists(self):
        self.mark(self.own_event)
        self.create_event("10.10.1.1")
        listed = {
            "networkadminevent-list": self.client,
            "event-list": self.analyst_client,
        }

        for name, client in listed.items():
            events = client.get(reverse(name), {"parent__isnull": "true"}).data
            counts = {e["uuid"]: e["solved_recurrences"] for e in events["results"]}
            self.assertEqual(counts[str(self.own_event.uuid)], 1)
            self.assertEqual(counts[str(self.own_event_2.uuid)], 0)

    def test_recurrences_of_another_network_are_not_counted_to_a_network_admin(self):
        """
        A merge by hand may hang an event of another network from one of
        theirs: the analyst counts it, the network admin does not.
        """
        self.mark(self.own_event)
        foreign = self.create_event("192.168.1.9", avoid_auto_merge=True)
        Event.objects.filter(pk=foreign.pk).update(parent=self.own_event)

        self.assertEqual(
            self.detail(self.client, self.own_event)["solved_recurrences"], 0
        )
        self.assertEqual(
            self.detail(self.analyst_client, self.own_event, network_admin=False)[
                "solved_recurrences"
            ],
            1,
        )

    def test_unmarking_forgets_the_recurrences(self):
        self.mark(self.own_event)
        self.create_event("10.10.1.1")

        self.client.post(self.event_url(self.own_event, "unmark"))

        self.assertEqual(
            self.detail(self.client, self.own_event)["solved_recurrences"], 0
        )

    def test_mark_does_not_move_to_the_event_a_marked_one_is_merged_into(self):
        self.mark(self.own_event)
        self.own_event.refresh_from_db()
        solved_date = self.own_event.solved_date

        self.own_event.parent = self.own_event_2
        self.own_event.save()

        self.assert_solved(self.own_event_2, False)
        # Nothing is written on the merged event either: it keeps what it had
        self.own_event.refresh_from_db()
        self.assertEqual(self.own_event.parent, self.own_event_2)
        self.assertEqual(self.own_event.solved_date, solved_date)

    def test_mark_of_an_event_merged_afterwards_can_be_taken_away(self):
        """
        The mark an event held when it was merged stays on it and is not
        left stuck: the network admin and the analyst may take it away, and
        nobody may set it again.
        """
        for event, client, network_admin in (
            (self.own_event, self.client, True),
            (self.own_event_3, self.analyst_client, False),
        ):
            self.mark(event)
            event.refresh_from_db()
            event.parent = self.own_event_2
            event.save()
            self.assert_solved(event)

            response = client.post(self.event_url(event, "unmark", network_admin))

            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assertIsNone(response.data["solved_date"])
            self.assert_solved(event, False)
            self.assertEqual(event.parent, self.own_event_2)
            self.assertEqual(
                client.post(self.event_url(event, "mark", network_admin)).status_code,
                status.HTTP_400_BAD_REQUEST,
            )
        self.assert_solved(self.own_event_2, False)

    def test_unmarking_a_merged_event_is_audited(self):
        self.mark(self.own_event)
        self.own_event.refresh_from_db()
        self.own_event.parent = self.own_event_2
        self.own_event.save()

        self.analyst_client.post(
            self.event_url(self.own_event, "unmark", network_admin=False)
        )

        entry = self.solved_entry(self.own_event)
        self.assertEqual(entry.actor, self.analyst)
        self.assertEqual(entry.changes_dict["solved_date"][1], "None")

    # The marks through their own API, the one of the analysts: the date and
    # the tag of the event follow whatever is written there

    @staticmethod
    def absolute(name, pk):
        return "http://testserver" + reverse(name, kwargs={"pk": pk})

    def post_mark(self, event, client=None, **data):
        data.setdefault("user", self.absolute("user-detail", self.analyst.pk))
        return (client or self.analyst_client).post(
            reverse("solvedmark-list"),
            {"event": self.absolute("event-detail", event.pk), **data},
            format="json",
        )

    def test_mark_created_through_its_api_marks_the_event(self):
        response = self.post_mark(self.own_event)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assert_solved(self.own_event)
        self.assertEqual(
            self.own_event.solved_date, self.own_event.solved_marks.get().created
        )
        data = self.detail(self.analyst_client, self.own_event, network_admin=False)
        self.assertEqual(data["solved_by"], "analyst")
        # And the network admin sees their event as solved
        self.assertIsNotNone(self.detail(self.client, self.own_event)["solved_date"])

    def test_mark_deleted_through_its_api_unmarks_the_event(self):
        """
        The analyst takes away the mark a network admin set, by deleting it.
        """
        self.mark(self.own_event)
        mark = self.own_event.solved_marks.get()

        response = self.analyst_client.delete(
            reverse("solvedmark-detail", kwargs={"pk": mark.pk})
        )

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assert_solved(self.own_event, False)
        entry = self.solved_entry(self.own_event)
        self.assertEqual(entry.actor, self.analyst)
        self.assertEqual(entry.changes_dict["solved_date"][1], "None")
        # The network admin may mark it again
        self.assertEqual(self.mark(self.own_event).status_code, status.HTTP_200_OK)
        self.assert_solved(self.own_event)

    def test_event_stays_solved_while_one_of_its_marks_is_left(self):
        """
        An event is solved since the oldest of its marks: a second one does
        not move the date, and deleting the first one leaves the event solved
        since the one that is left, by whoever set it.
        """
        self.mark(self.own_event)
        self.own_event.refresh_from_db()
        solved_date = self.own_event.solved_date
        first = self.own_event.solved_marks.get()

        second = self.post_mark(self.own_event)

        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.own_event.refresh_from_db()
        self.assertEqual(self.own_event.solved_date, solved_date)
        data = self.detail(self.analyst_client, self.own_event, network_admin=False)
        self.assertEqual(data["solved_by"], "netadmin")

        self.analyst_client.delete(
            reverse("solvedmark-detail", kwargs={"pk": first.pk})
        )

        self.own_event.refresh_from_db()
        mark = self.own_event.solved_marks.get()
        self.assertEqual(self.own_event.solved_date, mark.created)
        self.assertGreater(self.own_event.solved_date, solved_date)
        self.assertIn("solved", self.own_event.tags.names())
        data = self.detail(self.analyst_client, self.own_event, network_admin=False)
        self.assertEqual(data["solved_by"], "analyst")

        self.analyst_client.delete(second.data["url"])

        self.assert_solved(self.own_event, False)

    def test_mark_moved_to_another_event_through_its_api_moves_the_date(self):
        self.mark(self.own_event)
        mark = self.own_event.solved_marks.get()

        response = self.analyst_client.patch(
            reverse("solvedmark-detail", kwargs={"pk": mark.pk}),
            {"event": self.absolute("event-detail", self.own_event_2.pk)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_solved(self.own_event, False)
        self.assert_solved(self.own_event_2)

    def test_mark_edited_through_its_api_keeps_the_date(self):
        self.mark(self.own_event)
        self.own_event.refresh_from_db()
        solved_date = self.own_event.solved_date
        modified = self.own_event.modified
        entries = self.own_event.history.count()
        mark = self.own_event.solved_marks.get()

        response = self.analyst_client.patch(
            reverse("solvedmark-detail", kwargs={"pk": mark.pk}),
            {"contact_info": "by phone"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_solved(self.own_event)
        self.assertEqual(self.own_event.solved_date, solved_date)
        # Nothing was written on the event
        self.assertEqual(self.own_event.modified, modified)
        self.assertEqual(self.own_event.history.count(), entries)

    def test_mark_of_a_merged_event_is_not_created_through_its_api(self):
        child = self.create_event("10.10.1.1")

        response = self.post_mark(child)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("event", response.data)
        self.assert_solved(child, False)

        # Nor moved to it
        self.mark(self.own_event_2)
        mark = self.own_event_2.solved_marks.get()
        response = self.analyst_client.patch(
            reverse("solvedmark-detail", kwargs={"pk": mark.pk}),
            {"event": self.absolute("event-detail", child.pk)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assert_solved(child, False)
        self.assert_solved(self.own_event_2)

    def test_mark_without_an_author_is_refused_through_its_api(self):
        response = self.analyst_client.post(
            reverse("solvedmark-list"),
            {"event": self.absolute("event-detail", self.own_event.pk)},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assert_solved(self.own_event, False)

    def test_api_of_the_marks_is_not_for_a_network_admin(self):
        self.mark(self.own_event)
        mark = self.own_event.solved_marks.get()
        detail = reverse("solvedmark-detail", kwargs={"pk": mark.pk})
        moved = {"event": self.absolute("event-detail", self.own_event_2.pk)}

        self.assertEqual(
            self.client.get(reverse("solvedmark-list")).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(self.client.get(detail).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self.post_mark(self.other_event, self.client).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        for method in (self.client.patch, self.client.put):
            self.assertEqual(
                method(detail, moved, format="json").status_code,
                status.HTTP_403_FORBIDDEN,
            )
        self.assertEqual(
            self.client.delete(detail).status_code, status.HTTP_403_FORBIDDEN
        )
        self.assert_solved(self.own_event)
        self.assert_solved(self.own_event_2, False)
        self.assert_solved(self.other_event, False)

    def test_marks_deleted_with_whoever_set_them_unmark_the_event(self):
        """
        A mark goes with its contact and with its user: the event it leaves
        without marks is not left as solved by nobody.
        """
        self.mark(self.own_event)
        self.mark(self.other_event, self.other_client)
        self.analyst_client.post(self.event_url(self.own_event_2, network_admin=False))

        self.contact.delete()
        self.analyst.delete()
        SolvedMark.objects.filter(event=self.other_event).delete()

        for event in (self.own_event, self.own_event_2, self.other_event):
            self.assert_solved(event, False)

    def test_events_are_deleted_with_their_marks(self):
        """
        An event, alone or with the ones merged into it or with its case,
        takes its marks with it, and nothing is brought in line on the way.
        """
        child = self.create_event("10.10.1.1")
        self.legacy_mark(child, self.user)
        self.client.post(self.case_url(self.own_case))
        self.mark(self.own_event_3)
        pks = [
            e.pk for e in (child, self.own_event, self.own_event_2, self.own_event_3)
        ]
        self.assertEqual(SolvedMark.objects.filter(event__in=pks).count(), 4)

        with mock.patch.object(Event, "sync_solved_mark") as sync:
            self.own_event_3.delete()
            self.own_case.delete()

        sync.assert_not_called()
        self.assertFalse(Event.objects.filter(pk__in=pks).exists())
        self.assertFalse(SolvedMark.objects.filter(event__in=pks).exists())

    def test_mark_of_a_merged_event_left_without_its_date_does_not_mark_it(self):
        """
        A row written without the model on a merged event: editing it brings
        the event in line, and a merged event is not marked.
        """
        child = self.create_event("10.10.1.1")
        mark = self.legacy_mark(child, self.user)
        self.assertIn("solved", child.tags.names())

        response = self.analyst_client.patch(
            reverse("solvedmark-detail", kwargs={"pk": mark.pk}),
            {"contact_info": "by phone"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        child.refresh_from_db()
        self.assertIsNone(child.solved_date)
        self.assertNotIn("solved", child.tags.names())

    def test_event_is_saved_whole_after_its_mark_changed(self):
        """
        The date is written on its own: the event in memory holds it as
        loaded, and a save of it afterwards neither refuses nor undoes it.
        """
        closed = State.objects.get(slug="closed")
        Case.objects.filter(pk=self.own_case.pk).update(state=closed)
        event = Event.objects.get(pk=self.own_event.pk)

        with override_config(BLOCKED_FIELDS_EXCEPTION=False):
            event.mark_as_solved(user=self.user)
            event.save()
            self.assert_solved(self.own_event)

            event.unmark_as_solved()
            event.save()
            self.assert_solved(self.own_event, False)

    def test_event_left_with_the_date_and_no_mark_can_be_unmarked(self):
        self.mark(self.own_event)
        # Deleted without the model, as a raw query would
        SolvedMark.objects.filter(event=self.own_event)._raw_delete(using="default")
        self.own_event.refresh_from_db()
        self.assertIsNotNone(self.own_event.solved_date)

        response = self.client.post(self.event_url(self.own_event, "unmark"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["detail"], "Event no longer marked as solved")
        self.assert_solved(self.own_event, False)

    # Filters

    def test_analyst_filters_by_solved_and_by_recurrences(self):
        self.mark(self.own_event)
        self.mark(self.other_event, self.other_client)
        self.create_event("10.10.1.1")
        url = reverse("event-list")
        top_level = {"parent__isnull": "true"}

        def uuids(**filters):
            results = self.analyst_client.get(url, {**filters, **top_level}).data
            return {e["uuid"] for e in results["results"]}

        self.assertEqual(
            uuids(solved="true"),
            {str(self.own_event.uuid), str(self.other_event.uuid)},
        )
        self.assertEqual(uuids(solved_recurrences="true"), {str(self.own_event.uuid)})
        self.assertEqual(
            uuids(solved_recurrences="false", solved="true"),
            {str(self.other_event.uuid)},
        )
        self.assertNotIn(str(self.own_event.uuid), uuids(solved="false"))

    def test_filter_by_solved(self):
        self.mark(self.own_event)
        url = reverse("networkadminevent-list")

        solved = self.client.get(url, {"solved": "true"}).data["results"]
        unsolved = self.client.get(url, {"solved": "false"}).data["results"]

        self.assertEqual({e["uuid"] for e in solved}, {str(self.own_event.uuid)})
        self.assertEqual(
            {e["uuid"] for e in unsolved},
            {str(self.own_event_2.uuid), str(self.own_event_3.uuid)},
        )

    def test_filter_by_solved_with_recurrences(self):
        self.mark(self.own_event)
        self.mark(self.own_event_2)
        self.create_event("10.10.1.1")
        url = reverse("networkadminevent-list")
        top_level = {"parent__isnull": "true"}

        with_recurrences = self.client.get(
            url, {"solved_recurrences": "true", **top_level}
        ).data["results"]
        without = self.client.get(
            url, {"solved_recurrences": "false", "solved": "true", **top_level}
        ).data["results"]

        self.assertEqual(
            {e["uuid"] for e in with_recurrences}, {str(self.own_event.uuid)}
        )
        self.assertEqual({e["uuid"] for e in without}, {str(self.own_event_2.uuid)})

    # The case: the events the user may mark, and nothing of the case itself

    def case_snapshot(self, case):
        case.refresh_from_db()
        return (case.state, case.solve_date, case.attend_date, case.modified)

    def test_network_admin_marks_the_events_of_their_case(self):
        snapshot = self.case_snapshot(self.own_case)
        mail.outbox = []

        response = self.client.post(self.case_url(self.own_case))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data, {"marked": 2, "already_solved": 0, "skipped": 0}
        )
        self.assert_solved(self.own_event)
        self.assert_solved(self.own_event_2)
        self.assertEqual(self.own_event.solved_marks.get().contact, self.contact)
        # The case is as it was, and nobody was notified
        self.assertEqual(self.case_snapshot(self.own_case), snapshot)
        self.assertEqual(mail.outbox, [])

    def test_marking_a_case_twice_tells_what_was_already_solved(self):
        self.mark(self.own_event)

        response = self.client.post(self.case_url(self.own_case))

        self.assertEqual(
            response.data, {"marked": 1, "already_solved": 1, "skipped": 0}
        )

    def test_shared_case_marks_only_the_events_of_their_networks(self):
        response = self.client.post(self.case_url(self.shared_case))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data, {"marked": 1, "already_solved": 0, "skipped": 1}
        )
        self.assert_solved(self.own_event_3)
        self.assert_solved(self.other_event, False)

        response = self.other_client.post(self.case_url(self.shared_case))

        self.assertEqual(
            response.data, {"marked": 1, "already_solved": 0, "skipped": 1}
        )
        self.assert_solved(self.other_event)
        self.assertEqual(
            self.other_event.solved_marks.get().contact, self.other_contact
        )

    def test_shared_case_tells_only_how_many_events_were_left_out(self):
        """
        A network admin may know that the case holds events that are not
        theirs, and how many: nothing else about them is in the answer.
        """
        foreign = (
            str(self.other_event.uuid),
            "192.168",
            self.other_network.network_entity.name,
            self.other_contact.name,
            self.other_user.username,
        )
        self.mark(self.other_event, self.other_client)

        # Through their API and through the one of the analysts
        for network_admin, action, counted in (
            (True, "mark", {"marked": 1, "already_solved": 0, "skipped": 1}),
            (False, "mark", {"marked": 0, "already_solved": 1, "skipped": 1}),
            (True, "unmark", {"unmarked": 1, "not_solved": 0, "skipped": 1}),
            (False, "unmark", {"unmarked": 0, "not_solved": 1, "skipped": 1}),
        ):
            response = self.client.post(
                self.case_url(self.shared_case, action, network_admin)
            )

            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assertEqual(response.data, counted)
            for value in response.data.values():
                self.assertIs(type(value), int)
            body = response.content.decode()
            for value in foreign:
                self.assertNotIn(value, body)
        # And the event of the other network was not touched
        self.assert_solved(self.other_event)
        self.assertEqual(self.other_event.solved_marks.get().user, self.other_user)

    def test_merged_events_of_a_case_are_neither_counted_nor_skipped(self):
        """
        A merged event that stayed in the case has no mark of its own: the
        case does not count it, so marking every event reaches the total.
        """
        child = self.create_event("10.10.1.1")
        Event.objects.filter(pk=child.pk).update(case=self.own_case)

        response = self.client.post(self.case_url(self.own_case))

        self.assertEqual(
            response.data, {"marked": 2, "already_solved": 0, "skipped": 0}
        )
        self.assert_solved(child, False)
        for client, basename in (
            (self.client, "networkadmincase"),
            (self.analyst_client, "case"),
        ):
            data = client.get(
                reverse(f"{basename}-detail", kwargs={"pk": self.own_case.pk})
            ).data
            self.assertEqual((data["events_solved"], data["events_total"]), (2, 2))

    def test_network_admin_unmarks_the_events_of_their_case(self):
        self.client.post(self.case_url(self.shared_case))
        self.other_client.post(self.case_url(self.shared_case))

        response = self.client.post(self.case_url(self.shared_case, "unmark"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"unmarked": 1, "not_solved": 0, "skipped": 1})
        self.assert_solved(self.own_event_3, False)
        self.assert_solved(self.other_event)

    def test_case_of_another_network_does_not_exist_for_a_network_admin(self):
        """
        Through their API and through the one of the analysts: the answer
        does not tell how many events a case of others holds.
        """
        for network_admin in (True, False):
            for action in ("mark", "unmark"):
                response = self.client.post(
                    self.case_url(self.other_case, action, network_admin)
                )
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assert_solved(self.other_event_2, False)

    def test_analyst_marks_and_unmarks_every_event_of_a_case(self):
        response = self.analyst_client.post(
            self.case_url(self.shared_case, network_admin=False)
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data, {"marked": 2, "already_solved": 0, "skipped": 0}
        )
        self.assert_solved(self.own_event_3)
        self.assert_solved(self.other_event)

        response = self.analyst_client.post(
            self.case_url(self.shared_case, "unmark", network_admin=False)
        )

        self.assertEqual(response.data, {"unmarked": 2, "not_solved": 0, "skipped": 0})
        self.assert_solved(self.own_event_3, False)

    def test_case_marks_need_the_permission(self):
        Group.objects.get(name="Network Admin").permissions.remove(
            Permission.objects.get(codename="can_mark_event_as_solved")
        )

        for action in ("mark", "unmark"):
            response = self.client.post(self.case_url(self.own_case, action))
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            APIClient().post(self.case_url(self.own_case)).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assert_solved(self.own_event, False)

    def test_events_of_a_closed_case_are_marked_too(self):
        closed = State.objects.get(slug="closed")
        Case.objects.filter(pk=self.own_case.pk).update(state=closed)

        response = self.client.post(self.case_url(self.own_case))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["marked"], 2)
        self.own_case.refresh_from_db()
        self.assertEqual(self.own_case.state, closed)

    def test_events_of_a_closed_case_are_unmarked_too(self):
        self.client.post(self.case_url(self.own_case))
        closed = State.objects.get(slug="closed")
        Case.objects.filter(pk=self.own_case.pk).update(state=closed)

        response = self.client.post(self.case_url(self.own_case, "unmark"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["unmarked"], 2)
        self.assert_solved(self.own_event, False)
        self.own_case.refresh_from_db()
        self.assertEqual(self.own_case.state, closed)

    def test_blocked_solved_date_refuses_the_mark_whole(self):
        """
        With the date among the blocked fields of the events, the events of a
        closed case are neither marked nor left half marked.
        """
        closed = State.objects.get(slug="closed")
        self.assertTrue(closed.blocked)
        Case.objects.filter(pk=self.own_case.pk).update(state=closed)

        for exception in (True, False):
            with override_config(
                BLOCKED_FIELDS_EVENT="solved_date", BLOCKED_FIELDS_EXCEPTION=exception
            ):
                for response in (
                    self.mark(self.own_event),
                    self.client.post(self.case_url(self.own_case)),
                ):
                    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                    self.assertIn("solved_date", response.data)
            self.assert_solved(self.own_event, False)
            self.assert_solved(self.own_event_2, False)

    def test_blocked_event_is_unmarked_when_whoever_marked_it_is_deleted(self):
        """
        The blocked date refuses that the mark is deleted, not that it goes
        with its contact: the contact is deleted and the event is not left
        solved by nobody.
        """
        self.mark(self.own_event)
        mark = self.own_event.solved_marks.get()
        closed = State.objects.get(slug="closed")
        Case.objects.filter(pk=self.own_case.pk).update(state=closed)

        with override_config(
            BLOCKED_FIELDS_EVENT="solved_date", BLOCKED_FIELDS_EXCEPTION=True
        ):
            response = self.analyst_client.delete(
                reverse("solvedmark-detail", kwargs={"pk": mark.pk})
            )
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
            self.assert_solved(self.own_event)

            self.contact.delete()

        self.assertFalse(Contact.objects.filter(pk=self.contact.pk).exists())
        self.assert_solved(self.own_event, False)

    def test_case_tells_how_many_of_its_events_are_solved(self):
        """
        A network admin is told about the events of their networks only, an
        analyst about every event of the case, in the detail and in the list.
        """
        self.mark(self.own_event_3)
        self.mark(self.own_event)
        self.mark(self.other_event, self.other_client)

        def counts(client, basename, case):
            detail = client.get(
                reverse(f"{basename}-detail", kwargs={"pk": case.pk})
            ).data
            listed = {
                c["uuid"]: c
                for c in client.get(reverse(f"{basename}-list")).data["results"]
            }[str(case.uuid)]
            self.assertEqual(
                (detail["events_solved"], detail["events_total"]),
                (listed["events_solved"], listed["events_total"]),
            )
            return detail["events_solved"], detail["events_total"]

        self.assertEqual(
            counts(self.client, "networkadmincase", self.shared_case), (1, 1)
        )
        self.assertEqual(counts(self.client, "networkadmincase", self.own_case), (1, 2))
        self.assertEqual(counts(self.analyst_client, "case", self.shared_case), (2, 2))
        self.assertEqual(counts(self.analyst_client, "case", self.other_case), (0, 1))

    # Events marked before the date existed

    @staticmethod
    def legacy_mark(event, user):
        """
        A mark as they were before the date existed: the row and the tag,
        written without going through the model.
        """
        (mark,) = SolvedMark.objects.bulk_create([SolvedMark(event=event, user=user)])
        event.tags.add("solved")
        return mark

    def test_migration_gives_the_date_of_the_mark_to_the_events_already_marked(self):
        migration = import_module("ngen.migrations.0040_event_solved_date")
        first = self.legacy_mark(self.own_event, self.user)
        self.legacy_mark(self.own_event, self.analyst)
        self.mark(self.own_event_2)
        self.own_event_2.refresh_from_db()
        solved_date = self.own_event_2.solved_date

        migration.copy_solved_marks(apps, None)

        self.own_event.refresh_from_db()
        self.own_event_2.refresh_from_db()
        self.own_event_3.refresh_from_db()
        self.assertEqual(self.own_event.solved_date, first.created)
        self.assertEqual(self.own_event_2.solved_date, solved_date)
        self.assertIsNone(self.own_event_3.solved_date)

    def test_merged_event_marked_before_the_date_existed_can_be_unmarked(self):
        """
        A merged event could be marked before: the migration gives it the
        date of its mark, and the mark is not left stuck on it.
        """
        migration = import_module("ngen.migrations.0040_event_solved_date")
        for client, network_admin in (
            (self.client, True),
            (self.analyst_client, False),
        ):
            child = self.create_event("10.10.1.1")
            self.assertEqual(child.parent, self.own_event)
            mark = self.legacy_mark(child, self.user)

            migration.copy_solved_marks(apps, None)

            child.refresh_from_db()
            self.assertEqual(child.solved_date, mark.created)

            response = client.post(self.event_url(child, "unmark", network_admin))

            self.assertEqual(response.status_code, status.HTTP_200_OK)
            self.assert_solved(child, False)
            self.assert_solved(self.own_event, False)

    def test_old_merged_event_that_validation_would_move_can_be_unmarked(self):
        """
        Saving an old event whole fills its initial taxonomy and follows the
        alias its taxonomy became, which a merged event refuses: only the
        date is written, and the change reaches the audit log all the same.
        """
        child = self.create_event("10.10.1.1")
        mark = self.legacy_mark(child, self.user)
        alias = Taxonomy.objects.create(name="Alias of copyright", type="incident")
        Taxonomy.objects.filter(pk=alias.pk).update(alias_of=child.taxonomy)
        Event.objects.filter(pk=child.pk).update(
            solved_date=mark.created, initial_taxonomy_slug="", taxonomy=alias
        )

        response = self.analyst_client.post(
            self.event_url(child, "unmark", network_admin=False)
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_solved(child, False)
        self.assertEqual(child.taxonomy, alias)
        self.assertEqual(child.initial_taxonomy_slug, "")
        entry = self.solved_entry(child)
        self.assertEqual(entry.actor, self.analyst)
        self.assertEqual(set(entry.changes_dict), {"solved_date"})
        self.assertEqual(entry.changes_dict["solved_date"][1], "None")
