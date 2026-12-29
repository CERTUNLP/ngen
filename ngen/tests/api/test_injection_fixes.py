"""
Data that reaches the application through the api is data: it is not compiled
as a template, not opened as a path and not fetched from any host.
"""

import datetime
import io
import json
import os
import shutil
import socket
import tempfile
import time
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from celery.exceptions import SoftTimeLimitExceeded
from constance.signals import config_updated
from django.apps import apps
from django.core.management import call_command
from django.contrib.auth.models import Group, Permission
from django.conf import settings
from django.test import TestCase, override_settings
import requests
import whoisit
from PIL import Image
from rest_framework.test import APIClient, APITestCase
from urllib3.response import HTTPResponse

from ngen import tasks
from ngen.models import EmailMessage, User
from ngen.models.common.parsing import StringType
from ngen.models.common.permission import CustomPermissionSupport
from ngen.services.contact_lookup import (
    LOOKUP_DEADLINE,
    ContactLookupService,
    Deadline,
    LookupTimeout,
    PublicSession,
    ResolveTimeout,
)
from ngen.templatetags.ngen_tags import (
    EVENT_PLACEHOLDERS,
    PLACEHOLDER,
    TEMPLATE_SYNTAX,
    encode_static,
    render_report_content,
)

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

    def test_a_field_that_is_not_allowed_stays_as_written_and_is_logged(self):
        # Left as written and not empty: whoever reads the report sees that
        # something was meant to be there
        text = "Host {{ event.address }}, reported by {{ event.reporter }}."
        with self.assertLogs("ngen.templatetags.ngen_tags", "WARNING") as logs:
            rendered = render_report_content(text, self.event)
        self.assertEqual(rendered, "Host 10.0.0.1, reported by {{ event.reporter }}.")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("{{ event.reporter }}", logs.output[0])

    def test_the_shipped_reports_only_use_allowed_fields(self):
        # every report ngen ships with is filled whole: nothing in them is
        # left as written
        fixtures = os.path.join(settings.BASE_DIR, "ngen", "fixtures")
        expressions = set()
        reports = 0
        for name in sorted(os.listdir(fixtures)):
            if not name.endswith(".json"):
                continue
            with open(os.path.join(fixtures, name), encoding="utf-8") as file:
                for entry in json.load(file):
                    if entry.get("model") != "ngen.report":
                        continue
                    reports += 1
                    for value in entry["fields"].values():
                        if isinstance(value, str):
                            expressions.update(TEMPLATE_SYNTAX.findall(value))
        self.assertGreater(reports, 0)
        self.assertTrue(expressions)
        for expression in sorted(expressions):
            match = PLACEHOLDER.fullmatch(expression)
            self.assertIsNotNone(match, expression)
            self.assertIn(match.group(1), EVENT_PLACEHOLDERS, expression)

    def test_an_expression_that_is_not_filled_is_logged(self):
        text = (
            "{{ event.address }} {{ event.reporter }} {{ event.taxonomy.name }} "
            "{{ event.date|date:'Y' }} {% if event.domain %}x{% endif %}"
        )
        with self.assertLogs("ngen.templatetags.ngen_tags", "WARNING") as logs:
            render_report_content(text, self.event)
        logged = "\n".join(logs.output)
        for left in (
            "{{ event.reporter }}",
            "{{ event.taxonomy.name }}",
            "{{ event.date|date:'Y' }}",
            "{% if event.domain %}",
            "{% endif %}",
        ):
            self.assertIn(left, logged)
        self.assertNotIn("{{ event.address }}", logged)
        self.assertEqual(len(logs.output), 5)
        # an expression inside something that is not one is still filled
        with self.assertNoLogs("ngen.templatetags.ngen_tags", "WARNING"):
            self.assertEqual(
                render_report_content("{{ x {{ event.address }}", self.event),
                "{{ x 10.0.0.1",
            )
        # and a text full of braces that never close is read at once
        started = time.monotonic()
        with self.assertNoLogs("ngen.templatetags.ngen_tags", "WARNING"):
            render_report_content("{{ " * 20000, self.event)
        self.assertLess(time.monotonic() - started, 3)
        # a value that looks like a template is a value, not an expression
        self.event.domain = "{{ event.reporter }}"
        with self.assertNoLogs("ngen.templatetags.ngen_tags", "WARNING"):
            render_report_content("{{ event.domain }}", self.event)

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

    def test_an_upload_over_the_size_limit_is_refused(self):
        # refused by its size, before anything is decoded: a valid png header
        # followed by more bytes than a logo may have
        header = self.png().getvalue()
        big = io.BytesIO(header + b"0" * (2 * 1024 * 1024 + 1 - len(header)))
        big.name = "big.png"
        response = self.client.put("/api/constance/upload/team_logo", {"file": big})
        self.assertEqual(response.status_code, 400)
        self.assertIn("2 MB", response.data["detail"])
        self.assertFalse(os.path.exists(self.logo_path))

    def test_an_svg_or_another_format_is_not_uploaded(self):
        url = "/api/constance/upload/team_logo"
        svg = io.BytesIO(
            b'<?xml version="1.0"?>'
            b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4">'
            b"<script>alert(1)</script></svg>"
        )
        svg.name = "logo.svg"
        self.assertEqual(self.client.put(url, {"file": svg}).status_code, 400)
        # an image, but not of a format the logo is served as
        bmp = io.BytesIO()
        Image.new("RGB", (4, 4)).save(bmp, format="BMP")
        bmp.seek(0)
        bmp.name = "logo.png"
        self.assertEqual(self.client.put(url, {"file": bmp}).status_code, 400)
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

    PUBLIC = [(2, 1, 6, "", ("93.184.216.34", 0))]
    PRIVATE = [(2, 1, 6, "", ("10.0.0.1", 0))]

    def resolve(self, hostname, *args):
        return self.PRIVATE if hostname == "intranet.test" else self.PUBLIC

    def lookup(self, *pages, domain="example.com"):
        """
        The security.txt lookup of a domain whose servers answer, in order,
        with ``pages`` (status, headers, body): its result and the requests
        that reached the network, where only the connection is not made.
        """
        asked = []

        def send(request, **kwargs):
            status_code, headers, body = pages[len(asked)]
            asked.append((request, kwargs))
            response = requests.Response()
            response.status_code = status_code
            response.headers.update(headers)
            response.url = request.url
            response.raw = HTTPResponse(body=io.BytesIO(body), preload_content=False)
            return response

        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", side_effect=self.resolve
        ) as resolve, patch("requests.adapters.HTTPAdapter.send", side_effect=send):
            result = ContactLookupService.securitytxt_lookup(domain, "DOMAIN")
        self.resolved = [call.args[0] for call in resolve.call_args_list]
        return result, asked

    def test_a_redirect_is_only_followed_to_a_public_host(self):
        result, asked = self.lookup(
            (302, {"Location": "http://intranet.test/security.txt"}, b"")
        )
        self.assertEqual(result, {"error": "No security.txt found."})
        self.assertEqual(len(asked), 1)
        request, kwargs = asked[0]
        self.assertEqual(request.url, "https://example.com/.well-known/security.txt")
        # each wait of the socket, to connect and to read
        self.assertEqual(kwargs["timeout"], (10, 10))
        self.assertTrue(kwargs["stream"])
        # sent to the address that was checked, under the name it was asked by
        self.assertEqual(request.public_address, "93.184.216.34")
        self.assertEqual(request.headers["Host"], "example.com")

    def test_one_redirect_to_a_public_host_is_followed(self):
        for status_code in (301, 302, 303, 307, 308):
            with self.subTest(status_code=status_code):
                result, asked = self.lookup(
                    (status_code, {"Location": "/security.txt"}, b""),
                    (200, {}, b"Contact: mailto:abuse@example.com\n"),
                )
                self.assertEqual(result["abuse_emails"], ["abuse@example.com"])
                self.assertEqual(result["url"], "https://example.com/security.txt")
                self.assertEqual(
                    [request.url for request, _ in asked],
                    [
                        "https://example.com/.well-known/security.txt",
                        "https://example.com/security.txt",
                    ],
                )
                # each hop is resolved once, by the check, and not again
                self.assertEqual(self.resolved, ["example.com", "example.com"])

    def test_a_private_host_is_not_requested(self):
        result, asked = self.lookup(domain="intranet.test")
        self.assertEqual(result, {"error": ContactLookupService.SECURITYTXT_REFUSED})
        self.assertEqual(asked, [])
        self.assertEqual(self.resolved, ["intranet.test"])

    def test_the_host_checked_is_the_one_requests_connects_to(self):
        # urlparse reads example.com in these, requests connects to what
        # comes before the backslash: every name resolves to a public
        # address here, so only the reading of the url can refuse them
        public = [(2, 1, 6, "", ("93.184.216.34", 0))]
        validate = ContactLookupService.validate_securitytxt_url
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", return_value=public
        ) as resolve:
            for url in (
                "http://127.0.0.1\\@example.com/.well-known/security.txt",
                "http://127.0.0.1:6379\\@example.com/",
                "http://ngen-redis:6379\\@example.com/",
                "http://example.com\\.intranet.test/",
                # a user in the url is never needed for a security.txt
                "http://user@example.com/.well-known/security.txt",
                "http://user:secret@example.com/.well-known/security.txt",
                "http://example.com:80@127.0.0.1/",
                # blanks and control characters are read differently too
                "http://example.com\t@127.0.0.1/",
                "http://exam ple.com/.well-known/security.txt",
                "http://example.com/\r\nHost: intranet.test",
                "//example.com/.well-known/security.txt",
                "",
                None,
            ):
                self.assertFalse(validate(url), url)
            resolve.assert_not_called()
            # a name is asked for as requests writes it
            self.assertEqual(
                ContactLookupService.checked_public_url("https://b\u00fccher.example/"),
                "https://xn--bcher-kva.example/",
            )
            # what is requested is the url as requests writes it
            self.assertEqual(
                ContactLookupService.checked_public_url(
                    "HTTPS://Example.COM/.well-known/security.txt"
                ),
                "https://example.com/.well-known/security.txt",
            )

    def test_a_redirect_cannot_hide_a_private_host_behind_a_backslash(self):
        # The page of a public host answers with a redirect that urlparse
        # reads as going to example.com and requests as going to 127.0.0.1
        for location in (
            # a public host, but not on a web port
            "http://example.com:6379/",
            # not a url at all
            "//[x",
            "http://127.0.0.1:6379\\@example.com/",
            "http://127.0.0.1\\@example.com/.well-known/security.txt",
            "//127.0.0.1\\@example.com/",
            "http://user@example.com/security.txt",
        ):
            with self.subTest(location=location):
                result, asked = self.lookup((302, {"Location": location}, b""))
                self.assertEqual(result, {"error": "No security.txt found."})
                # the redirect is not followed: only the first page was asked
                self.assertEqual(
                    [request.url for request, _ in asked],
                    ["https://example.com/.well-known/security.txt"],
                )

    def test_a_redirect_without_a_location_is_not_asked_again(self):
        result, asked = self.lookup((302, {}, b""))
        self.assertEqual(result, {"error": "No security.txt found."})
        self.assertEqual(len(asked), 1)

    def test_a_charset_that_does_not_exist_is_read_as_utf8(self):
        result, _ = self.lookup(
            (
                200,
                {"Content-Type": "text/plain; charset=x-bogus"},
                b"Contact: mailto:abuse@example.com\n",
            )
        )
        self.assertEqual(result["abuse_emails"], ["abuse@example.com"])

    def test_a_second_redirect_is_not_followed(self):
        redirect = (302, {"Location": "https://other.example/security.txt"}, b"")
        result, asked = self.lookup(redirect, redirect)
        self.assertEqual(result, {"error": "No security.txt found."})
        self.assertEqual(len(asked), 2)

    def test_only_a_global_unicast_address_is_public(self):
        def answer(address):
            return [(10 if ":" in address else 2, 1, 6, "", (address, 0))]

        for address, public in (
            ("93.184.216.34", True),
            ("2606:4700:4700::1111", True),
            ("224.0.0.1", False),
            ("ff02::1", False),
            ("64:ff9b::a00:1", False),
            ("::127.0.0.1", False),
            ("::ffff:0:10.0.0.1", False),
            ("fec0::1", False),
            ("2002:a00:1::1", False),
            ("2002:5db8:d822::1", False),
            ("fc00::1", False),
            ("::ffff:10.0.0.1", False),
            ("::ffff:93.184.216.34", False),
            ("100.64.0.1", False),
            ("169.254.169.254", False),
            ("fe80::1", False),
            ("0.0.0.0", False),
        ):
            with self.subTest(address=address), patch(
                "ngen.services.contact_lookup.socket.getaddrinfo",
                return_value=answer(address),
            ):
                self.assertEqual(
                    ContactLookupService.is_public_host("name.test"), public
                )
        # one private address among the answers is enough to refuse the name
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo",
            return_value=answer("93.184.216.34") + answer("10.0.0.1"),
        ):
            self.assertFalse(ContactLookupService.is_public_host("name.test"))

    def test_the_page_is_read_up_to_a_limit(self):
        page = b"Contact: mailto:abuse@example.com\n" + b"#" * (200 * 1024)
        result, _ = self.lookup((200, {}, page))
        self.assertEqual(result["abuse_emails"], ["abuse@example.com"])
        self.assertEqual(len(result["raw"]), 64 * 1024)

    def test_the_address_of_a_domain_is_resolved_within_the_dns_timeout(self):
        # gethostbyname waited as long as the system resolver did
        def stall(*args):
            time.sleep(0.5)
            return self.PUBLIC

        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", side_effect=stall
        ), patch.object(ContactLookupService, "DNS_TIMEOUT", 0.05):
            started = time.monotonic()
            with self.assertRaises(ResolveTimeout), self.assertLogs(
                "ngen.services.contact_lookup", "ERROR"
            ):
                ContactLookupService.resolve_ip("slow.test")
            self.assertLess(time.monotonic() - started, 0.4)
        both = [(10, 1, 6, "", ("2606:4700:4700::1111", 0, 0, 0))] + self.PUBLIC
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", return_value=both
        ):
            # the IPv4 one, as gethostbyname answered
            self.assertEqual(ContactLookupService.resolve_ip("example.com"), "93.184.216.34")
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", return_value=both[:1]
        ), self.assertRaises(socket.gaierror), self.assertLogs(
            "ngen.services.contact_lookup", "ERROR"
        ):
            ContactLookupService.resolve_ip("six.example.com")

    def test_a_name_is_asked_at_three_of_its_addresses_at_most(self):
        def answer(*addresses):
            return [(2, 1, 6, "", (address, 0)) for address in addresses]

        many = [f"93.184.216.{last}" for last in range(1, 9)]
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo",
            return_value=answer(*many),
        ):
            self.assertEqual(ContactLookupService.public_addresses("many.test"), many[:3])
        # every address is checked, the ones that are not tried as well
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo",
            return_value=answer(*many, "10.0.0.1"),
        ):
            self.assertEqual(ContactLookupService.public_addresses("many.test"), [])

    def test_a_lookup_that_is_out_of_time_asks_nothing_more(self):
        token = LOOKUP_DEADLINE.set(Deadline(0))
        self.addCleanup(LOOKUP_DEADLINE.reset, token)
        too_long = {"error": ContactLookupService.LOOKUP_TOOK_TOO_LONG}
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", return_value=self.PUBLIC
        ) as resolve, patch(
            "requests.adapters.HTTPAdapter.send"
        ) as send, patch("ngen.services.contact_lookup.whois.whois") as whois, patch(
            "ngen.services.contact_lookup.whoisit"
        ) as rdap:
            self.assertEqual(
                ContactLookupService.whois_lookup("example.com", StringType.DOMAIN),
                too_long,
            )
            self.assertEqual(
                ContactLookupService.rdap_lookup("example.com", StringType.DOMAIN),
                too_long,
            )
            self.assertEqual(
                ContactLookupService.securitytxt_lookup("example.com", "DOMAIN"),
                too_long,
            )
            with PublicSession() as session, self.assertRaises(LookupTimeout):
                session.get("https://example.com/")
        whois.assert_not_called()
        rdap.domain.assert_not_called()
        send.assert_not_called()
        resolve.assert_not_called()

    def test_each_lookup_gets_its_own_deadline(self):
        seen = []

        def lookup(url_ip_domain, scope=None):
            seen.append(LOOKUP_DEADLINE.get())
            return {}

        with patch.object(
            ContactLookupService, "contact_info_external", side_effect=lookup
        ), override_settings(LOOKUP_TIMEOUT=7):
            ContactLookupService.get_contact_info_external("example.com")
            ContactLookupService.get_contact_info_external("example.com")
        self.assertIsNot(seen[0], seen[1])
        for deadline in seen:
            self.assertLessEqual(deadline.remaining(), 7)
            self.assertGreater(deadline.remaining(), 6)
        # and none is left behind for whatever runs next
        self.assertIsNone(LOOKUP_DEADLINE.get())

    def test_the_task_of_a_lookup_has_time_limits(self):
        # the last bound, for the waits that the lookup cannot cut itself
        task = tasks.whois_lookup
        self.assertEqual(task.soft_time_limit, settings.LOOKUP_SOFT_TIME_LIMIT)
        self.assertEqual(task.time_limit, settings.LOOKUP_TIME_LIMIT)
        self.assertGreater(settings.LOOKUP_SOFT_TIME_LIMIT, settings.LOOKUP_TIMEOUT)
        self.assertGreater(settings.LOOKUP_TIME_LIMIT, settings.LOOKUP_SOFT_TIME_LIMIT)
        # an interruption that nothing in the lookup answers for is a task
        # that failed
        with patch.object(
            ContactLookupService,
            "get_contact_info_external",
            side_effect=SoftTimeLimitExceeded(),
        ), self.assertLogs("ngen.tasks", "WARNING") as logs:
            with self.assertRaises(SoftTimeLimitExceeded):
                tasks.whois_lookup.run("example.com")
        self.assertIn("example.com", logs.output[0])

    def test_a_lookup_interrupted_by_celery_ends_with_what_it_has(self):
        # celery interrupts the wait that is going on, here the one for a
        # whois server, long after the time of the lookup is over: that part
        # answers with an error and nothing else is asked
        def interrupted(domain):
            time.sleep(0.1)
            raise SoftTimeLimitExceeded()

        too_long = {"error": ContactLookupService.LOOKUP_TOOK_TOO_LONG}
        with override_settings(LOOKUP_TIMEOUT=0.05), patch(
            "ngen.services.contact_lookup.whois.whois", side_effect=interrupted
        ) as whois, patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", return_value=self.PUBLIC
        ) as resolve, patch(
            "requests.adapters.HTTPAdapter.send"
        ) as send, self.assertLogs("ngen.services.contact_lookup", "ERROR"):
            result = tasks.whois_lookup.run("example.com", scope="external")
        self.assertEqual(whois.call_count, 1)
        data = result["original"]["data"]
        self.assertIn("error", data["whois"])
        self.assertEqual(data["rdap"], too_long)
        self.assertEqual(data["securitytxt"], too_long)
        self.assertEqual(result["hostname"]["data"]["whois"], too_long)
        self.assertNotIn("solved_domain", result)
        send.assert_not_called()
        resolve.assert_not_called()


