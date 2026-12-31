"""
The email queue asks for one permission per thing done to a message: putting
mail on the wire, resending and retrying ask for send_emailmessage, and taking
a message off the queue, whether it waits or is on its way, for
cancel_emailmessage. Queueing (add) or editing (change) a message opens none
of them.

The queue is a panel to debug ngen, for an administrator: of the shipped
groups only Administrator holds anything on email messages.

The messages are records of the mail system: the resource is read only, and
a message ngen received is never sent, whoever asks.
"""

import json
import os
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from constance.test import override_config
from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import RequestFactory, TestCase
from rest_framework.test import APIClient, APITestCase

from ngen.mailer.email_client import EmailClient
from ngen.mailer.email_handler import EmailHandler
from ngen.models import EmailMessage, User
from ngen.permissions import ActionPermission
from ngen.tasks import async_send_email

FIXTURES = ["tests/priority.json", "tests/user.json"]

# The address ngen sends from
OWN_ADDRESS = "ngen@ngen.test"

# Every permission there is on an email message: the ones of the model and
# the ones of the queue
MODEL_PERMISSIONS = {
    "view_emailmessage",
    "add_emailmessage",
    "change_emailmessage",
    "delete_emailmessage",
}
QUEUE_PERMISSIONS = {"send_emailmessage", "cancel_emailmessage"}
EVERY_PERMISSION = MODEL_PERMISSIONS | QUEUE_PERMISSIONS

NEW_MESSAGE = {
    "recipients": [{"name": "to", "email": "to@ngen.test"}],
    "subject": "Hi",
    "body": "There",
}

# action: (status of the message it acts on, url, what it asks for, answer)
ACTIONS = {
    "send": ("pending", "{pk}/send/", {"send_emailmessage"}, 200),
    "send_all_pending": ("pending", "send_all_pending/", {"send_emailmessage"}, 200),
    "resend": ("sent", "{pk}/resend/", {"send_emailmessage"}, 201),
    "retry": ("failed", "{pk}/retry/", {"send_emailmessage"}, 201),
    "send_email": (
        "sent",
        "send_email/",
        {"add_emailmessage", "send_emailmessage"},
        200,
    ),
    "cancel": ("sending", "{pk}/cancel/", {"cancel_emailmessage"}, 200),
}

# The only shipped group that sees and works the queue
QUEUE_GROUPS = {"Administrator"}

# What the shipped groups held on email messages before the queue got
# permissions of its own (ngen/fixtures/group.json on develop)
BEFORE_THE_SPLIT = {
    "Administrator": MODEL_PERMISSIONS,
    "Analist": MODEL_PERMISSIONS,
    "Incident Responder": MODEL_PERMISSIONS - {"add_emailmessage"},
    "Network Admin": {"view_emailmessage"},
}


def user_with(username, *codenames, groups=()):
    user = User.objects.create_user(
        username=username, email=f"{username}@ngen.test", password="Secret1!x"
    )
    for codename in codenames:
        user.user_permissions.add(Permission.objects.get(codename=codename))
    user.groups.add(*groups)
    return user


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def make_email(**kwargs):
    message_id = EmailMessage.generate_message_id(domain="ngen.test")
    defaults = {
        "root_message_id": message_id,
        "message_id": message_id,
        "senders": [{"name": "ngen", "email": OWN_ADDRESS}],
        "recipients": [{"name": "to", "email": "to@ngen.test"}],
        "subject": "Test",
        "body": "Body",
        "status": "pending",
    }
    defaults.update(kwargs)
    return EmailMessage.objects.create(**defaults)


def make_received_email(**kwargs):
    """
    A message as retrieve_emails stores it: marked as received, already sent
    """
    kwargs.setdefault("is_inbound", True)
    kwargs.setdefault("status", "sent")
    kwargs.setdefault("senders", [{"name": "Victim", "email": "victim@other.test"}])
    kwargs.setdefault("recipients", [{"name": "ngen", "email": OWN_ADDRESS}])
    return make_email(**kwargs)


def call_action(client, action):
    """
    Posts the action on a message of its own, in the status the action works
    on, with nothing leaving for real. Returns the status code and whether
    anything was handed over to be sent.
    """
    status, url, _, _ = ACTIONS[action]
    message = make_email(status=status)
    url = "/api/emailmessage/" + url.format(pk=message.pk)
    if action == "send_email":
        # the only one that goes through the handler instead of the task
        with patch("ngen.views.email_message.EmailHandler.send_email") as compose:
            compose.return_value = message
            response = client.post(url, NEW_MESSAGE, format="json")
        return response.status_code, compose.called
    with patch("ngen.views.email_message.async_send_email.delay") as delay:
        response = client.post(url, {}, format="json")
    return response.status_code, delay.called


