import os
import shutil
import tempfile
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.management import call_command
from django.core.exceptions import ImproperlyConfigured
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APIRequestFactory, APITestCase
from rest_framework.throttling import ScopedRateThrottle

from ngen import media
from ngen.models import (
    Announcement,
    Case,
    Contact,
    EmailMessage,
    Evidence,
    Event,
    Feed,
    Network,
    Priority,
    State,
    Taxonomy,
    Tlp,
    User,
)

from ngen.views.media import PRIVATE_CSP, PUBLIC_CSP
from project.settings import _num_proxies


class MediaTestCase(APITestCase):
    """
    The files under MEDIA_ROOT are no longer public: an evidence file is sent
    to whoever holds a signed link to it, or to a user who may read the event
    or case it belongs to. The team logo stays public.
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
    ]

    @classmethod
    def setUpClass(cls):
        cls.media_root = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.media_root, ignore_errors=True)
        cls.enterClassContext(override_settings(MEDIA_ROOT=cls.media_root))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.get(username="ngen")
        cls.analyst = cls.create_user("analyst", ["view_evidence"])
        cls.outsider = cls.create_user("outsider", [])
        cls.network_admin = cls.create_user("netadmin", ["view_evidence_network_admin"])
        contact = Contact.objects.create(
            name="contact", username="netadmin@ngen.test", type="email"
        )
        contact.users.add(cls.network_admin)
        network = Network.objects.create(cidr="10.10.0.0/16")
        network.contacts.add(contact)

        cls.own_event = cls.create_event("10.10.1.1")
        cls.other_event = cls.create_event("192.168.1.1")
        cls.own_case = Case.objects.create(
            name="own",
            state=State.objects.get(slug="initial"),
            priority=Priority.objects.get(slug="high"),
            tlp=Tlp.objects.get(slug="green"),
            date=timezone.now(),
        )
        cls.own_event.case = cls.own_case
        cls.own_event.save()

        cls.own_evidence = cls.create_evidence(cls.own_event, "own")
        cls.other_evidence = cls.create_evidence(cls.other_event, "other")
        cls.case_evidence = cls.create_evidence(cls.own_case, "case")

        cls.logo = f"{settings.CONSTANCE_FILE_ROOT}/teamlogo.png"
        cls.attachment = f"{settings.EMAIL_ATTACHMENTS_FILE_ROOT}/m1/a.txt"
        cls.odd_attachment = (
            f"{settings.EMAIL_ATTACHMENTS_FILE_ROOT}/m1/informe final 100% ñ.pdf"
        )
        for name, content in [
            (cls.logo, b"logo"),
            (cls.attachment, b"attachment"),
            (cls.odd_attachment, b"pdf"),
        ]:
            path = os.path.join(cls.media_root, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(content)

    @classmethod
    def create_user(cls, username, codenames):
        user = User.objects.create_user(
            username=username, email=f"{username}@ngen.test", password=username
        )
        user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))
        return user

    @classmethod
    def create_event(cls, address):
        return Event.objects.create(
            cidr=address,
            taxonomy=Taxonomy.objects.get(slug="copyright"),
            feed=Feed.objects.get(slug="csirtamericas"),
            tlp=Tlp.objects.get(slug="green"),
            priority=Priority.objects.get(slug="high"),
            reporter=cls.admin,
            date=timezone.now(),
            avoid_auto_merge=True,
        )

    @classmethod
    def create_evidence(cls, related, name):
        return Evidence.objects.create(
            file=SimpleUploadedFile(f"{name}.html", f"<b>{name}</b>".encode()),
            content_type=ContentType.objects.get_for_model(related),
            object_id=related.id,
        )

    def client_for(self, username):
        client = APIClient()
        response = client.post(
            reverse("token-create"),
            {"username": username, "password": username},
            format="json",
        )
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        return client

    def media_url(self, name):
        return f"/api/media/{name}"

    def assertServed(self, response, content, filename):
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(b"".join(response.streaming_content), content)
        self.assertEqual(
            response["Content-Disposition"], f'attachment; filename="{filename}"'
        )

    # Anonymous

    def test_evidence_is_not_served_without_credentials(self):
        # and whether it exists is not told either
        for name in [self.own_evidence.file.name, "evidence/Event/1/none.txt"]:
            with self.subTest(name=name):
                response = self.client.get(self.media_url(name))
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        response = self.client.head(self.media_url(self.own_evidence.file.name))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_the_logo_is_public(self):
        response = self.client.get(self.media_url(self.logo))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(b"".join(response.streaming_content), b"logo")
        self.assertFalse(response["Content-Disposition"].startswith("attachment"))
        self.assertEqual(response["Content-Security-Policy"], PUBLIC_CSP)
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    def test_a_public_svg_is_shown_but_its_scripts_do_not_run(self):
        # an svg is a public resource of the site like any other image, and
        # stays one: what keeps its scripts from running is the policy
        name = f"{settings.CONSTANCE_FILE_ROOT}/logo.svg"
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        with open(os.path.join(self.media_root, name), "wb") as f:
            f.write(svg)
        self.addCleanup(os.remove, os.path.join(self.media_root, name))
        response = self.client.get(self.media_url(name))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(b"".join(response.streaming_content), svg)
        self.assertEqual(response["Content-Type"], "image/svg+xml")
        self.assertTrue(response["Content-Disposition"].startswith("inline"))
        policy = response["Content-Security-Policy"]
        self.assertIn("sandbox", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("script-src", policy)
        self.assertNotIn("allow-scripts", policy)
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    # The public folder and the evidence are kept apart

    def public_files(self):
        public = os.path.join(self.media_root, settings.CONSTANCE_FILE_ROOT)
        return sorted(os.listdir(public))

    def test_evidence_is_never_stored_in_the_public_folder(self):
        # whatever the file is called: the folder comes from the object, and
        # a name that would leave it is refused, not resolved
        event = self.create_event("10.10.1.2")
        before = self.public_files()
        folder = f"evidence/Event/{event.id}/"
        for name in [
            f"../../{settings.CONSTANCE_FILE_ROOT}/teamlogo.png",
            f"../../../{settings.CONSTANCE_FILE_ROOT}/x.png",
            f"/{settings.CONSTANCE_FILE_ROOT}/x.png",
            os.path.join(self.media_root, settings.CONSTANCE_FILE_ROOT, "x.png"),
        ]:
            with self.subTest(name=name):
                evidence = Evidence(
                    content_type=ContentType.objects.get_for_model(event),
                    object_id=event.id,
                )
                try:
                    evidence.file.save(name, ContentFile(b"evidence"), save=False)
                except SuspiciousFileOperation:
                    pass
                else:
                    self.assertTrue(evidence.file.name.startswith(folder))
                    self.assertNotIn("..", evidence.file.name)
                self.assertEqual(self.public_files(), before)
        with open(os.path.join(self.media_root, self.logo), "rb") as f:
            self.assertEqual(f.read(), b"logo")

    def test_evidence_sent_through_the_api_is_not_stored_in_the_public_folder(self):
        # The body is written by hand: the test client would tidy the name of
        # the file before sending it, and this is about a client that does not.
        # What keeps the name in is django (the parser of the request and the
        # check of upload_to): this pins that it stays so for this endpoint
        before = self.public_files()
        known = set(Evidence.objects.values_list("id", flat=True))
        filename = f"../../{settings.CONSTANCE_FILE_ROOT}/teamlogo.png"
        boundary = "ngenboundary"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="evidence"; filename="{filename}"\r\n'
            "Content-Type: image/png\r\n\r\n"
            "evidence\r\n"
            f"--{boundary}--\r\n"
        ).encode()
        response = self.client_for("ngen").generic(
            "PATCH",
            f"/api/event/{self.own_event.id}/",
            body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        created = Evidence.objects.exclude(id__in=known)
        self.assertEqual(created.count(), 1)
        name = created.get().file.name
        self.assertTrue(name.startswith(f"evidence/Event/{self.own_event.id}/"))
        self.assertNotIn("..", name)
        self.assertEqual(self.public_files(), before)
        with open(os.path.join(self.media_root, self.logo), "rb") as f:
            self.assertEqual(f.read(), b"logo")
        # and it is not served to whoever sends no credentials
        response = self.client.get(self.media_url(name))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_link_in_the_public_folder_does_not_hand_out_what_it_points_to(self):
        public = os.path.join(self.media_root, settings.CONSTANCE_FILE_ROOT)
        evidence = os.path.join(self.media_root, self.own_evidence.file.name)
        # to a file, and to the folder the file is in
        os.symlink(evidence, os.path.join(public, "link.html"))
        self.addCleanup(os.remove, os.path.join(public, "link.html"))
        os.symlink(os.path.dirname(evidence), os.path.join(public, "folder"))
        self.addCleanup(os.remove, os.path.join(public, "folder"))
        for name in [
            f"{settings.CONSTANCE_FILE_ROOT}/link.html",
            f"{settings.CONSTANCE_FILE_ROOT}/folder/{os.path.basename(evidence)}",
        ]:
            self.assertFalse(media.MediaFile(name).is_public)
            clients = {"anonymous": self.client, "analyst": self.client_for("analyst")}
            for who, client in clients.items():
                with self.subTest(name=name, who=who):
                    response = client.get(self.media_url(name))
                    self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        # a link that stays in the public folder is a public file like the rest
        os.symlink(os.path.join(public, "teamlogo.png"), os.path.join(public, "l.png"))
        self.addCleanup(os.remove, os.path.join(public, "l.png"))
        response = self.client.get(
            self.media_url(f"{settings.CONSTANCE_FILE_ROOT}/l.png")
        )
        self.assertEqual(b"".join(response.streaming_content), b"logo")

    def test_a_file_removed_while_it_is_asked_for_is_not_found(self):
        own = self.media_url(self.own_evidence.file.name)
        with patch("ngen.views.media.open", side_effect=FileNotFoundError):
            for url in [own, self.media_url(self.logo)]:
                with self.subTest(url=url):
                    response = self.client_for("analyst").get(url)
                    self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_only_who_administers_the_configuration_uploads_the_logo(self):
        url = "/api/constance/upload/team_logo"
        upload = {"file": SimpleUploadedFile("logo.png", b"other")}
        response = self.client.put(url, upload, format="multipart")
        self.assertIn(
            response.status_code,
            [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN],
        )
        for username in ["analyst", "outsider", "netadmin"]:
            with self.subTest(username=username):
                upload = {"file": SimpleUploadedFile("logo.png", b"other")}
                response = self.client_for(username).put(
                    url, upload, format="multipart"
                )
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        with open(os.path.join(self.media_root, self.logo), "rb") as f:
            self.assertEqual(f.read(), b"logo")

    def test_a_public_file_that_is_not_an_image_is_only_downloaded(self):
        name = f"{settings.CONSTANCE_FILE_ROOT}/x.html"
        with open(os.path.join(self.media_root, name), "wb") as f:
            f.write(b"<script>")
        self.addCleanup(os.remove, os.path.join(self.media_root, name))
        response = self.client.get(self.media_url(name))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response["Content-Disposition"], 'attachment; filename="x.html"'
        )

    def test_paths_outside_media_root_and_missing_files_are_not_found(self):
        for name in ["config/../../manage.py", "evidence/none.txt", "../settings.py"]:
            with self.subTest(name=name):
                response = self.client.get(self.media_url(name))
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_private_file_is_not_public_through_the_public_folder(self):
        # the path resolves inside MEDIA_ROOT, but it is not a path the api
        # hands out, so it is not taken for a public one
        evidence = self.own_evidence.file.name
        for name in [
            f"{settings.CONSTANCE_FILE_ROOT}/../{evidence}",
            f"{settings.CONSTANCE_FILE_ROOT}/%2e%2e/{evidence}",
            f"{settings.CONSTANCE_FILE_ROOT}/..%2f{evidence}",
            f"{settings.CONSTANCE_FILE_ROOT}//../{evidence}",
            f"./{evidence}",
        ]:
            with self.subTest(name=name):
                response = self.client.get(self.media_url(name))
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_signed_link_to_a_deleted_file_is_not_found(self):
        name = self.create_evidence(self.other_event, "gone").file.name
        os.remove(os.path.join(self.media_root, name))
        response = self.client.get(
            f"{self.media_url(name)}?{media.SIGNATURE_PARAM}={media.sign(name)}"
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # Signed links

    def test_the_api_hands_out_signed_links_that_serve_the_file(self):
        client = self.client_for("analyst")
        evidence = client.get(f"/api/evidence/{self.own_evidence.id}/").data
        self.assertIn(f"?{media.SIGNATURE_PARAM}=", evidence["file"])
        # the link works without credentials, as the browser opens it
        response = self.client.get(evidence["file"])
        self.assertServed(response, b"<b>own</b>", "own.html")

    def test_a_signature_is_bound_to_its_file_and_expires(self):
        signature = media.sign(self.own_evidence.file.name)
        other = self.media_url(self.other_evidence.file.name)
        response = self.client.get(f"{other}?{media.SIGNATURE_PARAM}={signature}")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

        own = self.media_url(self.own_evidence.file.name)
        for bad in [f"{signature}x", "", "a:b:c", "%ff", "x" * 5000]:
            with self.subTest(signature=bad[:12]):
                response = self.client.get(f"{own}?{media.SIGNATURE_PARAM}={bad}")
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

        # expired: the holder did have access, so they are told to get a new one
        with override_settings(MEDIA_URL_MAX_AGE=-1):
            response = self.client.get(f"{own}?{media.SIGNATURE_PARAM}={signature}")
            self.assertEqual(response.status_code, status.HTTP_410_GONE)
            response = self.client.get(f"{own}?{media.SIGNATURE_PARAM}={signature}x")
            self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_signed_link_answers_head_too(self):
        own = self.media_url(self.own_evidence.file.name)
        signature = media.sign(self.own_evidence.file.name)
        response = self.client.head(f"{own}?{media.SIGNATURE_PARAM}={signature}")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # Credentials

    def test_a_wrong_signature_falls_back_to_the_credentials(self):
        own = self.media_url(self.own_evidence.file.name)
        wrong = (
            f"{own}?{media.SIGNATURE_PARAM}={media.sign(self.own_evidence.file.name)}x"
        )
        response = self.client_for("analyst").get(wrong)
        self.assertServed(response, b"<b>own</b>", "own.html")
        response = self.client_for("outsider").get(wrong)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_stale_token_does_not_hide_a_valid_signature(self):
        # the frontend fetches the file with its token, which may have expired
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer not-a-token")
        own = self.media_url(self.own_evidence.file.name)
        signature = media.sign(self.own_evidence.file.name)
        response = client.get(f"{own}?{media.SIGNATURE_PARAM}={signature}")
        self.assertServed(response, b"<b>own</b>", "own.html")
        # the logo is public whatever is sent with the request
        response = client.get(self.media_url(self.logo))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # without a valid signature it is refused as anywhere else, so that
        # the client renews its token, and the same whether the file exists
        with override_settings(MEDIA_URL_MAX_AGE=-1):
            expired = client.get(f"{own}?{media.SIGNATURE_PARAM}={signature}")
        answers = [
            expired,
            client.get(own),
            client.get(f"{own}?{media.SIGNATURE_PARAM}={signature}x"),
            client.get(self.media_url("evidence/Event/1/none.txt")),
            client.get(self.media_url(self.attachment)),
            client.head(own),
        ]
        for response in answers:
            self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(answers[1].data["code"], "token_not_valid")
        self.assertEqual(answers[1].data, answers[3].data)
        # the other kind of token the api takes
        client.credentials(HTTP_AUTHORIZATION="Token not-a-token")
        for name in [self.own_evidence.file.name, "evidence/Event/1/none.txt"]:
            response = client.get(self.media_url(name))
            self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        # what is under the public folder is found or not, nothing else
        for name in ["none.png", "../" + self.own_evidence.file.name]:
            response = client.get(
                self.media_url(f"{settings.CONSTANCE_FILE_ROOT}/{name}")
            )
            self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_file_is_only_read(self):
        own = self.media_url(self.own_evidence.file.name)
        signed = (
            f"{own}?{media.SIGNATURE_PARAM}={media.sign(self.own_evidence.file.name)}"
        )
        client = self.client_for("ngen")
        for method in ["options", "post", "put", "patch", "delete"]:
            with self.subTest(method=method):
                response = getattr(client, method)(signed)
                self.assertEqual(
                    response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED
                )
        self.assertTrue(
            os.path.isfile(os.path.join(self.media_root, self.own_evidence.file.name))
        )

    def test_an_expired_signature_falls_back_to_the_credentials(self):
        own = self.media_url(self.own_evidence.file.name)
        expired = (
            f"{own}?{media.SIGNATURE_PARAM}={media.sign(self.own_evidence.file.name)}"
        )
        with override_settings(MEDIA_URL_MAX_AGE=-1):
            response = self.client_for("analyst").get(expired)
            self.assertServed(response, b"<b>own</b>", "own.html")
            response = self.client_for("outsider").get(expired)
            self.assertEqual(response.status_code, status.HTTP_410_GONE)

    def test_a_django_session_is_credentials_too(self):
        # the admin and the browsable api log in with a session cookie
        own = self.media_url(self.own_evidence.file.name)
        other = self.media_url(self.other_evidence.file.name)
        for username, name, expected in [
            ("analyst", own, status.HTTP_200_OK),
            ("analyst", self.media_url(self.attachment), status.HTTP_404_NOT_FOUND),
            ("netadmin", own, status.HTTP_200_OK),
            ("netadmin", other, status.HTTP_404_NOT_FOUND),
            ("outsider", own, status.HTTP_404_NOT_FOUND),
        ]:
            with self.subTest(username=username, name=name):
                client = APIClient()
                self.assertTrue(client.login(username=username, password=username))
                response = client.get(name)
                self.assertEqual(response.status_code, expected)
                client.logout()
                response = client.get(name)
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # Asking too often

    # DRF reads the rates once, when it is imported: the table it kept is
    # what has to be patched
    @patch.dict(
        "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
        {"media": "3/min"},
    )
    def test_asking_too_often_is_refused(self):
        cache.clear()
        self.addCleanup(cache.clear)
        own = self.media_url(self.own_evidence.file.name)
        signed = (
            f"{own}?{media.SIGNATURE_PARAM}={media.sign(self.own_evidence.file.name)}"
        )
        # without credentials the count is by address, whatever is asked for:
        # a signed link, a file that is not there, the logo
        for url in [signed, own, self.media_url(self.logo)]:
            response = self.client.get(url)
            self.assertNotEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        for url in [signed, own, self.media_url(self.logo)]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(
                    response.status_code, status.HTTP_429_TOO_MANY_REQUESTS
                )
                self.assertIn("Retry-After", response)
        # another address has a count of its own
        response = self.client.get(signed, REMOTE_ADDR="10.9.9.9")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # and so has a user, counted by account
        client = self.client_for("analyst")
        for _ in range(3):
            self.assertEqual(client.get(own).status_code, status.HTTP_200_OK)
        response = client.get(own)
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_the_evidence_of_an_announcement_follows_its_network(self):
        own_network = Network.objects.get(cidr="10.10.0.0/16")
        other_network = Network.objects.create(cidr="192.168.0.0/16")
        tlp = Tlp.objects.get(slug="green")
        own = self.create_evidence(
            Announcement.objects.create(
                title="own", body="b", tlp=tlp, network=own_network
            ),
            "own-announcement",
        )
        other = self.create_evidence(
            Announcement.objects.create(
                title="other", body="b", tlp=tlp, network=other_network
            ),
            "other-announcement",
        )
        analyst = self.client_for("analyst")
        netadmin = self.client_for("netadmin")
        for client, evidence, expected in [
            (analyst, own, status.HTTP_200_OK),
            (analyst, other, status.HTTP_200_OK),
            (netadmin, own, status.HTTP_200_OK),
            (netadmin, other, status.HTTP_404_NOT_FOUND),
        ]:
            with self.subTest(evidence=evidence.file.name, expected=expected):
                response = client.get(self.media_url(evidence.file.name))
                self.assertEqual(response.status_code, expected)

    def test_a_user_who_may_view_evidence_downloads_any_evidence(self):
        client = self.client_for("analyst")
        for evidence in [self.own_evidence, self.other_evidence, self.case_evidence]:
            with self.subTest(evidence=evidence.file.name):
                response = client.get(self.media_url(evidence.file.name))
                self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_a_user_without_the_permission_is_refused(self):
        # as not found: whether the file exists is not told either
        client = self.client_for("outsider")
        for name in [self.own_evidence.file.name, self.attachment]:
            with self.subTest(name=name):
                response = client.get(self.media_url(name))
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_network_admin_downloads_only_the_evidence_of_their_networks(self):
        client = self.client_for("netadmin")
        for evidence, expected in [
            (self.own_evidence, status.HTTP_200_OK),
            (self.case_evidence, status.HTTP_200_OK),
            (self.other_evidence, status.HTTP_404_NOT_FOUND),
        ]:
            with self.subTest(evidence=evidence.file.name):
                response = client.get(self.media_url(evidence.file.name))
                self.assertEqual(response.status_code, expected)
        response = client.get(self.media_url(self.attachment))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_email_attachments_need_the_email_permission(self):
        self.create_user("mailreader", ["view_emailmessage"])
        client = self.client_for("mailreader")
        response = client.get(self.media_url(self.attachment))
        self.assertServed(response, b"attachment", "a.txt")
        self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_who_may_see_an_email_may_download_its_attachments_and_nobody_else(self):
        # One permission for both: the answer to reading the email and the
        # answer to downloading its attachment go together, whoever asks
        call_command("loaddata", "group", verbosity=0)
        message = EmailMessage.objects.create(
            message_id="<attachment@ngen.test>",
            subject="with attachment",
            senders=[{"name": "s", "email": "s@ngen.test"}],
            recipients=[{"name": "r", "email": "r@ngen.test"}],
            date=timezone.now(),
            body="b",
            status="sent",
            attachments=[{"name": "a.txt", "file": self.attachment}],
        )
        users = {
            "anonymous": None,
            "outsider": self.outsider,
            "evidence only": self.analyst,
            "network admin evidence only": self.network_admin,
            "email only": self.create_user("mailonly", ["view_emailmessage"]),
            "email without view": self.create_user(
                "mailwriter", ["change_emailmessage", "delete_emailmessage"]
            ),
        }
        for group in Group.objects.all():
            user = self.create_user(f"group{group.pk}", [])
            user.groups.add(group)
            users[f"group {group.name}"] = user
        self.assertEqual(Group.objects.count(), 4)
        seen = set()
        for who, user in users.items():
            with self.subTest(who=who):
                client = self.client_for(user.username) if user else self.client
                email = client.get(f"/api/emailmessage/{message.id}/")
                download = client.get(self.media_url(self.attachment))
                may_view = bool(user) and user.has_perm("ngen.view_emailmessage")
                self.assertEqual(email.status_code == status.HTTP_200_OK, may_view)
                self.assertEqual(download.status_code == status.HTTP_200_OK, may_view)
                if may_view:
                    self.assertEqual(
                        email.data["attachments"][0]["file"], self.attachment
                    )
                    self.assertEqual(
                        b"".join(download.streaming_content), b"attachment"
                    )
                else:
                    self.assertEqual(download.status_code, status.HTTP_404_NOT_FOUND)
                seen.add(may_view)
        # both answers were given, or the test says nothing
        self.assertEqual(seen, {True, False})

    def test_a_name_with_spaces_and_unicode_is_served_as_is(self):
        self.create_user("mailreader2", ["view_emailmessage"])
        client = self.client_for("mailreader2")
        response = client.get(self.media_url(self.odd_attachment))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(b"".join(response.streaming_content), b"pdf")
        self.assertEqual(
            response["Content-Disposition"],
            "attachment; filename*=utf-8''informe%20final%20100%25%20%C3%B1.pdf",
        )
        with override_settings(MEDIA_X_ACCEL_REDIRECT=True):
            response = client.get(self.media_url(self.odd_attachment))
        self.assertEqual(
            response["X-Accel-Redirect"],
            "/protected-media/"
            f"{settings.EMAIL_ATTACHMENTS_FILE_ROOT}/m1/informe%20final%20100%25%20%C3%B1.pdf",
        )

    # Behind nginx

    def ident(self, num_proxies, forwarded=None):
        extra = {"REMOTE_ADDR": "172.18.0.2"}
        if forwarded:
            extra["HTTP_X_FORWARDED_FOR"] = forwarded
        request = APIRequestFactory().get("/api/media/x", **extra)
        rest_framework = {**settings.REST_FRAMEWORK, "NUM_PROXIES": num_proxies}
        with override_settings(REST_FRAMEWORK=rest_framework):
            return ScopedRateThrottle().get_ident(request)

    def test_an_anonymous_client_is_counted_by_the_address_the_proxy_appended(self):
        # The limits of the requests without credentials count by address:
        # the one that many proxies from the end of X-Forwarded-For, which is
        # the part of the header the client does not write
        forged = "6.6.6.6, 1.2.3.4, 10.0.0.9"
        # one proxy, the nginx of the stack: the address it appended
        self.assertEqual(self.ident(1, forged), "10.0.0.9")
        # another proxy in front of it: the address that one appended
        self.assertEqual(self.ident(2, forged), "1.2.3.4")
        # no proxy: the header is whatever the client sent, and is ignored
        self.assertEqual(self.ident(0, forged), "172.18.0.2")
        # no header: the address of the connection, whatever the setting
        for num_proxies in [0, 1, 2]:
            self.assertEqual(self.ident(num_proxies), "172.18.0.2")

    def test_the_stack_counts_one_proxy_unless_told_otherwise(self):
        # what the throttles read is what the environment said
        self.assertEqual(settings.REST_FRAMEWORK["NUM_PROXIES"], settings.NUM_PROXIES)
        for value, expected in [(None, 1), ("", 1), (" ", 1), ("0", 0), ("2", 2)]:
            with self.subTest(value=value):
                env = {} if value is None else {"NGEN_NUM_PROXIES": value}
                with patch.dict(os.environ, env):
                    if value is None:
                        os.environ.pop("NGEN_NUM_PROXIES", None)
                    self.assertEqual(_num_proxies(), expected)
        for value in ["-1", "one", "1.5", "1,2"]:
            with self.subTest(value=value):
                with patch.dict(os.environ, {"NGEN_NUM_PROXIES": value}):
                    with self.assertRaises(ImproperlyConfigured):
                        _num_proxies()

    @override_settings(MEDIA_X_ACCEL_REDIRECT=True)
    def test_nginx_sends_the_file_when_asked_to(self):
        client = self.client_for("analyst")
        response = client.get(self.media_url(self.own_evidence.file.name))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response["X-Accel-Redirect"],
            f"/protected-media/{self.own_evidence.file.name}",
        )
        self.assertEqual(response["Content-Type"], "text/html")
        self.assertEqual(
            response["Content-Disposition"], 'attachment; filename="own.html"'
        )
        self.assertEqual(response.content, b"")
        self.assertEqual(response["Content-Security-Policy"], PRIVATE_CSP)
        # the public file is still sent by the application
        response = self.client.get(self.media_url(self.logo))
        self.assertNotIn("X-Accel-Redirect", response)
        self.assertEqual(b"".join(response.streaming_content), b"logo")
