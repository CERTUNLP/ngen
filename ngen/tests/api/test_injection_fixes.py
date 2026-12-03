"""
Data that reaches the application through the api is data: it is not compiled
as a template, not opened as a path and not fetched from any host.
"""

import datetime
import io
import os
import shutil
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from constance.signals import config_updated
from django.contrib.auth.models import Permission
from django.conf import settings
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient, APITestCase

from ngen import tasks
from ngen.models import EmailMessage, User
from ngen.services.contact_lookup import ContactLookupService
from ngen.templatetags.ngen_tags import encode_static, render_report_content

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


class TestReportPlaceholders(TestCase):
    """
    The text of a report or the notes of an event is filled in, not compiled.
    """

    def setUp(self):
        self.event = SimpleNamespace(
            address="10.0.0.1",
            address_value="10.0.0.1",
            cidr="10.0.0.1/32",
            domain=None,
            network="10.0.0.0/8",
            date="2026-11-30",
            uuid="u",
            id=1,
            taxonomy="Phishing",
            feed="shodan",
            tlp="green",
            priority="high",
            reporter=SimpleNamespace(password="hash"),
        )

    def test_the_event_fields_are_filled(self):
        rendered = render_report_content(
            "<p>Host {{event.address}} in {{ event.network }}</p>", self.event
        )
        self.assertEqual(rendered, "<p>Host 10.0.0.1 in 10.0.0.0/8</p>")

    def test_a_date_is_shown_in_local_time(self):
        from django.utils import timezone

        self.event.date = timezone.make_aware(
            timezone.datetime(2026, 11, 30, 23, 30), datetime.timezone.utc
        )
        # the english format, whatever NGEN_LANG the suite runs with
        with override_settings(
            TIME_ZONE="America/Argentina/Buenos_Aires", LANGUAGE_CODE="en"
        ):
            rendered = render_report_content("{{event.date}}", self.event)
        self.assertIn("8:30", rendered)
        self.assertNotIn("+00:00", rendered)

    def test_a_missing_value_is_empty(self):
        self.assertEqual(render_report_content("[{{event.domain}}]", self.event), "[]")

    def test_tags_and_other_lookups_are_text(self):
        text = (
            '{% load ngen_tags %}{% encode_static "/etc/passwd" %} '
            "{{ event.reporter.password }} {{ 7|add:7 }}"
        )
        self.assertEqual(render_report_content(text, self.event), text)

    def test_the_values_are_escaped_and_the_markup_cleaned(self):
        self.event.address = "<b>x</b>"
        rendered = render_report_content(
            "<script>alert(1)</script><img src=x onerror=alert(1)>{{event.address}}",
            self.event,
        )
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("onerror", rendered)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", rendered)

    def test_a_placeholder_does_not_complete_a_link_into_a_script(self):
        # Cleaned after the filling: with the domain empty, the href would
        # otherwise become javascript:alert(1) once the cleaning is done
        rendered = render_report_content(
            '<a href="java{{ event.domain }}script:alert(1)">open</a>', self.event
        )
        self.assertNotIn("javascript:", rendered)
        self.assertIn("open", rendered)

    def test_a_file_outside_the_media_and_static_roots_is_not_read(self):
        self.assertEqual(encode_static("/etc/passwd"), "")
        self.assertEqual(encode_static("/etc/../etc/hostname"), "")


