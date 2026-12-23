"""
The email queue asks for one permission per thing done to a message: putting
mail on the wire, resending and retrying ask for send_emailmessage, discarding
a pending message for discard_emailmessage and cancelling one on its way for
cancel_emailmessage. Queueing (add) or editing (change) a message opens none
of them.
"""

import json
import os
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import RequestFactory, TestCase
from rest_framework.test import APIClient, APITestCase

from ngen.models import EmailMessage, User
from ngen.permissions import ActionPermission

FIXTURES = ["tests/priority.json", "tests/user.json"]

# Every permission there is on an email message: the ones of the model and
# the ones of the queue
MODEL_PERMISSIONS = {
    "view_emailmessage",
    "add_emailmessage",
    "change_emailmessage",
    "delete_emailmessage",
}
QUEUE_PERMISSIONS = {"send_emailmessage", "discard_emailmessage", "cancel_emailmessage"}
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
    "discard": ("pending", "{pk}/discard/", {"discard_emailmessage"}, 200),
    "cancel": ("sending", "{pk}/cancel/", {"cancel_emailmessage"}, 200),
}

# The shipped groups that work the queue; every other one only reads it, if
# anything
QUEUE_GROUPS = {"Administrator", "Analist"}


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
        "senders": [{"name": "t", "email": "t@ngen.test"}],
        "recipients": [{"name": "to", "email": "to@ngen.test"}],
        "subject": "Test",
        "body": "Body",
        "status": "pending",
    }
    defaults.update(kwargs)
    return EmailMessage.objects.create(**defaults)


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

    def test_editing_a_message_does_not_move_it_along_the_queue(self):
        # writing the status would be cancelling, or queueing again, without
        # the permission of the action
        client = client_for(user_with("writer", *MODEL_PERMISSIONS))
        for status, written in (
            ("pending", "cancelled"),
            ("sending", "cancelled"),
            ("sent", "pending"),
            ("failed", "pending"),
        ):
            message = make_email(status=status)
            url = f"/api/emailmessage/{message.pk}/"
            with self.subTest(status=status, written=written):
                response = client.patch(
                    url, {"status": written, "subject": "Edited"}, format="json"
                )
                self.assertEqual(response.status_code, 200, response.data)
                message.refresh_from_db()
                self.assertEqual(message.subject, "Edited")
                self.assertEqual(message.status, status)

                whole = dict(client.get(url).data, status=written)
                response = client.put(url, whole, format="json")
                self.assertEqual(response.status_code, 200, response.data)
                message.refresh_from_db()
                self.assertEqual(message.status, status)

    def test_a_message_queued_through_the_api_starts_as_pending(self):
        client = client_for(user_with("writer", *MODEL_PERMISSIONS))
        message = make_email()
        whole = dict(client.get(f"/api/emailmessage/{message.pk}/").data)
        whole.update(
            status="sent",
            message_id="<new@ngen.test>",
            root_message_id="<new@ngen.test>",
        )
        with patch("ngen.tasks.async_send_email.delay") as delay:
            response = client.post("/api/emailmessage/", whole, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["status"], "pending")
        delay.assert_not_called()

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

    def test_discarding_and_cancelling_take_the_message_off_the_queue(self):
        pending = make_email()
        sending = make_email(status="sending", message_id="<s@ngen.test>")
        client = client_for(
            user_with("remover", "discard_emailmessage", "cancel_emailmessage")
        )
        self.assertEqual(
            client.post(f"/api/emailmessage/{pending.pk}/discard/").status_code, 200
        )
        self.assertEqual(
            client.post(f"/api/emailmessage/{sending.pk}/cancel/").status_code, 200
        )
        pending.refresh_from_db()
        sending.refresh_from_db()
        self.assertEqual(pending.status, "cancelled")
        self.assertEqual(sending.status, "cancelled")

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
    What each group of ngen/fixtures/group.json may do to the queue: the ones
    that could send, discard and cancel before the permissions were split
    (they hold add_emailmessage) still can, the others still cannot.
    """

    fixtures = FIXTURES

    @classmethod
    def setUpTestData(cls):
        call_command("loaddata", "group", verbosity=0)

    def test_the_fixture_has_the_groups_this_test_knows(self):
        names = set(Group.objects.values_list("name", flat=True))
        self.assertTrue(QUEUE_GROUPS <= names, names)
        self.assertTrue(names - QUEUE_GROUPS)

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

    def test_the_groups_that_queue_mail_hold_every_queue_permission(self):
        # read from the file, as syncgroups does on a running installation
        path = os.path.join(apps.get_app_config("ngen").path, "fixtures", "group.json")
        with open(path, encoding="utf-8") as fixture:
            groups = {
                g["fields"]["name"]: {p[0] for p in g["fields"]["permissions"]}
                for g in json.load(fixture)
            }
        for name, codenames in groups.items():
            for permission in QUEUE_PERMISSIONS:
                with self.subTest(group=name, permission=permission):
                    self.assertEqual(
                        permission in codenames, "add_emailmessage" in codenames
                    )
            self.assertEqual("add_emailmessage" in codenames, name in QUEUE_GROUPS)


class TestQueuePermissionsMigrations(TestCase):
    """
    Until the split, add_emailmessage was what let a group or a user send,
    discard and cancel: 0042 and 0045 grant the new permissions to whoever
    holds it, in the shipped groups and in the ones made by hand.
    """

    fixtures = FIXTURES

    @staticmethod
    def migrate():
        send = import_module("ngen.migrations.0042_send_emailmessage_permission")
        send.grant_send_to_queuers(apps, None)
        rest = import_module("ngen.migrations.0045_email_discard_cancel_permissions")
        rest.grant_to_queuers(apps, None)

    @staticmethod
    def group_with(name, *codenames):
        group = Group.objects.create(name=name)
        for codename in codenames:
            group.permissions.add(Permission.objects.get(codename=codename))
        return group

    @staticmethod
    def queue_permissions(holder):
        if isinstance(holder, Group):
            permissions = holder.permissions
        else:
            permissions = holder.user_permissions
        return set(
            permissions.filter(codename__in=QUEUE_PERMISSIONS).values_list(
                "codename", flat=True
            )
        )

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

    def test_the_groups_of_an_installation_from_before_the_split(self):
        # the shipped groups as a running installation has them: without the
        # new permissions, which only the fixture of this release carries
        call_command("loaddata", "group", verbosity=0)
        for group in Group.objects.all():
            group.permissions.remove(
                *Permission.objects.filter(codename__in=QUEUE_PERMISSIONS)
            )
        self.migrate()
        for group in Group.objects.all():
            with self.subTest(group=group.name):
                self.assertEqual(
                    self.queue_permissions(group),
                    QUEUE_PERMISSIONS if group.name in QUEUE_GROUPS else set(),
                )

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
        self.migrate()
        self.migrate()
        self.assertEqual(group.permissions.count(), 1 + len(QUEUE_PERMISSIONS))
        self.assertEqual(user.user_permissions.count(), 1 + len(QUEUE_PERMISSIONS))
        for codename in QUEUE_PERMISSIONS:
            self.assertEqual(Permission.objects.filter(codename=codename).count(), 1)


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
