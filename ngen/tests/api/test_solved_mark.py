from importlib import import_module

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

        cls.contact, cls.network = cls.create_network(
            "10.10.0.0/16", "Own entity", cls.user
        )
        cls.other_contact, cls.other_network = cls.create_network(
            "192.168.0.0/16", "Other entity", cls.other_user
        )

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

        for client in (self.client, self.analyst_client):
            for action in ("mark", "unmark"):
                response = client.post(self.event_url(self.own_event, action))
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_solved(self.own_event, False)

    def test_anonymous_cannot_mark(self):
        response = APIClient().post(self.event_url(self.own_event))

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assert_solved(self.own_event, False)

    def test_mark_only_answers_post(self):
        for action in ("mark", "unmark"):
            response = self.client.get(self.event_url(self.own_event, action))
            self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_mark_is_audited_to_whoever_marked(self):
        self.mark(self.own_event)

        entry = self.own_event.history.latest()
        self.assertEqual(entry.actor, self.user)
        self.assertIn("solved_date", entry.changes_dict)

        self.analyst_client.post(
            self.event_url(self.own_event, "unmark", network_admin=False)
        )

        entry = self.own_event.history.latest()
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

    def test_merged_event_is_neither_marked_nor_unmarked_on_its_own(self):
        child = self.create_event("10.10.1.1")

        for action in ("mark", "unmark"):
            response = self.client.post(self.event_url(child, action))
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assert_solved(child, False)
        self.assert_solved(self.own_event, False)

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

    # Filters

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

    def test_migration_gives_the_date_of_the_mark_to_the_events_already_marked(self):
        migration = import_module("ngen.migrations.0040_event_solved_date")
        first = SolvedMark.objects.create(event=self.own_event, user=self.user)
        SolvedMark.objects.create(event=self.own_event, user=self.analyst)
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