class TestReportOfARealEvent(APITestCase):
    """
    The placeholders filled from a real event, the way the mail does it: the
    address and the network are objects, the dates come from the model.
    """

    fixtures = FIXTURES + [
        "tests/feed.json",
        "tests/tlp.json",
        "tests/taxonomy.json",
        "tests/network_entity.json",
        "tests/contact.json",
        "tests/network.json",
    ]

    def test_the_placeholders_of_a_real_event_are_filled(self):
        from django.utils import timezone

        from ngen.models import Event, Feed, Priority, Taxonomy, Tlp

        event = Event.objects.create(
            cidr="10.0.0.1",
            taxonomy=Taxonomy.objects.get(slug="copyright"),
            feed=Feed.objects.get(slug="csirtamericas"),
            tlp=Tlp.objects.get(slug="green"),
            priority=Priority.objects.get(slug="high"),
            reporter=User.objects.get(username="ngen"),
            date=timezone.now(),
            notes="<p>Seen at {{ event.address }}</p><script>alert(1)</script>",
            avoid_auto_merge=True,
        )
        event.refresh_from_db()
        rendered = render_report_content(
            "<p>{{event.address}} {{ event.cidr }} {{event.taxonomy}} {{event.feed}}"
            " {{event.tlp}} {{event.priority}} {{event.uuid}} {{event.created}}</p>",
            event,
        )
        self.assertIn("10.0.0.1", rendered)
        self.assertIn("10.0.0.1/32", rendered)
        self.assertIn(str(event.taxonomy), rendered)
        self.assertIn(str(event.feed), rendered)
        self.assertIn(str(event.uuid), rendered)
        self.assertNotIn("{{", rendered)
        notes = render_report_content(event.notes, event)
        self.assertIn("Seen at 10.0.0.1", notes)
        self.assertNotIn("<script>", notes)