class TestRdapLookup(TestCase):
    """
    whoisit follows the redirects of a registry and the link to the registrar
    on its own: it is given a session that only reaches public hosts.
    """

    PUBLIC = [(2, 1, 6, "", ("93.184.216.34", 0))]
    PRIVATE = [(2, 1, 6, "", ("10.0.0.1", 0))]

    def resolve(self, hostname, *args):
        if hostname in ("intranet.test", "127.0.0.1"):
            return self.PRIVATE
        return self.PUBLIC

    def answer(self, status_code, location=None):
        response = requests.Response()
        response.status_code = status_code
        response.raw = HTTPResponse(body=io.BytesIO(b"{}"), preload_content=False)
        if location:
            response.headers["Location"] = location
        return response

    def test_a_host_that_is_not_public_is_not_asked(self):
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", side_effect=self.resolve
        ), patch("requests.adapters.HTTPAdapter.send") as send:
            for url in (
                "https://intranet.test/domain/example.com",
                "http://127.0.0.1:9200/_cat/indices",
                "https://rdap.example:8443/domain/example.com",
                "https://127.0.0.1\\@rdap.example/domain/example.com",
            ):
                with self.subTest(url=url), PublicSession() as session:
                    with self.assertRaises(requests.exceptions.InvalidURL):
                        session.get(url)
            send.assert_not_called()

    def test_a_public_host_is_asked(self):
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", side_effect=self.resolve
        ), patch(
            "requests.adapters.HTTPAdapter.send", return_value=self.answer(200)
        ) as send, PublicSession() as session:
            response = session.get("https://rdap.example/domain/example.com")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(send.call_count, 1)

    def test_a_redirect_is_only_followed_to_a_public_host(self):
        for location in (
            "http://intranet.test/domain/example.com",
            "http://127.0.0.1:9200\\@rdap.example/",
        ):
            with self.subTest(location=location), patch(
                "ngen.services.contact_lookup.socket.getaddrinfo",
                side_effect=self.resolve,
            ), patch(
                "requests.adapters.HTTPAdapter.send",
                return_value=self.answer(302, location),
            ) as send, PublicSession() as session:
                with self.assertRaises(requests.exceptions.InvalidURL):
                    session.get("https://rdap.example/domain/example.com")
                # the redirect was read and its target never asked
                self.assertEqual(send.call_count, 1)

    def rdap_answer(self, request, related=None):
        body = {"objectClassName": "domain", "handle": "X-1", "ldhName": "example.com"}
        if related:
            body["links"] = [{"rel": "related", "href": related}]
        response = self.answer(200)
        response.raw = HTTPResponse(
            body=io.BytesIO(json.dumps(body).encode()), preload_content=False
        )
        response.headers["Content-Type"] = "application/rdap+json"
        response.url = request.url
        return response

    def rdap_lookup(self, related):
        """
        The urls asked by a lookup of example.com, by whoisit itself, whose
        registry answers with a link to ``related``, and its result.
        """
        asked = []

        def send(request, **kwargs):
            asked.append(request.url)
            return self.rdap_answer(request, related if len(asked) == 1 else None)

        registry = "https://rdap.example/domain/example.com"
        with patch(
            "ngen.services.contact_lookup.socket.getaddrinfo", side_effect=self.resolve
        ), patch("whoisit.bootstrap"), patch(
            "whoisit.build_query", return_value=("GET", registry, True)
        ), patch(
            "requests.adapters.HTTPAdapter.send", side_effect=send
        ):
            result = ContactLookupService.rdap_lookup("example.com", StringType.DOMAIN)
        return asked, result

    def test_whoisit_asks_through_the_session(self):
        # whoisit keeps a session of its own: the lookup has to end up asking
        # through ours, which is what refuses a host that is not public
        session = whoisit.utils._default_session["secure"]
        self.addCleanup(whoisit.utils._default_session.__setitem__, "secure", session)
        registry = "https://rdap.example/domain/example.com"
        registrar = "https://rdap.registrar.example/domain/example.com"

        asked, result = self.rdap_lookup(registrar)
        self.assertEqual(asked, [registry, registrar])
        self.assertNotIn("error", result)
        self.assertIs(
            whoisit.utils._default_session["secure"],
            ContactLookupService.RDAP_SESSION,
        )
        # the list of registries is downloaded through it as well
        self.assertIs(whoisit._bootstrap.session, ContactLookupService.RDAP_SESSION)

        for related in (
            "http://intranet.test:9200/_cat/indices",
            "https://intranet.test/domain/example.com",
            "http://127.0.0.1:6379\\@rdap.registrar.example/",
        ):
            with self.subTest(related=related):
                asked, result = self.rdap_lookup(related)
                # the link of the registry is read and never asked
                self.assertEqual(asked, [registry])
                self.assertIn("error", result)

    def test_every_kind_of_rdap_lookup_is_given_the_session(self):
        for query, str_type, function in (
            ("example.com", StringType.DOMAIN, "domain"),
            ("93.184.216.34", StringType.IP4HOST, "ip"),
            ("AS64496", StringType.ASN, "asn"),
        ):
            with self.subTest(function=function), patch(
                "ngen.services.contact_lookup.whoisit.bootstrap"
            ), patch(
                f"ngen.services.contact_lookup.whoisit.{function}",
                return_value={"entities": {}},
            ) as lookup:
                result = ContactLookupService.rdap_lookup(query, str_type)
                self.assertEqual(result, {"raw": {"entities": {}}, "abuse_emails": []})
                self.assertEqual(lookup.call_args.args, (query,))
                self.assertIsInstance(lookup.call_args.kwargs["session"], PublicSession)

    def test_a_name_of_the_deployment_is_not_resolved_for_the_user(self):
        # "redis" is a domain for the lookup and resolves inside the
        # deployment: its address is not shown nor looked up
        looked_up = []

        def lookup(query, str_type, url=None):
            looked_up.append(query)
            return {"query": query, "abuse_emails": []}

        with patch.object(
            ContactLookupService, "get_contact_info_of_type", side_effect=lookup
        ), patch.object(ContactLookupService, "resolve_ip", return_value="10.0.0.5"):
            result = ContactLookupService.get_contact_info_external(
                "intranet.example.com", scope="external"
            )
        self.assertNotIn("solved_domain", result)
        self.assertNotIn("10.0.0.5", looked_up)
        self.assertNotIn("10.0.0.5", str(result))
        with patch.object(
            ContactLookupService, "get_contact_info_of_type", side_effect=lookup
        ), patch.object(
            ContactLookupService, "resolve_ip", return_value="93.184.216.34"
        ):
            result = ContactLookupService.get_contact_info_external(
                "www.example.com", scope="external"
            )
        self.assertEqual(result["solved_domain"]["query"], "93.184.216.34")