class TestEmailActionsPermissions(APITestCase):
    fixtures = FIXTURES

    def test_each_action_opens_with_its_own_permission_and_nothing_else(self):
        for action, (_, _, required, answer) in ACTIONS.items():
            with self.subTest(action=action, holding="its own"):
                user = user_with(f"{action}_own", *required)
                code, handed_over = call_action(client_for(user), action)
                self.assertEqual(code, answer)
                # the actions that send do send, the ones that remove do not
                self.assertEqual(handed_over, "send_emailmessage" in required)

    def test_each_action_is_refused_without_its_own_permission(self):
        # holding every other permission there is on a message does not help
        for action, (_, _, required, _) in ACTIONS.items():
            for missing in required:
                with self.subTest(action=action, missing=missing):
                    user = user_with(
                        f"{action}_no_{missing}", *(EVERY_PERMISSION - {missing})
                    )
                    before = EmailMessage.objects.count()
                    code, handed_over = call_action(client_for(user), action)
                    self.assertEqual(code, 403)
                    self.assertFalse(handed_over)
                    # only the message the action was tried on, untouched
                    self.assertEqual(EmailMessage.objects.count(), before + 1)
                    message = EmailMessage.objects.latest("id")
                    self.assertEqual(message.status, ACTIONS[action][0])

    def test_a_user_without_permissions_is_refused_every_action(self):
        client = client_for(user_with("nobody"))
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(call_action(client, action), (403, False))

    def test_queueing_or_editing_mail_opens_no_action(self):
        client = client_for(user_with("writer", *MODEL_PERMISSIONS))
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(call_action(client, action), (403, False))

    def test_nothing_writes_a_message_through_the_resource(self):
        # not even holding every permission there is on a message
        client = client_for(user_with("writer", *EVERY_PERMISSION))
        message = make_email()
        url = f"/api/emailmessage/{message.pk}/"
        whole = dict(client.get(url).data)
        whole.update(subject="Edited", status="cancelled", last_error="Edited")
        before = EmailMessage.objects.count()
        with patch("ngen.tasks.async_send_email.delay") as delay:
            for method, target in (
                ("post", "/api/emailmessage/"),
                ("patch", url),
                ("put", url),
                ("delete", url),
            ):
                with self.subTest(method=method):
                    response = getattr(client, method)(target, whole, format="json")
                    self.assertEqual(response.status_code, 405)
        delay.assert_not_called()
        self.assertEqual(EmailMessage.objects.count(), before)
        message.refresh_from_db()
        self.assertEqual(message.subject, "Test")
        self.assertEqual(message.status, "pending")
        self.assertIsNone(message.last_error)

    def test_writing_a_message_is_refused_before_it_is_ruled_out(self):
        # without the permission of the model the answer is still a refusal
        client = client_for(user_with("reader", "view_emailmessage"))
        message = make_email()
        url = f"/api/emailmessage/{message.pk}/"
        self.assertEqual(client.post("/api/emailmessage/", {}).status_code, 403)
        self.assertEqual(client.patch(url, {}).status_code, 403)
        self.assertEqual(client.delete(url).status_code, 403)
        self.assertTrue(EmailMessage.objects.filter(pk=message.pk).exists())

    def test_the_resource_offers_reading_and_the_actions_only(self):
        client = client_for(user_with("every", *EVERY_PERMISSION))
        message = make_email()
        for url in ("/api/emailmessage/", f"/api/emailmessage/{message.pk}/"):
            with self.subTest(url=url):
                allowed = client.options(url)["Allow"].split(",")
                self.assertEqual(
                    {method.strip() for method in allowed}, {"GET", "HEAD", "OPTIONS"}
                )

    def test_a_received_message_is_never_sent(self):
        client = client_for(user_with("every", *EVERY_PERMISSION))
        for status, url in (
            ("sent", "{pk}/resend/"),
            ("cancelled", "{pk}/resend/"),
            ("pending", "{pk}/send/"),
            ("cancelled", "{pk}/send/"),
            ("failed", "{pk}/retry/"),
        ):
            received = make_received_email(status=status)
            before = EmailMessage.objects.count()
            with self.subTest(status=status, url=url), patch(
                "ngen.views.email_message.async_send_email.delay"
            ) as delay:
                response = client.post(
                    "/api/emailmessage/" + url.format(pk=received.pk)
                )
                self.assertEqual(response.status_code, 400, response.data)
                self.assertEqual(
                    response.data["error"], "A received email cannot be sent"
                )
                delay.assert_not_called()
                self.assertEqual(EmailMessage.objects.count(), before)
                received.refresh_from_db()
                self.assertEqual(received.status, status)
                self.assertFalse(received.retried)

    def test_sending_all_pending_leaves_a_received_message_alone(self):
        client = client_for(user_with("sender", "send_emailmessage"))
        own = make_email()
        received = make_received_email(status="pending")
        with patch("ngen.views.email_message.async_send_email.delay") as delay:
            response = client.post("/api/emailmessage/send_all_pending/")
        self.assertEqual(response.data["count"], 1)
        delay.assert_called_once_with(own.pk)
        received.refresh_from_db()
        self.assertEqual(received.status, "pending")

    def test_a_reply_written_from_the_address_of_ngen_is_still_received(self):
        # somebody of the team answering by hand from the shared mailbox
        client = client_for(user_with("sender", "send_emailmessage"))
        reply = make_received_email(senders=[{"name": "ngen", "email": OWN_ADDRESS}])
        with patch("ngen.views.email_message.async_send_email.delay") as delay:
            response = client.post(f"/api/emailmessage/{reply.pk}/resend/")
        self.assertEqual(response.status_code, 400, response.data)
        delay.assert_not_called()

    @override_config(
        EMAIL_HOST="ngen-mail", EMAIL_SENDER=OWN_ADDRESS, EMAIL_USERNAME="ngen"
    )
    def test_what_ngen_writes_is_not_received_and_neither_are_its_copies(self):
        client = client_for(user_with("sender", "send_emailmessage"))
        with patch("ngen.mailer.email_handler.async_send_email.delay"):
            written = EmailHandler().send_email(
                recipients=[{"name": "to", "email": "to@other.test"}],
                subject="Hi",
                body="There",
            )
        self.assertFalse(written.is_inbound)
        EmailMessage.objects.filter(pk=written.pk).update(status="sent")
        with patch("ngen.views.email_message.async_send_email.delay") as delay:
            response = client.post(f"/api/emailmessage/{written.pk}/resend/")
            self.assertEqual(response.status_code, 201, response.data)
            copy = EmailMessage.objects.get(pk=response.data["id"])
            self.assertFalse(copy.is_inbound)
            # and the copy can be sent again once it is out
            EmailMessage.objects.filter(pk=copy.pk).update(status="sent")
            response = client.post(f"/api/emailmessage/{copy.pk}/resend/")
            self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(delay.call_count, 2)

    def test_what_ngen_fetches_is_marked_as_received(self):
        client = EmailClient.__new__(EmailClient)  # without connecting
        fetched = SimpleNamespace(
            message_id="<in@other.test>",
            subject="Re: Case",
            parsed_date=None,
            # even when it claims to come from the address of ngen
            sent_from=[{"name": "ngen", "email": OWN_ADDRESS}],
            sent_to=[{"name": "ngen", "email": OWN_ADDRESS}],
            body={"plain": ["hello"], "html": []},
            attachments=[],
            raw_email="Message-ID: <in@other.test>\r\nSubject: Re: Case\r\n\r\nhello",
        )
        self.assertTrue(client.map_email(fetched).is_inbound)
        unreadable = client.build_error_message(fetched, ValueError("boom"))
        self.assertTrue(unreadable.is_inbound)

    def test_the_api_tells_received_messages_apart(self):
        client = client_for(user_with("reader", "view_emailmessage"))
        own, received = make_email(), make_received_email()
        self.assertFalse(client.get(f"/api/emailmessage/{own.pk}/").data["is_inbound"])
        self.assertTrue(
            client.get(f"/api/emailmessage/{received.pk}/").data["is_inbound"]
        )

    def test_a_sent_message_is_resent_once_it_is_not_on_its_way(self):
        client = client_for(user_with("sender", "send_emailmessage"))
        answers = {
            "sent": 201,
            "cancelled": 201,
            "pending": 400,
            "sending": 400,
            "retrying": 400,
            # out of retries: it goes through retry, once
            "failed": 400,
        }
        for status, answer in answers.items():
            message = make_email(status=status)
            with self.subTest(status=status), patch(
                "ngen.views.email_message.async_send_email.delay"
            ) as delay:
                response = client.post(f"/api/emailmessage/{message.pk}/resend/")
                self.assertEqual(response.status_code, answer, response.data)
                self.assertEqual(delay.called, answer == 201)
        failed = make_email(status="failed")
        with patch("ngen.views.email_message.async_send_email.delay") as delay:
            for answer in (201, 400):
                response = client.post(f"/api/emailmessage/{failed.pk}/retry/")
                self.assertEqual(response.status_code, answer, response.data)
        delay.assert_called_once()

    def test_sending_all_pending_dispatches_every_pending_message(self):
        client = client_for(user_with("sender", "send_emailmessage"))
        pending = [make_email(message_id=f"<p{i}@ngen.test>") for i in range(3)]
        sent = make_email(status="sent", message_id="<s@ngen.test>")
        with patch("ngen.views.email_message.async_send_email.delay") as delay:
            response = client.post("/api/emailmessage/send_all_pending/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 3)
        self.assertCountEqual(
            [call.args[0] for call in delay.call_args_list], [m.pk for m in pending]
        )
        for message in pending:
            message.refresh_from_db()
            self.assertEqual(message.status, "sending")
        sent.refresh_from_db()
        self.assertEqual(sent.status, "sent")

    def test_cancelling_takes_a_message_off_the_queue_waiting_or_on_its_way(self):
        client = client_for(user_with("remover", "cancel_emailmessage"))
        answers = {
            "pending": 200,
            "sending": 200,
            "retrying": 200,
            "sent": 400,
            "failed": 400,
            "cancelled": 400,
        }
        for status, answer in answers.items():
            message = make_email(status=status)
            with self.subTest(status=status):
                response = client.post(f"/api/emailmessage/{message.pk}/cancel/")
                self.assertEqual(response.status_code, answer, response.data)
                message.refresh_from_db()
                self.assertEqual(
                    message.status, "cancelled" if answer == 200 else status
                )

    def test_cancelling_does_not_write_over_what_the_worker_just_finished(self):
        # the worker ends the message between the request finding it and
        # cancelling it
        client = client_for(user_with("remover", "cancel_emailmessage"))
        message = make_email(status="sending")
        finished = EmailMessage.objects.filter(pk=message.pk)

        def worker_finishes(view):
            finished.update(status="sent")
            return message

        with patch(
            "ngen.views.email_message.EmailMessageViewSet.get_object",
            autospec=True,
            side_effect=worker_finishes,
        ):
            response = client.post(
                f"/api/emailmessage/{message.pk}/cancel/", {"reason": "late"}
            )
        self.assertEqual(response.status_code, 400, response.data)
        message.refresh_from_db()
        self.assertEqual(message.status, "sent")
        self.assertIsNone(message.last_error)

    def test_a_cancelled_message_is_not_sent_by_the_worker(self):
        client = client_for(user_with("remover", "cancel_emailmessage"))
        message = make_email(status="sending")
        client.post(f"/api/emailmessage/{message.pk}/cancel/")
        with patch("ngen.tasks.EmailBackend") as connection:
            result = async_send_email.apply(args=[message.pk]).get()
        self.assertEqual(result["status"], "skipped")
        connection.assert_not_called()

    def test_a_received_message_is_not_sent_by_the_worker_either(self):
        # one dispatched before it was marked as received
        message = make_received_email(status="sending")
        with patch("ngen.tasks.EmailBackend") as connection:
            result = async_send_email.apply(args=[message.pk]).get()
        self.assertEqual(result["status"], "skipped")
        connection.assert_not_called()
        message.refresh_from_db()
        self.assertEqual(message.status, "sending")

    def test_there_is_no_discard_action_or_permission(self):
        # it was the same as cancelling a pending message
        client = client_for(user_with("every", *EVERY_PERMISSION))
        message = make_email()
        response = client.post(f"/api/emailmessage/{message.pk}/discard/")
        self.assertEqual(response.status_code, 404)
        message.refresh_from_db()
        self.assertEqual(message.status, "pending")
        self.assertFalse(
            Permission.objects.filter(codename="discard_emailmessage").exists()
        )

    def test_head_asks_for_what_get_asks_for(self):
        # it runs the same handler: unasked, it would tell whoever may not
        # read the queue which messages exist and how big they are
        message = make_email()
        urls = (
            "/api/emailmessage/",
            f"/api/emailmessage/{message.pk}/",
            "/api/emailmessage/stats/",
            f"/api/emailmessage/{message.pk}/body/",
            f"/api/emailmessage/{message.pk}/failmsg/",
            "/api/emailmessage/999999/",
        )
        nobody = client_for(user_with("nobody"))
        worker = client_for(user_with("worker", *QUEUE_PERMISSIONS))
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(nobody.head(url).status_code, 403)
                self.assertEqual(worker.head(url).status_code, 403)
        viewer = client_for(user_with("viewer", "view_emailmessage"))
        for url in urls[:-1]:
            with self.subTest(url=url):
                self.assertEqual(viewer.head(url).status_code, 200)
        self.assertEqual(viewer.head(urls[-1]).status_code, 404)

    def test_head_asks_for_what_get_asks_for_where_the_minified_one_is_enough(self):
        url = "/api/administration/tlp/"
        nobody = client_for(user_with("nobody"))
        self.assertEqual(nobody.get(url).status_code, 403)
        self.assertEqual(nobody.head(url).status_code, 403)
        for codename in ("view_tlp", "view_minified_tlp"):
            with self.subTest(codename=codename):
                reader = client_for(user_with(f"reader_{codename}", codename))
                self.assertEqual(reader.get(url).status_code, 200)
                self.assertEqual(reader.head(url).status_code, 200)

    def test_reading_the_queue_still_needs_the_view_permission_only(self):
        message = make_email()
        viewer = client_for(user_with("viewer", "view_emailmessage"))
        for url in (
            "/api/emailmessage/",
            f"/api/emailmessage/{message.pk}/",
            "/api/emailmessage/stats/",
            f"/api/emailmessage/{message.pk}/body/",
            f"/api/emailmessage/{message.pk}/failmsg/",
        ):
            self.assertEqual(viewer.get(url).status_code, 200, url)
        nobody = client_for(user_with("nobody"))
        self.assertEqual(nobody.get("/api/emailmessage/stats/").status_code, 403)
        # the permissions of the queue do not open the reads either
        worker = client_for(user_with("worker", *QUEUE_PERMISSIONS))
        self.assertEqual(worker.get("/api/emailmessage/").status_code, 403)


class TestShippedGroupsOnTheQueue(APITestCase):
    """
    What each group of ngen/fixtures/group.json may do to the queue:
    Administrator everything, the others nothing, not even reading it.
    """

    fixtures = FIXTURES

    @classmethod
    def setUpTestData(cls):
        call_command("loaddata", "group", verbosity=0)

    def test_the_fixture_has_the_groups_this_test_knows(self):
        names = set(Group.objects.values_list("name", flat=True))
        self.assertEqual(names, set(BEFORE_THE_SPLIT))
        self.assertTrue(QUEUE_GROUPS < names)
        # and the migration knows every one it has to bring in line
        panel = import_module("ngen.migrations.0046_email_panel_administrator_only")
        self.assertEqual(set(panel.SHIPPED_GROUPS), names - QUEUE_GROUPS)

    def test_syncgroups_gives_nothing_on_messages_back_to_the_other_groups(self):
        for arguments in ([], ["--prune"]):
            call_command("syncgroups", *arguments, stdout=StringIO())
            for group in Group.objects.all():
                with self.subTest(group=group.name, arguments=arguments):
                    held = set(
                        group.permissions.filter(
                            codename__in=EVERY_PERMISSION
                        ).values_list("codename", flat=True)
                    )
                    self.assertEqual(
                        held, EVERY_PERMISSION if group.name in QUEUE_GROUPS else set()
                    )

    def test_every_action_for_every_group(self):
        for group in Group.objects.all():
            client = client_for(user_with(f"member_{group.pk}", groups=[group]))
            allowed = group.name in QUEUE_GROUPS
            for action, (_, _, _, answer) in ACTIONS.items():
                with self.subTest(group=group.name, action=action):
                    code, handed_over = call_action(client, action)
                    self.assertEqual(code, answer if allowed else 403)
                    if not allowed:
                        self.assertFalse(handed_over)

    def test_reading_the_queue_for_every_group(self):
        message = make_email()
        for group in Group.objects.all():
            client = client_for(user_with(f"reader_{group.pk}", groups=[group]))
            answer = 200 if group.name in QUEUE_GROUPS else 403
            for url in (
                "/api/emailmessage/",
                f"/api/emailmessage/{message.pk}/",
                "/api/emailmessage/stats/",
                f"/api/emailmessage/{message.pk}/body/",
                f"/api/emailmessage/{message.pk}/failmsg/",
            ):
                with self.subTest(group=group.name, url=url):
                    self.assertEqual(client.get(url).status_code, answer)
                    self.assertEqual(client.head(url).status_code, answer)

    def test_no_group_writes_a_message_through_the_resource(self):
        for group in Group.objects.all():
            client = client_for(user_with(f"editor_{group.pk}", groups=[group]))
            answer = 405 if group.name in QUEUE_GROUPS else 403
            message = make_email()
            url = f"/api/emailmessage/{message.pk}/"
            with self.subTest(group=group.name):
                response = client.patch(url, {"subject": "Edited"}, format="json")
                self.assertEqual(response.status_code, answer)
                self.assertEqual(client.delete(url).status_code, answer)
                message.refresh_from_db()
                self.assertEqual(message.subject, "Test")

    def test_only_administrator_holds_anything_on_messages_in_the_fixture(self):
        # read from the file, as syncgroups does on a running installation
        path = os.path.join(apps.get_app_config("ngen").path, "fixtures", "group.json")
        with open(path, encoding="utf-8") as fixture:
            groups = {
                g["fields"]["name"]: {p[0] for p in g["fields"]["permissions"]}
                for g in json.load(fixture)
            }
        for name, codenames in groups.items():
            with self.subTest(group=name):
                self.assertEqual(
                    codenames & EVERY_PERMISSION,
                    EVERY_PERMISSION if name in QUEUE_GROUPS else set(),
                )


class TestQueuePermissionsMigrations(TestCase):
    """
    Until the split, add_emailmessage was what let a group or a user send,
    discard and cancel: 0042 and 0045 grant the two new permissions to whoever
    holds it. 0046 then leaves the shipped groups other than Administrator
    with nothing on email messages, and the groups made by hand and the
    permissions a user holds directly as they are.
    """

    fixtures = FIXTURES

    @staticmethod
    def migrate():
        send = import_module("ngen.migrations.0042_send_emailmessage_permission")
        send.grant_send_to_queuers(apps, None)
        rest = import_module("ngen.migrations.0045_email_cancel_permission")
        rest.grant_to_queuers(apps, None)
        panel = import_module("ngen.migrations.0046_email_panel_administrator_only")
        panel.keep_the_email_panel_for_administrators(apps, None)

    @staticmethod
    def group_with(name, *codenames):
        group = Group.objects.create(name=name)
        for codename in codenames:
            group.permissions.add(Permission.objects.get(codename=codename))
        return group

    @staticmethod
    def message_permissions(holder):
        if isinstance(holder, Group):
            permissions = holder.permissions
        else:
            permissions = holder.user_permissions
        return set(
            permissions.filter(codename__in=EVERY_PERMISSION).values_list(
                "codename", flat=True
            )
        )

    def queue_permissions(self, holder):
        return self.message_permissions(holder) & QUEUE_PERMISSIONS

    def test_whoever_queues_is_granted_every_queue_permission(self):
        group = self.group_with("queuer", "view_emailmessage", "add_emailmessage")
        user = user_with("own_queuer", "add_emailmessage")
        self.migrate()
        self.assertEqual(self.queue_permissions(group), QUEUE_PERMISSIONS)
        self.assertEqual(self.queue_permissions(user), QUEUE_PERMISSIONS)

    def test_whoever_does_not_queue_is_granted_nothing(self):
        # editing or deleting a message never opened the POST actions
        group = self.group_with(
            "editor", "view_emailmessage", "change_emailmessage", "delete_emailmessage"
        )
        user = user_with("own_editor", "view_emailmessage", "change_emailmessage")
        self.migrate()
        self.assertEqual(self.queue_permissions(group), set())
        self.assertEqual(self.queue_permissions(user), set())

    def test_a_member_of_a_granted_group_is_not_granted_directly(self):
        group = self.group_with("queuer", "add_emailmessage")
        member = user_with("member", groups=[group])
        self.migrate()
        self.assertEqual(self.queue_permissions(member), set())
        self.assertTrue(
            User.objects.get(pk=member.pk).has_perms(
                [f"ngen.{codename}" for codename in QUEUE_PERMISSIONS]
            )
        )

    def test_the_shipped_groups_of_an_installation_from_before_the_split(self):
        for name, codenames in BEFORE_THE_SPLIT.items():
            self.group_with(name, "view_case", "view_dashboard", *codenames)
        self.migrate()
        for name in BEFORE_THE_SPLIT:
            group = Group.objects.get(name=name)
            with self.subTest(group=name):
                self.assertEqual(
                    self.message_permissions(group),
                    EVERY_PERMISSION if name in QUEUE_GROUPS else set(),
                )
                # nothing else of the group is touched, of a model or custom
                kept = group.permissions.filter(
                    codename__in=("view_case", "view_dashboard")
                )
                self.assertEqual(kept.count(), 2)

    def test_a_group_made_by_hand_keeps_what_it_holds_on_messages(self):
        # even with the very permissions a shipped group loses
        analysts = self.group_with("Analysts of the night shift", *MODEL_PERMISSIONS)
        readers = self.group_with("Queue readers", "view_emailmessage")
        self.migrate()
        self.assertEqual(self.message_permissions(analysts), EVERY_PERMISSION)
        self.assertEqual(self.message_permissions(readers), {"view_emailmessage"})

    def test_what_a_user_holds_directly_is_kept(self):
        # also for a member of a shipped group that loses it
        analist = self.group_with("Analist", *MODEL_PERMISSIONS)
        user = user_with("own", "view_emailmessage", "add_emailmessage")
        user.groups.add(analist)
        self.migrate()
        self.assertEqual(self.message_permissions(analist), set())
        self.assertEqual(
            self.message_permissions(user),
            {"view_emailmessage", "add_emailmessage"} | QUEUE_PERMISSIONS,
        )

    def test_a_shipped_group_that_was_deleted_or_renamed_is_not_missed(self):
        renamed = self.group_with("Analyst", *MODEL_PERMISSIONS)
        self.migrate()
        self.assertFalse(Group.objects.filter(name="Analist").exists())
        self.assertEqual(self.message_permissions(renamed), EVERY_PERMISSION)

    def test_the_permissions_are_created_where_they_do_not_exist_yet(self):
        # a migrate from before the release: the permissions of the model are
        # only created after the last migration ran
        group = self.group_with("queuer", "add_emailmessage")
        Permission.objects.filter(codename__in=QUEUE_PERMISSIONS).delete()
        self.migrate()
        self.assertEqual(self.queue_permissions(group), QUEUE_PERMISSIONS)
        model = apps.get_model("ngen", "CustomPermissionSupport")
        declared = dict(model._meta.permissions)
        for codename in QUEUE_PERMISSIONS:
            permission = Permission.objects.get(codename=codename)
            self.assertEqual(permission.name, declared[codename])
            self.assertEqual(permission.content_type.model, "custompermissionsupport")

    def test_migrating_twice_grants_nothing_twice(self):
        group = self.group_with("queuer", "add_emailmessage")
        user = user_with("own_queuer", "add_emailmessage")
        shipped = self.group_with(
            "Analist", "view_case", "view_dashboard", *MODEL_PERMISSIONS
        )
        self.migrate()
        self.migrate()
        self.assertEqual(shipped.permissions.count(), 2)
        self.assertEqual(self.message_permissions(shipped), set())
        self.assertEqual(group.permissions.count(), 1 + len(QUEUE_PERMISSIONS))
        self.assertEqual(user.user_permissions.count(), 1 + len(QUEUE_PERMISSIONS))
        for codename in QUEUE_PERMISSIONS:
            self.assertEqual(Permission.objects.filter(codename=codename).count(), 1)


class TestReceivedMessagesMigration(TestCase):
    """
    0048 tells the messages already stored apart by their senders, and marks
    one as received only when that can be told for sure.
    """

    fixtures = FIXTURES

    VICTIM = [{"name": "Victim", "email": "victim@other.test"}]
    OWN = [{"name": "ngen", "email": OWN_ADDRESS}]

    @staticmethod
    def migrate():
        migration = import_module("ngen.migrations.0048_mark_received_email_messages")
        migration.mark_received_messages(apps, None)

    def stored(self, senders, status="sent"):
        # as every message was before the field existed
        return make_email(senders=senders, status=status, is_inbound=False)

    def is_inbound(self, message):
        message.refresh_from_db()
        return message.is_inbound

    @override_config(EMAIL_SENDER=OWN_ADDRESS)
    def test_the_sent_messages_ngen_did_not_send_are_marked(self):
        own = self.stored(self.OWN)
        shouting = self.stored([{"name": "ngen", "email": " NGEN@ngen.test "}])
        received = self.stored(self.VICTIM)
        unreadable = self.stored([])  # the record kept for one that was not read
        modified = received.modified
        self.migrate()
        self.assertFalse(self.is_inbound(own))
        self.assertFalse(self.is_inbound(shouting))
        self.assertTrue(self.is_inbound(received))
        self.assertTrue(self.is_inbound(unreadable))
        # marking it is not editing it
        self.assertEqual(received.modified, modified)

    @override_config(EMAIL_SENDER=" NGEN@ngen.test ")
    def test_the_configured_address_is_read_whatever_its_case(self):
        own, received = self.stored(self.OWN), self.stored(self.VICTIM)
        self.migrate()
        self.assertFalse(self.is_inbound(own))
        self.assertTrue(self.is_inbound(received))

    @override_config(EMAIL_SENDER=OWN_ADDRESS)
    def test_only_a_message_stored_as_sent_can_have_been_received(self):
        # one of ngen's own from an address it no longer uses, still to be
        # sent, retried or resent, stays so
        self.stored(self.OWN)
        old = [{"name": "ngen", "email": "old@ngen.test"}]
        waiting = [
            self.stored(old, status=status)
            for status in ("pending", "sending", "retrying", "failed", "cancelled")
        ]
        self.migrate()
        for message in waiting:
            with self.subTest(status=message.status):
                self.assertFalse(self.is_inbound(message))

    @override_config(EMAIL_SENDER=OWN_ADDRESS)
    def test_senders_in_another_shape_are_left_alone(self):
        self.stored(self.OWN)
        odd = [
            self.stored(senders)
            for senders in (5, True, "victim@other.test", {"email": "v@other.test"})
        ]
        odd += [
            self.stored(senders)
            for senders in (
                [{}],
                ["victim@other.test"],
                [{"email": None}],
                [{"email": " "}],
            )
        ]
        received = self.stored(self.VICTIM)
        self.migrate()
        for message in odd:
            with self.subTest(senders=message.senders):
                self.assertFalse(self.is_inbound(message))
        self.assertTrue(self.is_inbound(received))

    def test_an_address_no_stored_message_went_out_from_marks_nothing(self):
        # the one of the example configuration, one that was changed, or one
        # written as "Name <address>": marking by it would mark everything
        for address in (
            "ngen@ngen.yourdomain.com",
            f"ngen <{OWN_ADDRESS}>",
        ):
            with self.subTest(address=address), override_config(EMAIL_SENDER=address):
                own, received = self.stored(self.OWN), self.stored(self.VICTIM)
                self.migrate()
                self.assertFalse(self.is_inbound(own))
                self.assertFalse(self.is_inbound(received))

    def test_without_an_address_nothing_is_marked(self):
        for unset in ("", "  "):
            with self.subTest(unset=unset), override_config(EMAIL_SENDER=unset):
                received = self.stored(self.VICTIM)
                self.migrate()
                self.assertFalse(self.is_inbound(received))

    def test_an_address_that_is_not_configured_reads_as_empty(self):
        migration = import_module("ngen.migrations.0048_mark_received_email_messages")
        for unset in (None, "", "  "):
            with self.subTest(unset=unset), patch(
                "constance.config", SimpleNamespace(EMAIL_SENDER=unset)
            ):
                self.assertEqual(migration.own_address(), "")

    def test_a_settings_store_that_does_not_answer_stops_the_migration(self):
        # leaving everything unmarked would let received mail be resent
        class Down:
            @property
            def EMAIL_SENDER(self):
                raise ConnectionError("down")

        received = self.stored(self.VICTIM)
        with patch("constance.config", Down()), self.assertRaises(ConnectionError):
            self.migrate()
        self.assertFalse(self.is_inbound(received))

    def test_with_nothing_sent_the_settings_store_is_not_asked(self):
        # a new installation migrates before anything else is up
        class Down:
            @property
            def EMAIL_SENDER(self):
                raise ConnectionError("down")

        self.stored(self.VICTIM, status="pending")
        with patch("constance.config", Down()):
            self.migrate()

    @override_config(EMAIL_SENDER=OWN_ADDRESS)
    def test_more_messages_than_a_batch(self):
        migration = import_module("ngen.migrations.0048_mark_received_email_messages")
        received = [self.stored(self.VICTIM) for _ in range(5)]
        own = self.stored(self.OWN)
        with patch.object(migration, "BATCH", 2):
            self.migrate()
        self.assertTrue(all(self.is_inbound(message) for message in received))
        self.assertFalse(self.is_inbound(own))

    @override_config(EMAIL_SENDER=OWN_ADDRESS)
    def test_marking_twice_changes_nothing(self):
        own, received = self.stored(self.OWN), self.stored(self.VICTIM)
        self.migrate()
        self.migrate()
        self.assertFalse(self.is_inbound(own))
        self.assertTrue(self.is_inbound(received))


class TestActionPermissionWithSeveralPermissions(TestCase):
    fixtures = FIXTURES

    def has_permission(self, user, required):
        request = RequestFactory().post("/")
        request.user = User.objects.get(pk=user.pk)
        view = SimpleNamespace(action="act", action_permissions={"act": required})
        return ActionPermission().has_permission(request, view)

    def test_a_list_asks_for_every_permission_in_it(self):
        both = ["ngen.add_emailmessage", "ngen.send_emailmessage"]
        one = user_with("one", "add_emailmessage")
        self.assertFalse(self.has_permission(one, both))
        self.assertFalse(self.has_permission(one, tuple(both)))
        self.assertTrue(self.has_permission(one, both[:1]))
        self.assertTrue(self.has_permission(one, both[0]))
        every = user_with("every", "add_emailmessage", "send_emailmessage")
        self.assertTrue(self.has_permission(every, both))
        self.assertTrue(self.has_permission(every, tuple(both)))

    def test_an_empty_entry_is_refused(self):
        user = user_with("every", *EVERY_PERMISSION)
        for required in ([], (), "", None):
            with self.subTest(required=required):
                self.assertFalse(self.has_permission(user, required))