class TestEmailAttachments(APITestCase):
    fixtures = FIXTURES

    def test_the_attachments_of_a_message_are_not_taken_from_the_api(self):
        user = user_with("queuer", "view_emailmessage", "add_emailmessage")
        response = client_for(user).post(
            "/api/emailmessage/",
            {
                "root_message_id": "<api@ngen.test>",
                "message_id": "<api@ngen.test>",
                "senders": [{"name": "t", "email": "t@ngen.test"}],
                "recipients": [{"name": "to", "email": "to@ngen.test"}],
                "subject": "Test",
                "body": "Body",
                "attachments": [{"name": "passwd", "file": "../../etc/passwd"}],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            EmailMessage.objects.get(pk=response.data["id"]).attachments, []
        )

    def test_the_attachments_are_not_changed_through_the_api_either(self):
        user = user_with("queuer", "view_emailmessage", "change_emailmessage")
        message = EmailMessage.objects.create(
            root_message_id="<m@ngen.test>",
            message_id="<m@ngen.test>",
            senders=[{"name": "t", "email": "t@ngen.test"}],
            recipients=[{"name": "to", "email": "to@ngen.test"}],
            subject="Test",
            body="Body",
            attachments=[{"name": "a.txt", "file": "email_attachments/m/a.txt"}],
        )
        for method in ("patch", "put"):
            with self.subTest(method=method):
                data = {"attachments": [{"name": "passwd", "file": "../../etc/passwd"}]}
                if method == "put":
                    data.update(
                        root_message_id="<m@ngen.test>",
                        message_id="<m@ngen.test>",
                        senders=message.senders,
                        recipients=message.recipients,
                        subject="Test",
                        body="Body",
                    )
                response = getattr(client_for(user), method)(
                    f"/api/emailmessage/{message.pk}/", data, format="json"
                )
                self.assertEqual(response.status_code, 200, response.data)
                message.refresh_from_db()
                self.assertEqual(
                    message.attachments,
                    [{"name": "a.txt", "file": "email_attachments/m/a.txt"}],
                )

    def test_an_attachment_is_read_from_the_media_root_only(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(
            MEDIA_ROOT=media_root
        ):
            inside = tasks.attachment_path("email_attachments/x/a.txt")
            self.assertTrue(inside.startswith(os.path.realpath(media_root)))
            for name in (
                "../../etc/passwd",
                "/etc/passwd",
                "email_attachments/../../x",
            ):
                with self.assertRaises(ValueError, msg=name):
                    tasks.attachment_path(name)


class TestTeamLogo(APITestCase):
    fixtures = FIXTURES

    def setUp(self):
        self.media_root = tempfile.mkdtemp()
        self.logo_dir = os.path.join(self.media_root, "config")
        os.makedirs(self.logo_dir)
        self.logo_path = os.path.join(self.logo_dir, "logo.png")
        self.override = override_settings(
            MEDIA_ROOT=self.media_root,
            LOGO_PATH=self.logo_path,
            LOGO_WIDE_PATH=os.path.join(self.logo_dir, "logo_wide.png"),
        )
        self.override.enable()
        self.client = client_for(User.objects.get(username="ngen"))

        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)

    def tearDown(self):
        self.override.disable()

    def png(self):
        buffer = io.BytesIO()
        Image.new("RGB", (4, 4)).save(buffer, format="PNG")
        buffer.seek(0)
        buffer.name = "logo.png"
        return buffer

    def test_a_setting_pointing_outside_the_logo_directory_is_ignored(self):
        # A file of the media tree that is not a logo: the old handler copied
        # it over the logo and deleted it
        victim = os.path.join(self.media_root, "evidence.txt")
        with open(victim, "w") as f:
            f.write("keep me")
        for value in ("evidence.txt", "config/../evidence.txt", victim):
            with patch("ngen.signals.config") as config:
                config_updated.send(
                    sender=None, key="TEAM_LOGO", old_value="x", new_value=value
                )
            self.assertEqual(
                config.TEAM_LOGO, settings.CONSTANCE_CONFIG["TEAM_LOGO"][0]
            )
            self.assertTrue(os.path.exists(victim), value)
            self.assertFalse(os.path.exists(self.logo_path), value)

    def test_a_logo_inside_its_directory_is_taken(self):
        candidate = os.path.join(self.logo_dir, "new.png")
        Image.new("RGB", (4, 4)).save(candidate, format="PNG")
        with patch("ngen.signals.config"):
            config_updated.send(
                sender=None, key="TEAM_LOGO", old_value="x", new_value="config/new.png"
            )
        self.assertTrue(os.path.exists(self.logo_path))
        self.assertFalse(os.path.exists(candidate))

    def test_a_file_that_is_not_an_image_does_not_replace_the_logo(self):
        default = settings.CONSTANCE_CONFIG["TEAM_LOGO"][0]
        text = os.path.join(self.logo_dir, "notes.txt")
        with open(text, "w") as f:
            f.write("not an image")
        huge = os.path.join(self.logo_dir, "huge.png")
        Image.new("1", (6000, 5000)).save(huge, format="PNG")
        # a format the upload does not take either
        bmp = os.path.join(self.logo_dir, "logo.bmp")
        Image.new("RGB", (4, 4)).save(bmp, format="BMP")
        # a jpeg cut short passes a header check and fails when decoded
        truncated = os.path.join(self.logo_dir, "cut.jpg")
        buffer = io.BytesIO()
        Image.new("RGB", (64, 64)).save(buffer, format="JPEG")
        with open(truncated, "wb") as f:
            f.write(buffer.getvalue()[: len(buffer.getvalue()) // 2])
        for candidate in (text, huge, bmp, truncated):
            with patch("ngen.signals.config") as config:
                config_updated.send(
                    sender=None,
                    key="TEAM_LOGO",
                    old_value="x",
                    new_value=f"config/{os.path.basename(candidate)}",
                )
            self.assertEqual(config.TEAM_LOGO, default, candidate)
            self.assertTrue(os.path.exists(candidate), candidate)
            self.assertFalse(os.path.exists(self.logo_path), candidate)

    def test_a_cmyk_jpeg_becomes_the_logo_and_its_png_thumbnail(self):
        candidate = os.path.join(self.logo_dir, "print.jpg")
        Image.new("CMYK", (300, 100)).save(candidate, format="JPEG")
        with patch("ngen.signals.config") as config:
            config_updated.send(
                sender=None,
                key="TEAM_LOGO",
                old_value="x",
                new_value="config/print.jpg",
            )
        self.assertEqual(config.TEAM_LOGO, settings.CONSTANCE_CONFIG["TEAM_LOGO"][0])
        self.assertTrue(os.path.exists(self.logo_path))
        self.assertFalse(os.path.exists(candidate))
        with Image.open(settings.LOGO_WIDE_PATH) as wide:
            self.assertEqual(wide.format, "PNG")
            self.assertLessEqual(wide.size, settings.LOGO_WIDE_SIZE)

    def test_a_missing_file_resets_the_setting(self):
        with patch("ngen.signals.config") as config:
            config_updated.send(
                sender=None, key="TEAM_LOGO", old_value="x", new_value="config/none.png"
            )
        self.assertEqual(config.TEAM_LOGO, settings.CONSTANCE_CONFIG["TEAM_LOGO"][0])
        self.assertFalse(os.path.exists(self.logo_path))

    def test_a_huge_image_is_refused(self):
        buffer = io.BytesIO()
        Image.new("1", (6000, 5000)).save(buffer, format="PNG")
        buffer.seek(0)
        buffer.name = "huge.png"
        response = self.client.put("/api/constance/upload/team_logo", {"file": buffer})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(os.path.exists(self.logo_path))

    def test_uploading_needs_an_image(self):
        url = "/api/constance/upload/team_logo"
        self.assertEqual(self.client.put(url, {}).status_code, 400)
        text = io.BytesIO(b"<svg onload=alert(1)></svg>")
        text.name = "logo.svg"
        self.assertEqual(self.client.put(url, {"file": text}).status_code, 400)
        self.assertFalse(os.path.exists(self.logo_path))

    def test_uploading_an_image_works(self):
        response = self.client.put(
            "/api/constance/upload/team_logo", {"file": self.png()}
        )
        self.assertEqual(response.status_code, 204)
        self.assertTrue(os.path.exists(self.logo_path))


class TestContactLookup(APITestCase):
    fixtures = FIXTURES

    def test_without_the_full_permission_only_ngen_is_looked_up(self):
        user = user_with("whois", "can_do_whois")
        with patch("ngen.views.tools.whois_lookup.delay") as delay:
            delay.return_value.id = "task-1"
            response = client_for(user).post(
                "/api/lookup/", {"ip_or_domain": "example.com"}, format="json"
            )
        self.assertEqual(response.status_code, 202)
        delay.assert_called_once_with("example.com", scope="internal")
        with patch("ngen.views.tools.whois_lookup.delay") as delay:
            response = client_for(user).post(
                "/api/lookup/",
                {"ip_or_domain": "example.com", "scope": "external"},
                format="json",
            )
        self.assertEqual(response.status_code, 403)
        delay.assert_not_called()

    def test_with_the_full_permission_the_lookup_is_queued(self):
        user = user_with("whois", "can_do_whois", "can_do_whois_full")
        with patch("ngen.views.tools.whois_lookup.delay") as delay:
            delay.return_value.id = "task-1"
            response = client_for(user).post(
                "/api/lookup/", {"ip_or_domain": "example.com"}, format="json"
            )
        self.assertEqual(response.status_code, 202)
        delay.assert_called_once_with("example.com", scope=None)

    def test_whoever_queued_the_lookup_reads_its_result(self):
        analyst = user_with("whois", "can_do_whois", "can_do_whois_full")
        with patch("ngen.views.tools.whois_lookup.delay") as delay:
            delay.return_value.id = "task-1"
            response = client_for(analyst).post(
                "/api/lookup/", {"ip_or_domain": "example.com"}, format="json"
            )
        self.assertEqual(response.status_code, 202)
        url = response.data["url"]
        self.assertTrue(url.endswith("/api/result/task-1/"))

        other = user_with("other", "can_do_whois", "can_do_whois_full")
        staff = user_with("staff")
        staff.is_staff = True
        staff.save()
        with patch("ngen.views.tools.AsyncResult") as async_result:
            async_result.return_value.state = "SUCCESS"
            async_result.return_value.result = {"whois": "ok"}
            self.assertEqual(client_for(analyst).get(url).status_code, 200)
            self.assertEqual(
                client_for(analyst).get(url).data["result"], {"whois": "ok"}
            )
            self.assertEqual(client_for(other).get(url).status_code, 403)
            self.assertEqual(client_for(staff).get(url).status_code, 200)
            # a task nobody queued through the lookup is for the staff only
            self.assertEqual(
                client_for(analyst).get("/api/result/task-2/").status_code, 403
            )
            self.assertEqual(
                client_for(staff).get("/api/result/task-2/").status_code, 200
            )
        self.assertEqual(APIClient().get(url).status_code, 401)

    def test_the_security_txt_is_only_fetched_from_a_public_web_host(self):
        public = [(2, 1, 6, "", ("93.184.216.34", 0))]
        private = [(2, 1, 6, "", ("10.0.0.1", 0))]
        validate = ContactLookupService.validate_securitytxt_url
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", return_value=public
        ):
            self.assertTrue(validate("https://example.com/.well-known/security.txt"))
            self.assertFalse(
                validate("https://example.com:8443/.well-known/security.txt")
            )
            self.assertFalse(validate("ftp://example.com/.well-known/security.txt"))
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", return_value=private
        ):
            self.assertFalse(validate("https://intranet.test/.well-known/security.txt"))
        for url in (
            "http://127.0.0.1/.well-known/security.txt",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]/.well-known/security.txt",
            "http://10.0.0.1:80/.well-known/security.txt",
        ):
            self.assertFalse(validate(url), url)

    def test_a_resolver_that_does_not_answer_is_not_waited_for(self):
        def stall(*args):
            time.sleep(0.5)
            return [(2, 1, 6, "", ("93.184.216.34", 0))]

        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", side_effect=stall
        ), patch.object(ContactLookupService, "DNS_TIMEOUT", 0.05):
            started = time.monotonic()
            self.assertFalse(ContactLookupService.is_public_host("slow.test"))
            self.assertLess(time.monotonic() - started, 0.4)

    def test_a_redirect_is_only_followed_to_a_public_host(self):
        public = [(2, 1, 6, "", ("93.184.216.34", 0))]
        private = [(2, 1, 6, "", ("10.0.0.1", 0))]

        def resolve(hostname, *args):
            return private if hostname == "intranet.test" else public

        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", side_effect=resolve
        ), patch("ngen.services.contact_lookup.requests.get") as get:
            response = get.return_value.__enter__.return_value
            response.status_code = 302
            response.headers = {"Location": "http://intranet.test/security.txt"}
            result = ContactLookupService.securitytxt_lookup("example.com", "DOMAIN")
        self.assertEqual(result, {"error": "No security.txt found."})
        self.assertEqual(get.call_count, 1)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(get.call_args.kwargs["timeout"], 10)

    def test_one_redirect_to_a_public_host_is_followed(self):
        for status_code in (301, 302, 303, 307, 308):
            with self.subTest(status_code=status_code):
                redirect = MagicMock(
                    status_code=status_code, headers={"Location": "/security.txt"}
                )
                final = MagicMock(status_code=200, encoding="utf-8")
                final.raw.read.return_value = b"Contact: mailto:abuse@example.com\n"
                answers = []
                for answer in (redirect, final):
                    context = MagicMock()
                    context.__enter__.return_value = answer
                    answers.append(context)
                with patch(
                    "ngen.services.contact_lookup.socket.getaddrinfo",
                    return_value=[(2, 1, 6, "", ("93.184.216.34", 0))],
                ), patch(
                    "ngen.services.contact_lookup.requests.get", side_effect=answers
                ) as get:
                    result = ContactLookupService.securitytxt_lookup(
                        "example.com", "DOMAIN"
                    )
                self.assertEqual(result["abuse_emails"], ["abuse@example.com"])
                self.assertEqual(result["url"], "https://example.com/security.txt")
                self.assertEqual(get.call_count, 2)
                self.assertEqual(
                    get.call_args.args[0], "https://example.com/security.txt"
                )

    def test_a_private_host_is_not_requested(self):
        with patch("ngen.services.contact_lookup.socket.getaddrinfo") as resolve, patch(
            "ngen.services.contact_lookup.requests.get"
        ) as get:
            resolve.return_value = [(2, 1, 6, "", ("10.0.0.1", 0))]
            result = ContactLookupService.securitytxt_lookup("intranet.test", "DOMAIN")
        self.assertEqual(result, {"error": ContactLookupService.SECURITYTXT_REFUSED})
        get.assert_not_called()
        # resolved once, not once to validate and once more to fetch
        self.assertEqual(resolve.call_count, 1)