class TestLookupPermissionsMigration(TestCase):
    """
    0047 brings the lookup permissions to the groups of an installation that
    is already running, where the fixture of the groups is not loaded again.
    """

    CODENAMES = {"can_do_whois", "can_do_whois_full"}

    def setUp(self):
        self.migration = import_module("ngen.migrations.0047_grant_lookup_permissions")

    def grant(self):
        self.migration.grant_the_lookup_to_the_shipped_groups(apps, None)

    def lookup_permissions(self, group):
        return set(
            group.permissions.filter(codename__in=self.CODENAMES).values_list(
                "codename", flat=True
            )
        )

    def test_the_shipped_groups_get_the_lookup_and_no_other_group(self):
        view_event = Permission.objects.get(codename="view_event")
        shipped = [Group.objects.create(name=name) for name in ("Administrator", "Analist")]
        shipped[0].permissions.add(view_event)
        others = [
            Group.objects.create(name=name)
            for name in ("Incident Responder", "Network Admin", "Made by hand")
        ]
        self.grant()
        # and again: nothing is granted twice nor fails
        self.grant()
        for group in shipped:
            self.assertEqual(self.lookup_permissions(group), self.CODENAMES)
        # what a group already held is kept
        self.assertIn(view_event, shipped[0].permissions.all())
        self.assertEqual(shipped[0].permissions.count(), 3)
        for group in others:
            self.assertEqual(group.permissions.count(), 0)

    def test_a_group_that_is_not_there_is_skipped(self):
        analist = Group.objects.create(name="Analist")
        self.grant()
        self.assertEqual(self.lookup_permissions(analist), self.CODENAMES)
        self.assertFalse(Group.objects.filter(name="Administrator").exists())
        Group.objects.all().delete()
        self.grant()
        self.assertFalse(Group.objects.exists())

    def test_the_permissions_are_created_when_they_are_not_there_yet(self):
        # as on the run that applies 0041 and 0047 together: the permissions
        # of a model are created after the migrations
        Permission.objects.filter(codename__in=self.CODENAMES).delete()
        analist = Group.objects.create(name="Analist")
        self.grant()
        self.assertEqual(self.lookup_permissions(analist), self.CODENAMES)
        for codename, name in self.migration.LOOKUP_PERMISSIONS.items():
            permission = Permission.objects.get(codename=codename)
            self.assertEqual(permission.content_type.model, "custompermissionsupport")
            self.assertEqual(permission.name, name)
            # the name the model gives it, so that migrate changes nothing
            self.assertIn(
                (codename, name), CustomPermissionSupport._meta.permissions
            )

    def test_the_migration_knows_the_groups_of_the_fixture(self):
        call_command("loaddata", "group", verbosity=0)
        holders = {
            group.name
            for group in Group.objects.all()
            if self.lookup_permissions(group) == self.CODENAMES
        }
        self.assertEqual(holders, set(self.migration.SHIPPED_GROUPS))
        # the fixture gives the lookup whole or not at all
        for group in Group.objects.exclude(name__in=holders):
            self.assertEqual(self.lookup_permissions(group), set())

    def test_it_follows_the_migration_that_defines_the_permissions(self):
        self.assertIn(
            ("ngen", "0041_lookup_permissions"), self.migration.Migration.dependencies
        )
