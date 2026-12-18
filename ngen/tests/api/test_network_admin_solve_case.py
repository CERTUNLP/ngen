from constance.test import override_config
from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from ngen.models import (
    Case,
    Contact,
    Edge,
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


class NetworkAdminSolveCaseTestCase(APITestCase):
    """
    A network admin (a user who is a contact of some networks) may move the
    cases of those networks to a solved state through
    `/api/networkadmin/case/<pk>/solve/`, and only those.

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
    def setUpTestData(cls):
        cls.admin = User.objects.get(username="ngen")
        cls.group = Group.objects.get(name="Network Admin")

        cls.user = cls.create_network_admin("netadmin")
        cls.other_user = cls.create_network_admin("othernetadmin")

        cls.network = cls.create_network("10.10.0.0/16", "Own entity", cls.user)
        cls.other_network = cls.create_network(
            "192.168.0.0/16", "Other entity", cls.other_user
        )

        cls.own_events = [cls.create_event(f"10.10.1.{i}") for i in range(1, 7)]
        cls.other_events = [cls.create_event(f"192.168.1.{i}") for i in range(1, 3)]

        cls.initial = State.objects.get(slug="initial")
        cls.staging = State.objects.get(slug="staging")
        cls.open = State.objects.get(slug="open")
        cls.closed = State.objects.get(slug="closed")

        cls.own_case = cls.create_case("own", cls.open, cls.own_events[:2])
        cls.own_staging_case = cls.create_case(
            "own staging", cls.staging, [cls.own_events[2]]
        )
        cls.own_initial_case = cls.create_case(
            "own initial", cls.initial, [cls.own_events[3]]
        )
        cls.own_closed_case = cls.create_case(
            "own closed", cls.closed, [cls.own_events[4]]
        )
        cls.shared_case = cls.create_case(
            "shared", cls.open, [cls.own_events[5], cls.other_events[0]]
        )
        cls.other_case = cls.create_case("other", cls.open, [cls.other_events[1]])

    @classmethod
    def create_network_admin(cls, username):
        user = User.objects.create_user(
            username=username, email=f"{username}@ngen.test", password=username
        )
        user.groups.add(cls.group)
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
        return network

    @classmethod
    def create_event(cls, address):
        event = Event.objects.create(
            cidr=address,
            taxonomy=Taxonomy.objects.get(slug="copyright"),
            feed=Feed.objects.get(slug="csirtamericas"),
            tlp=Tlp.objects.get(slug="green"),
            priority=Priority.objects.get(slug="high"),
            reporter=cls.admin,
            date=timezone.now(),
            avoid_auto_merge=True,
        )
        event.refresh_from_db()
        return event

    @classmethod
    def create_case(cls, name, state, events):
        case = Case.objects.create(
            name=name,
            state=state,
            priority=Priority.objects.get(slug="high"),
            tlp=Tlp.objects.get(slug="green"),
            date=timezone.now(),
        )
        case.events.add(*events)
        return case

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    @staticmethod
    def solve_url(case):
        return reverse("networkadmincase-solve", kwargs={"pk": case.pk})

    def assert_state(self, case, state):
        case.refresh_from_db()
        self.assertEqual(case.state, state)

    def test_fixture_networks_hold_the_events(self):
        """
        The scenario the rest of the tests stand on: each event landed in the
        network of its address.
        """
        for event in self.own_events:
            self.assertEqual(event.network, self.network)
        for event in self.other_events:
            self.assertEqual(event.network, self.other_network)

    def test_network_admin_group_may_solve_and_not_change(self):
        """
        The shipped Network Admin group grants the permission to solve, and
        not the one to edit a case.
        """
        self.assertTrue(self.user.has_perm("ngen.solve_case_network_admin"))
        self.assertFalse(self.user.has_perm("ngen.change_case_network_admin"))
        self.assertFalse(self.user.has_perm("ngen.change_case"))

    def test_solves_own_open_case(self):
        response = self.client.post(self.solve_url(self.own_case))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["detail"], "Case solved")
        self.assert_state(self.own_case, self.closed)
        self.assertIsNotNone(self.own_case.solve_date)

    def test_solves_own_staging_case(self):
        response = self.client.post(self.solve_url(self.own_staging_case))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_state(self.own_staging_case, self.closed)

    def test_solved_case_is_told_solved(self):
        """
        The case of a network admin says whether it is solved, before and
        after solving it.
        """
        detail = reverse("networkadmincase-detail", kwargs={"pk": self.own_case.pk})

        self.assertIs(self.client.get(detail).data["solved"], False)
        self.client.post(self.solve_url(self.own_case))
        self.assertIs(self.client.get(detail).data["solved"], True)

    def test_solve_is_audited_to_the_network_admin(self):
        self.client.post(self.solve_url(self.own_case))

        entry = self.own_case.history.latest()
        self.assertEqual(entry.actor, self.user)
        self.assertIn("state", entry.changes_dict)

    def test_cannot_solve_case_of_another_network(self):
        response = self.client.post(self.solve_url(self.other_case))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assert_state(self.other_case, self.open)

    def test_other_network_admin_cannot_solve_own_case(self):
        self.client.force_authenticate(user=self.other_user)

        response = self.client.post(self.solve_url(self.own_case))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assert_state(self.own_case, self.open)

    def test_cannot_solve_case_shared_with_another_network(self):
        """
        A case that also holds events of a network the user is not a contact
        of is visible to them, but it is not theirs to solve. Neither admin
        of a shared case may solve it.
        """
        for user in (self.user, self.other_user):
            self.client.force_authenticate(user=user)

            response = self.client.post(self.solve_url(self.shared_case))

            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
            self.assert_state(self.shared_case, self.open)

    def test_cannot_solve_case_with_an_event_without_network(self):
        orphan = self.create_event("10.10.2.1")
        # update() so no hook assigns it a network again
        Event.objects.filter(pk=orphan.pk).update(network=None, case=self.own_case)

        response = self.client.post(self.solve_url(self.own_case))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_state(self.own_case, self.open)

    def test_contact_of_every_network_of_the_case_solves_it(self):
        self.other_network.contacts.add(self.network.contacts.get())

        response = self.client.post(self.solve_url(self.shared_case))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_state(self.shared_case, self.closed)

    def test_cannot_solve_without_the_permission(self):
        """
        Being a contact of the network is not enough: reading the case as a
        network admin does not grant solving it.
        """
        viewer = User.objects.create_user(
            username="viewer", email="viewer@ngen.test", password="viewer"
        )
        viewer.user_permissions.add(
            Permission.objects.get(codename="view_case_network_admin")
        )
        self.network.contacts.get().users.add(viewer)
        self.client.force_authenticate(user=viewer)
        detail = reverse("networkadmincase-detail", kwargs={"pk": self.own_case.pk})
        self.assertEqual(self.client.get(detail).status_code, status.HTTP_200_OK)

        response = self.client.post(self.solve_url(self.own_case))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assert_state(self.own_case, self.open)

    def test_anonymous_cannot_solve(self):
        response = APIClient().post(self.solve_url(self.own_case))

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assert_state(self.own_case, self.open)

    def test_already_solved_case_is_left_as_it_is(self):
        solve_date = Case.objects.get(pk=self.own_closed_case.pk).solve_date

        response = self.client.post(self.solve_url(self.own_closed_case))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["detail"], "Case already solved")
        self.assert_state(self.own_closed_case, self.closed)
        self.assertEqual(self.own_closed_case.solve_date, solve_date)

    def test_cannot_solve_from_a_state_without_a_solved_transition(self):
        """
        The workflow rules: Initial has no transition to a solved state.
        """
        response = self.client.post(self.solve_url(self.own_initial_case))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assert_state(self.own_initial_case, self.initial)

    def test_inactive_solved_state_is_not_a_target(self):
        State.objects.filter(pk=self.closed.pk).update(active=False)

        response = self.client.post(self.solve_url(self.own_case))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assert_state(self.own_case, self.open)

    def test_blocked_case_keeps_its_state_when_the_state_is_a_blocked_field(self):
        """
        A case held in a blocked state whose state is among the blocked
        fields is not edited by an analyst either.
        """
        held = State.objects.create(name="Held", blocked=True)
        Edge.objects.create(parent=held, child=self.closed, discr="held to closed")
        Case.objects.filter(pk=self.own_case.pk).update(state=held)

        with override_config(BLOCKED_FIELDS_CASE="state"):
            response = self.client.post(self.solve_url(self.own_case))
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assert_state(self.own_case, held)

        with override_config(BLOCKED_FIELDS_CASE="name"):
            response = self.client.post(self.solve_url(self.own_case))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assert_state(self.own_case, self.closed)

    def test_solve_only_answers_post(self):
        response = self.client.get(self.solve_url(self.own_case))

        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_solve_permission_does_not_open_the_edition_of_the_case(self):
        """
        Solving is the only write: the state, or anything else, cannot be
        changed through the case itself.
        """
        detail = reverse("networkadmincase-detail", kwargs={"pk": self.own_case.pk})

        response = self.client.patch(
            detail, {"state": self.staging.slug, "name": "renamed"}, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.own_case.refresh_from_db()
        self.assertEqual(self.own_case.state, self.open)
        self.assertEqual(self.own_case.name, "own")
