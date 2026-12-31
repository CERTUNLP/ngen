"""
The mail ngen sends by itself when somebody works a case does not depend on
what that somebody may do to email messages. Only Administrator holds
permissions on them, and the notifications of the work of an analyst or of an
incident responder go out all the same.
"""

from unittest.mock import patch

from constance.test import override_config
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from ngen.models import (
    CaseTemplate,
    CommunicationChannel,
    Contact,
    EmailMessage,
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

OWN_ADDRESS = "ngen@ngen.test"
EMAIL_MESSAGE_PERMISSIONS = {
    "view_emailmessage",
    "add_emailmessage",
    "change_emailmessage",
    "delete_emailmessage",
    "send_emailmessage",
    "cancel_emailmessage",
}


@override_config(
    EMAIL_HOST="ngen-mail",
    EMAIL_SENDER=OWN_ADDRESS,
    EMAIL_USERNAME="ngen",
    EMAIL_AUTO_SEND=True,
    CASE_REPORT_NEW_CASES=True,
)
class TestSystemMailByRole(APITestCase):
    fixtures = [
        "tests/contact.json",
        "tests/priority.json",
        "tests/tlp.json",
        "tests/user.json",
        "tests/state.json",
        "tests/feed.json",
        "tests/taxonomy.json",
        "tests/case_template.json",
        "tests/network_entity.json",
        "tests/edge.json",
    ]

    @classmethod
    def setUpTestData(cls):
        call_command("loaddata", "group", verbosity=0)
        cls.base_url = "http://testserver"
        cls.priority = Priority.objects.get(slug="high")
        cls.tlp = Tlp.objects.get(slug="green")
        cls.feed = Feed.objects.get(slug="csirtamericas")
        cls.taxonomy = Taxonomy.objects.get(slug="accessible_afp_report")
        cls.reporter = User.objects.get(username="ngen")
        cls.open_state = State.objects.get(slug="open")
        cls.domain = "test.com"
        cls.contact = Contact.objects.get(pk=1)
        cls.network = Network.objects.create(
            domain=cls.domain,
            active=True,
            type="external",
            network_entity=NetworkEntity.objects.get(pk=1),
        )
        cls.network.contacts.set([cls.contact])

    def member_of(self, group_name, *codenames):
        """
        A user of a shipped group, with the permissions given on top of it,
        and the proof that it holds nothing on email messages
        """
        username = group_name.lower().replace(" ", "_")
        user = User.objects.create_user(
            username=username, email=f"{username}@ngen.test", password="Secret1!x"
        )
        user.groups.add(Group.objects.get(name=group_name))
        for codename in codenames:
            user.user_permissions.add(Permission.objects.get(codename=codename))
        user = User.objects.get(pk=user.pk)
        held = {permission.split(".")[1] for permission in user.get_all_permissions()}
        self.assertEqual(held & EMAIL_MESSAGE_PERMISSIONS, set())
        client = APIClient()
        client.force_authenticate(user)
        return client

    def url(self, name, pk):
        return self.base_url + reverse(name, kwargs={"pk": pk})

    def new_event(self):
        return Event.objects.create(
            domain=self.domain,
            priority=self.priority,
            taxonomy=self.taxonomy,
            feed=self.feed,
            tlp=self.tlp,
            reporter=self.reporter,
        )

    def open_a_case(self, client):
        """
        Posts an open case on an event with a contact, and returns the answer
        and the messages ngen wrote and handed over because of it
        """
        event = self.new_event()
        before = set(EmailMessage.objects.values_list("pk", flat=True))
        with patch("ngen.tasks.async_send_email.delay") as delay:
            # the handler hands the message over when the transaction commits
            with self.captureOnCommitCallbacks(execute=True):
                response = client.post(
                    reverse("case-list"),
                    {
                        "priority": self.url("priority-detail", self.priority.pk),
                        "tlp": self.url("tlp-detail", self.tlp.pk),
                        "state": self.url("state-detail", self.open_state.pk),
                        "casetemplate_creator": self.url(
                            "casetemplate-detail", CaseTemplate.objects.get(pk=1).pk
                        ),
                        "events": [self.url("event-detail", event.pk)],
                    },
                )
        written = EmailMessage.objects.exclude(pk__in=before)
        dispatched = {call.args[0] for call in delay.call_args_list}
        return response, written, dispatched

    def assert_notified(self, response, written, dispatched):
        self.assertEqual(response.status_code, 201, response.data)
        # who gets it (the team, the affected) is up to the case and its
        # settings; that something was written and handed over is what counts
        self.assertTrue(written.exists())
        for message in written:
            self.assertTrue(message.recipients)
            self.assertEqual(message.status, EmailMessage.Status.SENDING)
            self.assertFalse(message.is_inbound)
            self.assertEqual(message.senders[0]["email"], OWN_ADDRESS)
        self.assertEqual(dispatched, set(written.values_list("pk", flat=True)))

    def test_the_case_an_analyst_opens_is_notified(self):
        client = self.member_of("Analist")
        self.assert_notified(*self.open_a_case(client))

    def test_the_case_an_administrator_opens_is_notified(self):
        user = User.objects.create_user(
            username="admin2", email="admin2@ngen.test", password="Secret1!x"
        )
        user.groups.add(Group.objects.get(name="Administrator"))
        client = APIClient()
        client.force_authenticate(user)
        self.assert_notified(*self.open_a_case(client))

    def test_the_case_an_incident_responder_opens_is_notified(self):
        # the shipped group only reads cases: with the permission to open
        # them given on top, nothing on email messages is asked for either
        client = self.member_of("Incident Responder", "add_case")
        self.assert_notified(*self.open_a_case(client))

    def test_an_incident_responder_as_shipped_does_not_open_cases(self):
        # what keeps it from sending mail is the case, not the mail
        response, written, dispatched = self.open_a_case(
            self.member_of("Incident Responder")
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(written.exists())
        self.assertEqual(dispatched, set())

    def test_an_analyst_writes_to_the_affected_through_the_channel(self):
        client = self.member_of("Analist")
        channel = CommunicationChannel.create_channel_with_affected(
            channelable=self.new_event(), additional_contacts=["other@example.com"]
        )
        before = set(EmailMessage.objects.values_list("pk", flat=True))
        with patch("ngen.mailer.email_handler.async_send_email.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                response = client.post(
                    reverse("communicationchannel-detail", kwargs={"pk": channel.pk})
                    + "communicate/",
                    {"subject": "About your case", "body": "Hello"},
                    format="json",
                )
        self.assertEqual(response.status_code, 200, response.data)
        (message,) = EmailMessage.objects.exclude(pk__in=before)
        self.assertEqual(message.status, EmailMessage.Status.SENDING)
        self.assertFalse(message.is_inbound)
        recipients = {recipient["email"] for recipient in message.recipients}
        self.assertIn(self.contact.username, recipients)
        delay.assert_called_once_with(message.pk)
        # and the queue itself stays closed to the analyst
        self.assertEqual(client.get("/api/emailmessage/").status_code, 403)
        self.assertEqual(
            client.post(f"/api/emailmessage/{message.pk}/cancel/").status_code, 403
        )
