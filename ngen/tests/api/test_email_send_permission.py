"""
Queueing a message is not sending it: putting mail on the wire, resending and
retrying ask for send_emailmessage, taking it off the queue for
change_emailmessage.
"""

import json
import os
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import Permission
from rest_framework.test import APIClient, APITestCase

from ngen.models import EmailMessage, User

FIXTURES = ["tests/priority.json", "tests/user.json"]


def user_with(username, *codenames):
    user = User.objects.create_user(
        username=username, email=f"{username}@ngen.test", password="Secret1!x"
    )
    for codename in codenames:
        user.user_permissions.add(Permission.objects.get(codename=codename))
    return user


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def make_email(**kwargs):
    defaults = {
        "root_message_id": "<t@ngen.test>",
        "message_id": "<t@ngen.test>",
        "senders": [{"name": "t", "email": "t@ngen.test"}],
        "recipients": [{"name": "to", "email": "to@ngen.test"}],
        "subject": "Test",
        "body": "Body",
        "status": "pending",
    }
    defaults.update(kwargs)
    return EmailMessage.objects.create(**defaults)


class TestEmailActionsPermissions(APITestCase):
    fixtures = FIXTURES

    def test_queueing_mail_is_not_sending_it(self):
        user = user_with("queuer", "view_emailmessage", "add_emailmessage")
        client = client_for(user)
        pending = make_email()
        sent = make_email(status="sent", message_id="<s@ngen.test>")
        failed = make_email(status="failed", message_id="<f@ngen.test>")
        with patch("ngen.views.email_message.async_send_email.delay") as delay:
            for url in (
                f"/api/emailmessage/{pending.pk}/send/",
                "/api/emailmessage/send_all_pending/",
                f"/api/emailmessage/{sent.pk}/resend/",
                f"/api/emailmessage/{failed.pk}/retry/",
                "/api/emailmessage/send_email/",
            ):
                self.assertEqual(
                    client.post(url, {}, format="json").status_code, 403, url
                )
            delay.assert_not_called()
        pending.refresh_from_db()
        self.assertEqual(pending.status, "pending")
        self.assertEqual(EmailMessage.objects.count(), 3)

    def test_the_send_permission_opens_the_sending_actions(self):
        user = user_with("sender", "view_emailmessage", "send_emailmessage")
        client = client_for(user)
        pending = make_email()
        failed = make_email(status="failed", message_id="<f@ngen.test>")
        with patch("ngen.views.email_message.async_send_email.delay") as delay:
            self.assertEqual(
                client.post(f"/api/emailmessage/{pending.pk}/send/").status_code, 200
            )
            self.assertEqual(
                client.post(f"/api/emailmessage/{failed.pk}/retry/").status_code, 201
            )
            self.assertEqual(
                client.post("/api/emailmessage/send_all_pending/").status_code, 200
            )
        self.assertEqual(delay.call_count, 2)

    def test_resending_needs_the_send_permission_only(self):
        user = user_with("sender", "view_emailmessage", "send_emailmessage")
        client = client_for(user)
        sent = make_email(status="sent")
        with patch("ngen.views.email_message.async_send_email.delay") as delay:
            response = client.post(f"/api/emailmessage/{sent.pk}/resend/")
        self.assertEqual(response.status_code, 201, response.data)
        delay.assert_called_once()

    def test_composing_a_new_message_needs_add_and_send(self):
        # it queues a message of its own and puts it on the wire
        message = {
            "recipients": [{"name": "to", "email": "to@ngen.test"}],
            "subject": "Hi",
            "body": "There",
        }
        for codenames in (("send_emailmessage",), ("add_emailmessage",)):
            client = client_for(user_with("_".join(codenames), *codenames))
            with patch("ngen.views.email_message.EmailHandler.send_email") as send:
                response = client.post(
                    "/api/emailmessage/send_email/", message, format="json"
                )
            self.assertEqual(response.status_code, 403, codenames)
            send.assert_not_called()
        both = user_with("composer", "add_emailmessage", "send_emailmessage")
        with patch("ngen.views.email_message.EmailHandler.send_email") as send:
            send.return_value = make_email(status="sent")
            response = client_for(both).post(
                "/api/emailmessage/send_email/", message, format="json"
            )
        self.assertEqual(response.status_code, 200, response.data)
        send.assert_called_once()

    def test_the_shipped_groups_that_queue_mail_also_send_it(self):
        path = os.path.join(apps.get_app_config("ngen").path, "fixtures", "group.json")
        with open(path) as fixture:
            groups = {
                g["fields"]["name"]: g["fields"]["permissions"]
                for g in json.load(fixture)
            }
        for name, permissions in groups.items():
            codenames = {p[0] for p in permissions}
            self.assertEqual(
                "send_emailmessage" in codenames, "add_emailmessage" in codenames, name
            )

    def test_the_migration_grants_sending_to_the_groups_that_queue(self):
        from importlib import import_module

        from django.apps import apps
        from django.contrib.auth.models import Group

        queuer = Group.objects.create(name="queuer")
        queuer.permissions.add(Permission.objects.get(codename="add_emailmessage"))
        reader = Group.objects.create(name="reader")
        reader.permissions.add(Permission.objects.get(codename="view_emailmessage"))
        # the same for a user with the permission of their own
        own_queuer = user_with("own_queuer", "add_emailmessage")
        own_reader = user_with("own_reader", "view_emailmessage")

        migration = import_module("ngen.migrations.0042_send_emailmessage_permission")
        migration.grant_send_to_queuers(apps, None)

        self.assertTrue(
            queuer.permissions.filter(codename="send_emailmessage").exists()
        )
        self.assertFalse(
            reader.permissions.filter(codename="send_emailmessage").exists()
        )
        self.assertTrue(
            own_queuer.user_permissions.filter(codename="send_emailmessage").exists()
        )
        self.assertFalse(
            own_reader.user_permissions.filter(codename="send_emailmessage").exists()
        )

    def test_taking_mail_off_the_queue_is_editing_it(self):
        pending = make_email()
        sending = make_email(status="sending", message_id="<s@ngen.test>")
        viewer = client_for(
            user_with("viewer", "view_emailmessage", "add_emailmessage")
        )
        self.assertEqual(
            viewer.post(f"/api/emailmessage/{pending.pk}/discard/").status_code, 403
        )
        self.assertEqual(
            viewer.post(f"/api/emailmessage/{sending.pk}/cancel/").status_code, 403
        )

        editor = client_for(
            user_with("editor", "view_emailmessage", "change_emailmessage")
        )
        self.assertEqual(
            editor.post(f"/api/emailmessage/{pending.pk}/discard/").status_code, 200
        )
        self.assertEqual(
            editor.post(f"/api/emailmessage/{sending.pk}/cancel/").status_code, 200
        )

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
        self.assertEqual(
            nobody.post(f"/api/emailmessage/{message.pk}/send/").status_code, 403
        )
