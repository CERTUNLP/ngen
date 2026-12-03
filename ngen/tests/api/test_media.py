import os
import shutil
import tempfile

from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from ngen import media
from ngen.models import (
    Announcement,
    Case,
    Contact,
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

    def test_a_public_file_that_is_not_an_image_is_only_downloaded(self):
        name = f"{settings.CONSTANCE_FILE_ROOT}/x.html"
        with open(os.path.join(self.media_root, name), "wb") as f:
            f.write(b"<script>")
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

    def test_an_anonymous_client_is_counted_by_the_address_the_proxy_appended(self):
        # The throttle of the signed links counts by address: behind the nginx
        # of the stack the client is the last address of X-Forwarded-For, so a
        # client cannot pick a bucket of its own by sending the header
        from rest_framework.test import APIRequestFactory
        from rest_framework.throttling import ScopedRateThrottle

        request = APIRequestFactory().get(
            "/api/media/x",
            HTTP_X_FORWARDED_FOR="1.2.3.4, 10.0.0.9",
            REMOTE_ADDR="172.18.0.2",
        )
        self.assertEqual(ScopedRateThrottle().get_ident(request), "10.0.0.9")
        bare = APIRequestFactory().get("/api/media/x", REMOTE_ADDR="172.18.0.2")
        self.assertEqual(ScopedRateThrottle().get_ident(bare), "172.18.0.2")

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
        # the public file is still sent by the application
        response = self.client.get(self.media_url(self.logo))
        self.assertNotIn("X-Accel-Redirect", response)
        self.assertEqual(b"".join(response.streaming_content), b"logo")
