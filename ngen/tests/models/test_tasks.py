from constance.test import override_config
from django.test import TestCase, override_settings
from django.utils import timezone
from django.core import mail
from unittest.mock import patch, MagicMock
from django.db import DatabaseError

from ngen import tasks
from ngen.models import (
    Tlp,
    Priority,
    Taxonomy,
    Event,
    Feed,
    State,
    Case,
    CaseTemplate,
    User,
    Contact,
    Playbook,
    Network,
    NetworkEntity,
    Task,
)
from ngen.models.email_message import EmailMessage
from ngen.tests.test_helpers import use_test_email_env
from ngen.tests.mailer.test_email_client import (
    FakeImboxMessage,
    RETURNED_MESSAGE,
    _client,
    _dsn,
)

CELERY_EAGER = override_settings(CELERY_TASK_ALWAYS_EAGER=True)


class TasksTestCase(TestCase):
    fixtures = [
        "tests/priority.json",
        "tests/tlp.json",
        "tests/user.json",
        "tests/state.json",
        "tests/edge.json",
        "tests/feed.json",
        "tests/taxonomy.json",
        "tests/case_template.json",
        "tests/contact.json",
        "tests/network_entity.json",
        "tests/network.json",
        "tests/playbook.json",
    ]

    @classmethod
    def setUpTestData(cls):
        cls.priority = Priority.objects.get(name="High")
        cls.tlp = Tlp.objects.get(name="Green")
        cls.state = State.objects.get(name="Open")
        cls.case_template = CaseTemplate.objects.get(pk=1)
        cls.taxonomy = Taxonomy.objects.create(
            type="incident", name="Phising", slug="phising"
        )
        cls.feed = Feed.objects.get(slug="shodan", name="Shodan")
        cls.user = User.objects.create(
            username="test",
            password="test",
            email="test@ngen.test",
            priority=cls.priority,
        )
        cls.contact = Contact.objects.get(pk=1)
        cls.network_entity = NetworkEntity.objects.get(pk=1)
        cls.network = Network.objects.get(pk=1)

        cls.playbook = Playbook.objects.get(pk=1)
        cls.task_obj = Task.objects.create(
            name="Test task",
            description="Test description",
            playbook=cls.playbook,
            priority=cls.priority,
        )

        cls.event = Event.objects.create(
            domain="test.unlp.edu.ar",
            taxonomy=cls.taxonomy,
            feed=cls.feed,
            tlp=cls.tlp,
            reporter=cls.user,
            network=cls.network,
        )

    def _create_case(self, **kwargs):
        case_kwargs = {
            "priority": self.priority,
            "state": self.state,
            "tlp": self.tlp,
        }
        case_kwargs.update(kwargs)
        case = Case.objects.create(**case_kwargs)
        case.events.add(self.event)
        return case


class TestAttendCases(TasksTestCase):
    def test_no_cases_to_attend(self):
        result = tasks.attend_cases()
        self.assertIsNone(result)

    @override_config(CASE_DEFAULT_LIFECYCLE="auto_open")
    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @CELERY_EAGER
    def test_case_with_auto_open_lifecycle(self, mock_backend):
        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        case = self._create_case(lifecycle="auto_open")
        Case.objects.filter(pk=case.pk).update(
            created=timezone.now() - timezone.timedelta(minutes=60)
        )
        case.refresh_from_db()

        tasks.attend_cases()
        case.refresh_from_db()
        self.assertIsNotNone(case.attend_date)


class TestSolveCases(TasksTestCase):
    def test_no_cases_to_solve(self):
        result = tasks.solve_cases()
        self.assertIsNone(result)


class TestCaseRenotification(TasksTestCase):
    def test_no_cases_to_renotify(self):
        result = tasks.case_renotification()
        self.assertIsNone(result)


class TestContactSummary(TasksTestCase):
    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @override_config(SUMMARY_TLP="red")
    @override_config(TEAM_NAME="TEAM")
    @override_config(TEAM_EMAIL="team@ngen.com")
    @override_config(NGEN_LANG="en")
    @CELERY_EAGER
    def test_contact_summary_with_email(self, mock_backend):
        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        contact = Contact.objects.create(
            username="testuser@test.com",
            type="email",
            name="Test User",
            priority=self.priority,
        )

        self._create_case(lifecycle="manual")

        result = tasks.contact_summary(contact_usernames=["testuser@test.com"], days=7)
        self.assertIsNone(result)

    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @override_config(SUMMARY_TLP="none")
    @override_config(TEAM_NAME="TEAM")
    @override_config(NGEN_LANG="en")
    @CELERY_EAGER
    def test_contact_summary_tlp_none(self, mock_backend):
        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        result = tasks.contact_summary(contact_ids=[], days=7)
        self.assertIsNone(result)

    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @override_config(SUMMARY_TLP="red")
    @override_config(TEAM_NAME="TEAM")
    @override_config(TEAM_EMAIL="team@ngen.com")
    @override_config(NGEN_LANG="en")
    @CELERY_EAGER
    def test_contact_summary_skips_contacts_without_cases(self, mock_backend):
        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        Contact.objects.create(
            username="nocases@test.com",
            type="email",
            name="No Cases",
            priority=self.priority,
        )

        with self.assertLogs("ngen.tasks", level="INFO") as log_capture:
            tasks.contact_summary(contact_usernames=["nocases@test.com"], days=7)

        logged = "\n".join(log_capture.output)
        self.assertIn("skipped=1", logged)
        self.assertIn("sent=0", logged)

    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @override_config(SUMMARY_TLP="red")
    @override_config(TEAM_NAME="TEAM")
    @override_config(TEAM_EMAIL="team@ngen.com")
    @override_config(NGEN_LANG="en")
    @CELERY_EAGER
    def test_contact_summary_filters_by_priority(self, mock_backend):
        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        network_with_contact = Network.objects.get(pk=4)
        contact = Contact.objects.get(pk=1)

        high_priority = Priority.objects.get(slug="high")
        low_priority = Priority.objects.get(slug="low")

        event1 = Event.objects.create(
            domain="a.unlp.edu.ar",
            taxonomy=self.taxonomy,
            feed=self.feed,
            tlp=self.tlp,
            reporter=self.user,
            network=network_with_contact,
        )
        case_high = self._create_case(priority=high_priority, lifecycle="manual")
        case_high.events.add(event1)

        event2 = Event.objects.create(
            domain="b.unlp.edu.ar",
            taxonomy=self.taxonomy,
            feed=self.feed,
            tlp=self.tlp,
            reporter=self.user,
            network=network_with_contact,
        )
        case_low = self._create_case(priority=low_priority, lifecycle="manual")
        case_low.events.add(event2)

        tasks.contact_summary(
            contact_usernames=[contact.username],
            days=7,
            priorities=["high"],
        )

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertIn("Priority filter: High", email.body)
        self.assertNotIn("Low", email.body)


class TestCreateCasesForMatchingEvents(TasksTestCase):
    @CELERY_EAGER
    def test_no_matching_events(self):
        result = tasks.create_cases_for_matching_events(self.case_template.id)
        self.assertIsNone(result)


class TestExportEventsForEmailTask(TasksTestCase):
    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @override_config(SUMMARY_TLP="red")
    @override_config(TEAM_NAME="TEAM")
    @override_config(TEAM_EMAIL="team@ngen.com")
    @override_config(NGEN_LANG="en")
    @CELERY_EAGER
    def test_contact_not_found(self, mock_backend):
        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        result = tasks.export_events_for_email_task("nonexistent@test.com", days=7)
        self.assertEqual(result["status"], "error")


class TestRetestEventKintun(TasksTestCase):
    @CELERY_EAGER
    def test_event_not_found(self):
        result = tasks.retest_event_kintun(99999)
        self.assertIsInstance(result, dict)
        self.assertIn("error", result)


class TestInternalAddressInfo(TasksTestCase):
    @CELERY_EAGER
    def test_domain_not_found(self):
        result = tasks.internal_address_info("nonexistent.domain.test")
        self.assertIsInstance(result, dict)
        self.assertIn("query", result)

    @CELERY_EAGER
    def test_ip_not_found(self):
        result = tasks.internal_address_info("192.168.255.255")
        self.assertIsInstance(result, dict)


class TestWhoisLookup(TasksTestCase):
    @CELERY_EAGER
    def test_basic_lookup(self):
        result = tasks.whois_lookup("8.8.8.8")
        self.assertIsInstance(result, dict)
        self.assertIn("ngen", result)


class TestAsyncSendEmail(TasksTestCase):
    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @CELERY_EAGER
    def test_no_email_message_id(self, mock_backend):
        result = tasks.async_send_email(0)
        self.assertEqual(result["status"], "error")

    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @CELERY_EAGER
    def test_email_message_not_found(self, mock_backend):
        with self.assertRaises(Exception):
            tasks.async_send_email(99999)

    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @CELERY_EAGER
    def test_send_email_success(self, mock_backend):
        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        email_message = EmailMessage.objects.create(
            root_message_id="<test@ngen.com>",
            message_id="<test@ngen.com>",
            senders=[{"name": "test", "email": "test@ngen.com"}],
            recipients=[{"name": "to", "email": "to@test.com"}],
            subject="Test subject",
            body="Test body",
        )

        result = tasks.async_send_email(email_message.id)
        self.assertEqual(result["status"], "success")
        self.assertEqual(len(mail.outbox), 1)

    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @CELERY_EAGER
    @patch("ngen.tasks.async_send_email.retry")
    def test_send_failure_triggers_retry(self, mock_retry, mock_backend):
        mock_conn = MagicMock()
        mock_conn.send_messages.side_effect = Exception("SMTP error")
        mock_backend.return_value = mock_conn

        email_message = EmailMessage.objects.create(
            root_message_id="<fail@ngen.com>",
            message_id="<fail@ngen.com>",
            senders=[{"name": "test", "email": "test@ngen.com"}],
            recipients=[{"name": "to", "email": "to@test.com"}],
            subject="Fail test",
            body="Test body",
        )

        tasks.async_send_email(email_message.id)
        email_message.refresh_from_db()
        self.assertNotEqual(email_message.status, "failed")
        self.assertEqual(email_message.retry_count, 1)
        self.assertIsNotNone(email_message.last_error)
        mock_retry.assert_called_once()


class TestRetrieveEmails(TasksTestCase):
    def test_no_config_returns_error(self):
        with override_config(
            EMAIL_HOST="",
            EMAIL_USERNAME="",
            EMAIL_PASSWORD="",
        ):
            result = tasks.retrieve_emails()
            self.assertEqual(result["status"], "error")

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_connection_refused_handled(self, mock_client):
        mock_client.side_effect = ConnectionRefusedError("refused")
        result = tasks.retrieve_emails()
        self.assertEqual(result["status"], "error")

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_timeout_handled(self, mock_client):
        mock_client.side_effect = TimeoutError("timed out")
        result = tasks.retrieve_emails()
        self.assertEqual(result["status"], "error")

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_dedup_against_existing_and_within_batch(self, mock_client):
        """
        A Message-ID already stored (e.g. a notification the app itself sent and
        that came back through the alias) is not duplicated, and a message that
        appears twice in the same fetch is stored once. Every fetched message is
        marked read so nothing is re-fetched.
        """
        instance = mock_client.return_value
        EmailMessage.objects.create(
            root_message_id="<dup@x>",
            message_id="<dup@x>",
            subject="already stored",
            senders=[],
            recipients=[],
            body="x",
            status="sent",
        )
        unread = [("1", MagicMock()), ("2", MagicMock()), ("3", MagicMock())]
        instance.fetch_unread_emails.return_value = unread
        instance.map_emails.return_value = [
            EmailMessage(
                root_message_id="<new@x>", message_id="<new@x>", subject="new",
                senders=[], recipients=[], body="b", status="sent",
            ),
            EmailMessage(
                root_message_id="<dup@x>", message_id="<dup@x>", subject="dup-existing",
                senders=[], recipients=[], body="b", status="sent",
            ),
            EmailMessage(
                root_message_id="<new@x>", message_id="<new@x>", subject="new-again",
                senders=[], recipients=[], body="b", status="sent",
            ),
        ]

        result = tasks.retrieve_emails()

        self.assertEqual(result["status"], "success")
        # existing Message-ID is not duplicated
        self.assertEqual(EmailMessage.objects.filter(message_id="<dup@x>").count(), 1)
        # new Message-ID stored once despite appearing twice in the batch
        self.assertEqual(EmailMessage.objects.filter(message_id="<new@x>").count(), 1)
        # all fetched messages marked read (no re-fetch / stall loop)
        instance.mark_emails_as_read.assert_called_once_with(unread)
        # attachments are written only for the record we actually keep, never for
        # the duplicates (so a discarded copy can't overwrite a retained file).
        self.assertEqual(instance.persist_attachments.call_count, 1)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    @patch("ngen.tasks._try_advisory_lock", return_value=False)
    def test_skips_when_another_run_holds_the_lock(self, _lock, mock_client):
        """Overlapping runs must not both fetch the same still-UNSEEN batch."""
        result = tasks.retrieve_emails()
        self.assertEqual(result["status"], "skipped")
        # We never even connect / fetch when the lock is held elsewhere.
        mock_client.assert_not_called()

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    @patch("ngen.tasks._advisory_unlock", wraps=tasks._advisory_unlock)
    def test_lock_released_when_imap_logout_fails(self, unlock, mock_client):
        instance = mock_client.return_value
        instance.fetch_unread_emails.return_value = []
        instance.logout.side_effect = OSError("connection reset")

        result = tasks.retrieve_emails()

        self.assertEqual(result["status"], "success")
        unlock.assert_called_once_with(tasks.RETRIEVE_EMAILS_LOCK_KEY)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_one_row_rejected_by_db_does_not_block_the_batch(self, mock_client):
        """
        If the database rejects a row, the rest are still stored, the bad one is
        kept as a viewable error record and the batch is marked read.
        """
        instance = mock_client.return_value
        unread = [("1", MagicMock()), ("2", MagicMock())]
        instance.fetch_unread_emails.return_value = unread
        instance.map_emails.return_value = [
            EmailMessage(
                root_message_id="<ok@x>", message_id="<ok@x>", subject="ok",
                senders=[], recipients=[], body="b", status="sent",
            ),
            EmailMessage(
                # varchar(255) overflow -> DataError on insert
                root_message_id="<caseroot@x>", parent_message_id="<p@x>",
                references=["<caseroot@x>", "<mid@x>", "<p@x>"],
                message_id="<toolong@x>",
                subject="s" * 300, senders=[], recipients=[], body="b", status="sent",
            ),
        ]

        result = tasks.retrieve_emails()

        self.assertEqual(result["status"], "success")
        self.assertTrue(EmailMessage.objects.filter(message_id="<ok@x>").exists())
        placeholder = EmailMessage.objects.get(message_id="<toolong@x>")
        self.assertEqual(placeholder.root_message_id, "<caseroot@x>")
        # References keep the case root first, so replies to the placeholder
        # stay in the case conversation.
        self.assertEqual(placeholder.references, ["<caseroot@x>", "<p@x>"])
        self.assertTrue(placeholder.last_error)
        instance.mark_emails_as_read.assert_called_once_with(unread)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_batch_stays_unread_when_nothing_can_be_stored(self, mock_client):
        """
        If even the error record cannot be stored (e.g. database down), the
        failure propagates and the batch is not marked read, so it is retried.
        """
        instance = mock_client.return_value
        unread = [("1", MagicMock())]
        instance.fetch_unread_emails.return_value = unread
        instance.map_emails.return_value = [
            EmailMessage(
                root_message_id="<r@x>", message_id="<r@x>", subject="s",
                senders=[], recipients=[], body="b", status="sent",
            ),
        ]

        with patch.object(
            EmailMessage.objects, "bulk_create", side_effect=DatabaseError("down")
        ), patch.object(EmailMessage, "save", side_effect=DatabaseError("down")):
            with self.assertRaises(DatabaseError):
                tasks.retrieve_emails()

        instance.mark_emails_as_read.assert_not_called()

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_error_record_is_stored_and_marked_read(self, mock_client):
        """A placeholder error record (unparseable mail) is persisted, not dropped."""
        instance = mock_client.return_value
        unread = [("1", MagicMock())]
        instance.fetch_unread_emails.return_value = unread
        instance.map_emails.return_value = [
            EmailMessage(
                root_message_id="<err@x>",
                message_id="<err@x>",
                subject="[ngen] mensaje entrante no legible",
                senders=[],
                recipients=[],
                body="no legible",
                status="sent",
                last_error="boom",
            ),
        ]

        tasks.retrieve_emails()

        stored = EmailMessage.objects.get(message_id="<err@x>")
        self.assertEqual(stored.last_error, "boom")
        instance.mark_emails_as_read.assert_called_once_with(unread)

    SENDER = [{"name": "username", "email": "test@ngen.com"}]  # use_test_email_env

    def _bounce(self, original_id, failures, message_id="<bounce@mta>"):
        bounce = EmailMessage(
            root_message_id=message_id, message_id=message_id,
            subject="Undelivered Mail Returned to Sender",
            senders=[{"name": "", "email": "MAILER-DAEMON@mta"}],
            recipients=[{"name": "", "email": "incidentes@x"}],
            body="b", status="sent", is_bounce=True,
        )
        bounce._bounced_message_id = original_id
        bounce._bounce_failures = [
            {"recipient": r, "detail": d} for r, d in (f.split(": ", 1) for f in failures)
        ]
        return bounce

    def _report(self, message_id="<report@x>", to=("a@fac1", "b@fac1"), **fields):
        return EmailMessage.objects.create(
            root_message_id=fields.pop("root_message_id", message_id),
            message_id=message_id,
            subject="[CERTUNLP] Case ID: 1",
            senders=fields.pop("senders", self.SENDER),
            recipients=[{"name": "", "email": e} for e in to],
            body="report", status="sent", **fields,
        )

    def _fetch(self, mock_client, *bounces):
        instance = mock_client.return_value
        unread = [(str(i), MagicMock()) for i, _ in enumerate(bounces)]
        instance.fetch_unread_emails.return_value = unread
        instance.map_emails.return_value = list(bounces)
        tasks.retrieve_emails()
        return instance, unread

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_bounce_is_threaded_under_the_returned_message(self, mock_client):
        """
        A bounce lands in the conversation of the message it reports on (and so
        in its case), and the failure is noted on that message without changing
        its status.
        """
        original = self._report(
            root_message_id="<case-root@x>",
            parent_message_id="<prev@x>",
            references=["<case-root@x>", "<prev@x>"],
            to=("soporte@fac.example.org",),
        )
        failure = "soporte@fac.example.org: 5.7.1 smtp; 554 5.7.1 clamav: virus found"

        instance, unread = self._fetch(mock_client, self._bounce("<report@x>", [failure]))

        bounce = EmailMessage.objects.get(message_id="<bounce@mta>")
        self.assertTrue(bounce.is_bounce)
        self.assertEqual(bounce.root_message_id, "<case-root@x>")
        self.assertEqual(bounce.parent_message_id, "<report@x>")
        self.assertEqual(bounce.references, ["<case-root@x>", "<prev@x>", "<report@x>"])
        self.assertIn(bounce, EmailMessage.get_message_thread_by("<case-root@x>"))

        original.refresh_from_db()
        self.assertEqual(original.status, "sent")
        self.assertEqual(original.last_error, "Bounce <bounce@mta>: " + failure)
        instance.mark_emails_as_read.assert_called_once_with(unread)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_bounce_of_a_first_report_starts_from_its_root(self, mock_client):
        """The first report of a case is its own root and has no References."""
        self._report(references=[])

        self._fetch(mock_client, self._bounce("<report@x>", []))

        bounce = EmailMessage.objects.get(message_id="<bounce@mta>")
        self.assertEqual(bounce.root_message_id, "<report@x>")
        self.assertEqual(bounce.parent_message_id, "<report@x>")
        self.assertEqual(bounce.references, ["<report@x>"])
        # a delay notice (no failed recipient) leaves no error on the original
        self.assertIsNone(EmailMessage.objects.get(message_id="<report@x>").last_error)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_bounce_of_an_unknown_message_is_stored_as_is(self, mock_client):
        self._fetch(mock_client, self._bounce("<not-ours@x>", ["a@b: 5.1.1"]))

        bounce = EmailMessage.objects.get(message_id="<bounce@mta>")
        self.assertEqual(bounce.root_message_id, "<bounce@mta>")
        self.assertIsNone(bounce.parent_message_id)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_forged_failures_are_not_noted(self, mock_client):
        """
        Anyone can send something shaped like a bounce: a failure is noted only
        for a message ngen sent and for a recipient it was sent to. The bounce
        still joins the thread, like any other reply would.
        """
        self._report(to=("a@fac1",))
        self._report(
            message_id="<inbound@x>",
            senders=[{"name": "", "email": "admin@fac1"}],
            to=("test@ngen.com",),
        )

        self._fetch(
            mock_client,
            self._bounce("<report@x>", ["stranger@evil: 5.1.1 user unknown"], "<b1@mta>"),
            self._bounce("<inbound@x>", ["test@ngen.com: 5.1.1 user unknown"], "<b2@mta>"),
        )

        self.assertIsNone(EmailMessage.objects.get(message_id="<report@x>").last_error)
        self.assertIsNone(EmailMessage.objects.get(message_id="<inbound@x>").last_error)
        self.assertEqual(
            EmailMessage.objects.get(message_id="<b1@mta>").parent_message_id, "<report@x>"
        )

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_several_bounces_of_one_message_are_all_kept(self, mock_client):
        """
        A report to several recipients can come back in several bounces, in the
        same fetch or in later ones: every failure stays on the original, none
        overwrites another, and a very long one cannot push the rest out.
        """
        self._report(to=("a@fac1", "B@FAC1", "c@fac2", "d@fac3"))
        self._fetch(
            mock_client,
            self._bounce("<report@x>", ["a@fac1: 5.7.1 virus found", "b@fac1: 5.1.1 unknown user"],
                         "<b1@mta>"),
            self._bounce("<report@x>", ["c@fac2: 5.2.2 " + "x" * 5000], "<b2@mta>"),
        )
        self._fetch(mock_client, self._bounce("<report@x>", ["d@fac3: 5.7.515 access denied"], "<b3@mta>"))

        notes = EmailMessage.objects.get(message_id="<report@x>").last_error.split("\n")
        self.assertEqual(len(notes), 3)
        self.assertEqual(notes[0], "Bounce <b1@mta>: a@fac1: 5.7.1 virus found; b@fac1: 5.1.1 unknown user")
        self.assertTrue(notes[1].startswith("Bounce <b2@mta>: c@fac2"))
        self.assertEqual(len(notes[1]), tasks.BOUNCE_NOTE_MAX)
        self.assertEqual(notes[2], "Bounce <b3@mta>: d@fac3: 5.7.515 access denied")

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    @patch("ngen.tasks.BOUNCE_NOTES_PER_MESSAGE", 2)
    def test_bounce_notes_per_message_are_bounded(self, mock_client):
        self._report(to=("a@fac1",), last_error="earlier send error")
        self._fetch(
            mock_client,
            *[self._bounce("<report@x>", ["a@fac1: 5.1.1"], f"<b{i}@mta>") for i in range(4)],
        )

        notes = EmailMessage.objects.get(message_id="<report@x>").last_error.split("\n")
        self.assertEqual(notes, ["earlier send error", "Bounce <b0@mta>: a@fac1: 5.1.1",
                                 "Bounce <b1@mta>: a@fac1: 5.1.1"])
        # the bounces themselves are all stored and threaded
        self.assertEqual(EmailMessage.objects.filter(parent_message_id="<report@x>").count(), 4)
        # the notes over the limit are dropped, not retried on every run
        self.assertFalse(EmailMessage.objects.filter(pending_bounce_note__isnull=False).exists())

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_note_is_appended_to_the_current_value(self, mock_client):
        """
        The original is re-read under lock before appending: a value written
        meanwhile by another task is kept, not overwritten with a stale copy.
        """
        original = self._report(to=("a@fac1",))
        real_thread = tasks._thread_bounces

        def thread_then_concurrent_write(messages):
            threaded = real_thread(messages)
            EmailMessage.objects.filter(pk=original.pk).update(last_error="written meanwhile")
            return threaded

        with patch("ngen.tasks._thread_bounces", side_effect=thread_then_concurrent_write):
            self._fetch(mock_client, self._bounce("<report@x>", ["a@fac1: 5.1.1"]))

        original.refresh_from_db()
        self.assertEqual(original.last_error, "written meanwhile\nBounce <bounce@mta>: a@fac1: 5.1.1")

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_duplicate_bounce_is_stored_and_noted_once(self, mock_client):
        self._report(to=("a@fac1",))
        mock_client.return_value.map_emails.side_effect = lambda _: [
            self._bounce("<report@x>", ["a@fac1: 5.1.1"])
        ]
        mock_client.return_value.fetch_unread_emails.return_value = [("1", MagicMock())]

        tasks.retrieve_emails()
        tasks.retrieve_emails()  # same bounce fetched again: de-duplicated

        original = EmailMessage.objects.get(message_id="<report@x>")
        self.assertEqual(original.last_error.count("<bounce@mta>"), 1)
        self.assertEqual(EmailMessage.objects.filter(message_id="<bounce@mta>").count(), 1)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_threaded_bounce_kept_as_placeholder_stays_in_the_thread(self, mock_client):
        """If the database rejects the bounce row, its error record keeps the thread."""
        self._report(root_message_id="<case-root@x>", to=("a@fac1",))
        bounce = self._bounce("<report@x>", ["a@fac1: 5.1.1"])
        bounce.subject = "s" * 300  # varchar(255) overflow -> DataError on insert

        self._fetch(mock_client, bounce)

        stored = EmailMessage.objects.get(message_id="<bounce@mta>")
        self.assertEqual(stored.root_message_id, "<case-root@x>")
        self.assertEqual(stored.parent_message_id, "<report@x>")
        self.assertTrue(stored.is_bounce)  # still never replied to
        self.assertTrue(stored.last_error)
        # and its failure is still noted on the report
        self.assertIsNone(stored.pending_bounce_note)
        self.assertEqual(
            EmailMessage.objects.get(message_id="<report@x>").last_error,
            "Bounce <bounce@mta>: a@fac1: 5.1.1",
        )

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_failure_at_a_forwarding_alias_is_noted(self, mock_client):
        """We sent to an alias that forwarded elsewhere; the DSN names both."""
        self._report(to=("soporte@fac1",))
        bounce = self._bounce("<report@x>", [])
        bounce._bounce_failures = [
            {"recipient": "juan@gmail.example", "original_recipient": "soporte@fac1", "detail": "5.1.1"}
        ]

        self._fetch(mock_client, bounce)

        self.assertEqual(
            EmailMessage.objects.get(message_id="<report@x>").last_error,
            "Bounce <bounce@mta>: soporte@fac1 (-> juan@gmail.example): 5.1.1",
        )

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_note_goes_to_the_copy_ngen_sent(self, mock_client):
        """
        Before inbound de-duplication a sent message could be stored twice (the
        copy that came back through the alias): the note goes to ngen's copy.
        """
        echo = self._report(senders=[{"name": "", "email": "incidentes@x"}], to=("a@fac1",))
        sent = self._report(to=("a@fac1",))
        self.assertLess(echo.created, sent.created)

        self._fetch(mock_client, self._bounce("<report@x>", ["a@fac1: 5.1.1"]))

        echo.refresh_from_db()
        sent.refresh_from_db()
        self.assertIsNone(echo.last_error)
        self.assertEqual(sent.last_error, "Bounce <bounce@mta>: a@fac1: 5.1.1")

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_original_deleted_meanwhile_does_not_fail_the_run(self, mock_client):
        original = self._report(to=("a@fac1",))
        real_thread = tasks._thread_bounces

        def thread_then_delete(messages):
            threaded = real_thread(messages)
            EmailMessage.objects.filter(pk=original.pk).delete()
            return threaded

        with patch("ngen.tasks._thread_bounces", side_effect=thread_then_delete):
            instance, unread = self._fetch(mock_client, self._bounce("<report@x>", ["a@fac1: 5.1.1"]))

        bounce = EmailMessage.objects.get(message_id="<bounce@mta>")
        self.assertIsNone(bounce.pending_bounce_note)  # nothing left to retry
        instance.mark_emails_as_read.assert_called_once_with(unread)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_failure_of_a_bcc_recipient_is_noted(self, mock_client):
        """Reports go out with their recipients in Bcc: those count as sent to."""
        self._report(
            to=("visible@fac1",),
            bcc_recipients=[{"name": "", "email": "Hidden@Fac2"}],
        )

        self._fetch(
            mock_client,
            self._bounce("<report@x>", ["hidden@fac2: 5.1.1 user unknown", "other@fac3: 5.1.1"]),
        )

        self.assertEqual(
            EmailMessage.objects.get(message_id="<report@x>").last_error,
            "Bounce <bounce@mta>: hidden@fac2: 5.1.1 user unknown",
        )

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_original_deleted_while_noting_drops_the_note(self, mock_client):
        """Deleted between looking the original up and locking it."""
        original = self._report(to=("a@fac1",))
        real_originals = tasks._bounced_originals
        calls = []

        def originals_then_delete(message_ids):
            found = real_originals(message_ids)
            calls.append(1)
            if len(calls) == 2:  # the lookup of _record_bounce_errors
                EmailMessage.objects.filter(pk=original.pk).delete()
            return found

        with patch("ngen.tasks._bounced_originals", side_effect=originals_then_delete):
            instance, unread = self._fetch(mock_client, self._bounce("<report@x>", ["a@fac1: 5.1.1"]))

        self.assertEqual(len(calls), 2)
        self.assertIsNone(EmailMessage.objects.get(message_id="<bounce@mta>").pending_bounce_note)
        instance.mark_emails_as_read.assert_called_once_with(unread)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_note_written_back_by_a_stale_save_is_not_appended_twice(self, mock_client):
        self._report(to=("a@fac1",))
        self._fetch(mock_client, self._bounce("<report@x>", ["a@fac1: 5.1.1"]))
        note = "Bounce <bounce@mta>: a@fac1: 5.1.1"
        # e.g. an api PATCH that loaded the bounce before its note was moved
        EmailMessage.objects.filter(message_id="<bounce@mta>").update(pending_bounce_note=note)

        self._fetch(mock_client)

        self.assertEqual(EmailMessage.objects.get(message_id="<report@x>").last_error, note)
        self.assertIsNone(EmailMessage.objects.get(message_id="<bounce@mta>").pending_bounce_note)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_pending_note_is_written_with_the_mail_server_down(self, mock_client):
        self._report(to=("a@fac1",))
        with self._failing_note_save():
            self._fetch(mock_client, self._bounce("<report@x>", ["a@fac1: 5.1.1"]))

        mock_client.side_effect = ConnectionRefusedError()
        result = tasks.retrieve_emails()

        self.assertEqual(result["status"], "error")
        self.assertEqual(
            EmailMessage.objects.get(message_id="<report@x>").last_error,
            "Bounce <bounce@mta>: a@fac1: 5.1.1",
        )

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_failure_reading_the_pending_notes_does_not_fail_the_run(self, mock_client):
        mock_client.return_value.fetch_unread_emails.return_value = []
        with patch("ngen.tasks._bounced_originals", side_effect=DatabaseError("gone")) as lookup:
            result = tasks.retrieve_emails()
        lookup.assert_called_once()
        self.assertEqual(result["status"], "success")

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_failure_reading_the_pending_notes_is_logged_as_a_warning(self, mock_client):
        mock_client.return_value.fetch_unread_emails.return_value = []
        with patch("ngen.tasks._bounced_originals", side_effect=DatabaseError("gone")):
            with self.assertLogs("ngen.tasks", level="WARNING") as logs:
                tasks.retrieve_emails()
        self.assertEqual([r.levelname for r in logs.records], ["WARNING"])
        self.assertIn("DatabaseError: gone", logs.records[0].getMessage())

    def _failing_note_save(self):
        """EmailMessage.save that fails, as the database would, when a note is written."""
        real_save = EmailMessage.save

        def save(message, *args, **kwargs):
            if set(kwargs.get("update_fields") or ()) == {"last_error"}:
                raise DatabaseError("deadlock detected")
            return real_save(message, *args, **kwargs)

        return patch.object(EmailMessage, "save", autospec=True, side_effect=save)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_note_that_could_not_be_written_is_retried_by_the_next_run(self, mock_client):
        """
        A database error while noting the failure must not lose it: the bounce
        is stored and marked read (it is never fetched again), so the note
        stays pending on it and a later run writes it, once.
        """
        self._report(to=("a@fac1",))

        with self._failing_note_save():
            instance, unread = self._fetch(mock_client, self._bounce("<report@x>", ["a@fac1: 5.1.1"]))

        note = "Bounce <bounce@mta>: a@fac1: 5.1.1"
        instance.mark_emails_as_read.assert_called_once_with(unread)
        self.assertIsNone(EmailMessage.objects.get(message_id="<report@x>").last_error)
        bounce = EmailMessage.objects.get(message_id="<bounce@mta>")
        self.assertEqual(bounce.parent_message_id, "<report@x>")
        self.assertEqual(bounce.pending_bounce_note, note)

        # still failing: still pending
        with self._failing_note_save():
            self._fetch(mock_client)
        self.assertEqual(
            EmailMessage.objects.get(message_id="<bounce@mta>").pending_bounce_note, note
        )

        # next runs, with no new mail and with the same bounce fetched again
        self._fetch(mock_client)
        self._fetch(mock_client)
        self._fetch(mock_client, self._bounce("<report@x>", ["a@fac1: 5.1.1"]))

        self.assertEqual(EmailMessage.objects.get(message_id="<report@x>").last_error, note)
        self.assertIsNone(EmailMessage.objects.get(message_id="<bounce@mta>").pending_bounce_note)
        self.assertEqual(EmailMessage.objects.filter(message_id="<bounce@mta>").count(), 1)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_every_failed_attempt_to_write_a_note_is_logged_as_a_warning(self, mock_client):
        """
        The note is retried on every run, with no limit: each attempt that
        fails leaves a warning that tells the bounce, the message and the
        cause, and nothing of the mail itself.
        """
        original = self._report(to=("a@fac1",))
        bounce = self._bounce("<report@x>", ["a@fac1: 5.1.1 secret diagnostic"])
        bounce.body = "secret body"

        with self._failing_note_save():
            for attempt in range(3):
                with self.assertLogs("ngen.tasks", level="WARNING") as logs:
                    self._fetch(mock_client, *([bounce] if attempt == 0 else []))
                stored = EmailMessage.objects.get(message_id="<bounce@mta>")
                self.assertEqual(len(logs.records), 1, logs.output)
                record = logs.records[0]
                self.assertEqual(record.levelname, "WARNING")
                self.assertIsNone(record.exc_info)
                message = record.getMessage()
                self.assertIn("bounce id=%s ('<bounce@mta>')" % stored.pk, message)
                self.assertIn("message id=%s" % original.pk, message)
                self.assertIn("DatabaseError: deadlock detected", message)
                self.assertIn("will retry", message)
                self.assertNotIn("secret", message)
                self.assertNotIn("a@fac1", message)
                self.assertIsNotNone(stored.pending_bounce_note)  # still to be retried

        # once it works, the note is written and nothing more is logged
        with self.assertNoLogs("ngen.tasks", level="WARNING"):
            self._fetch(mock_client)
        original.refresh_from_db()
        self.assertEqual(original.last_error, "Bounce <bounce@mta>: a@fac1: 5.1.1 secret diagnostic")

    def test_error_summary_keeps_the_cause_and_not_the_row(self):
        """A database error quotes the failing row after its first line."""
        error = DatabaseError(
            'new row for relation "email_message" violates check constraint "x"\n'
            "DETAIL:  Failing row contains (1, secret body, secret@fac1).\n"
        )
        self.assertEqual(
            tasks._error_summary(error),
            'DatabaseError: new row for relation "email_message" violates check constraint "x"',
        )
        self.assertEqual(tasks._error_summary(ValueError()), "ValueError")
        self.assertEqual(len(tasks._error_summary(ValueError("x" * 1000))), len("ValueError: ") + 300)

        class Unprintable(Exception):
            def __str__(self):
                raise RuntimeError("no")

        self.assertEqual(tasks._error_summary(Unprintable()), "Unprintable")

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_one_note_that_fails_does_not_hold_back_the_others(self, mock_client):
        self._report(to=("a@fac1",))
        other = self._report(message_id="<other@x>", to=("b@fac1",))
        real_save = EmailMessage.save

        def save(message, *args, **kwargs):
            if set(kwargs.get("update_fields") or ()) == {"last_error"} and message.pk != other.pk:
                raise DatabaseError("deadlock detected")
            return real_save(message, *args, **kwargs)

        with patch.object(EmailMessage, "save", autospec=True, side_effect=save):
            self._fetch(
                mock_client,
                self._bounce("<report@x>", ["a@fac1: 5.1.1"], "<b1@mta>"),
                self._bounce("<other@x>", ["b@fac1: 5.2.2"], "<b2@mta>"),
            )

        self.assertIsNone(EmailMessage.objects.get(message_id="<report@x>").last_error)
        self.assertEqual(
            EmailMessage.objects.get(message_id="<other@x>").last_error,
            "Bounce <b2@mta>: b@fac1: 5.2.2",
        )
        self.assertIsNotNone(EmailMessage.objects.get(message_id="<b1@mta>").pending_bounce_note)
        self.assertIsNone(EmailMessage.objects.get(message_id="<b2@mta>").pending_bounce_note)

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_bounce_without_a_note_leaves_nothing_pending(self, mock_client):
        """A forged or delayed bounce has nothing to note, now or later."""
        self._report(to=("a@fac1",))

        self._fetch(mock_client, self._bounce("<report@x>", ["stranger@evil: 5.1.1"]))

        self.assertIsNone(EmailMessage.objects.get(message_id="<bounce@mta>").pending_bounce_note)
        self.assertFalse(EmailMessage.objects.filter(pending_bounce_note__isnull=False).exists())

    @use_test_email_env()
    @patch("ngen.tasks.EmailClient")
    def test_raw_bounce_goes_all_the_way_into_the_case_thread(self, mock_client):
        """
        The whole inbound path with a bounce as the server delivers it: read by
        the real EmailClient, threaded under the report it returns, stored and
        noted on that report.
        """
        original = self._report(
            message_id="<179493511053.23.1606393343886294862@example.org>",
            root_message_id="<case-root@x>",
            references=["<case-root@x>"],
            to=("soporte@fac.example.org",),
        )
        raw = _dsn(RETURNED_MESSAGE)
        fetched = FakeImboxMessage(
            message_id="<20261117170522.648C99AE5@mail.example.org>",
            subject="Undelivered Mail Returned to Sender",
            sent_from=[{"name": "Mail Delivery System", "email": "MAILER-DAEMON@mail.example.org"}],
            sent_to=[{"name": "", "email": "incidentes@example.org"}],
            body={"plain": ["I'm sorry to have to inform you"], "html": []},
            attachments=[],
            raw_email=raw,
        )
        instance = mock_client.return_value
        unread = [("1", fetched)]
        instance.fetch_unread_emails.return_value = unread
        instance.map_emails.side_effect = _client().map_emails

        tasks.retrieve_emails()

        bounce = EmailMessage.objects.get(message_id="<20261117170522.648C99AE5@mail.example.org>")
        self.assertTrue(bounce.is_bounce)
        self.assertEqual(bounce.root_message_id, "<case-root@x>")
        self.assertEqual(bounce.parent_message_id, original.message_id)
        self.assertEqual(bounce.references, ["<case-root@x>", original.message_id])
        self.assertEqual(bounce.subject, "Undelivered Mail Returned to Sender")
        self.assertIsNone(bounce.pending_bounce_note)
        self.assertEqual(
            list(EmailMessage.get_message_thread_by("<case-root@x>")), [original, bounce]
        )

        original.refresh_from_db()
        self.assertEqual(original.status, "sent")
        self.assertEqual(
            original.last_error,
            "Bounce <20261117170522.648C99AE5@mail.example.org>: soporte@fac.example.org: "
            '5.7.1 smtp; 554 5.7.1 clamav: virus found: "Sanesecurity.Jurlbl.9736be.UNOFFICIAL"',
        )
        instance.mark_emails_as_read.assert_called_once_with(unread)


class TestSendContactChecks(TasksTestCase):
    @CELERY_EAGER
    def test_no_frontend_url(self):
        with override_config(FRONTEND_PUBLIC_URL=None):
            result = tasks.send_contact_checks()
            self.assertIsNone(result)  # ignore_result=True en eager mode

    @override_config(FRONTEND_PUBLIC_URL="http://test.com")
    @CELERY_EAGER
    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    def test_sends_contact_checks(self, mock_backend):
        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        Contact.objects.create(
            username="check@test.com",
            type="email",
            name="Check User",
            priority=self.priority,
        )

        result = tasks.send_contact_checks()
        self.assertIsNone(result)


class TestSendContactCheckReminder(TasksTestCase):
    @CELERY_EAGER
    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @override_config(FRONTEND_PUBLIC_URL="http://test.com")
    @override_config(TEAM_EMAIL="team@ngen.com")
    @override_config(TEAM_NAME="TEAM")
    @override_config(NGEN_LANG="en")
    def test_sends_reminder(self, mock_backend):
        from ngen.models.constituency import ContactCheck

        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        contact = Contact.objects.create(
            username="reminder@test.com",
            type="email",
            name="Reminder",
            priority=self.priority,
        )
        check = ContactCheck.objects.create(contact=contact)

        result = tasks.send_contact_check_reminder(check.id)
        self.assertIsNone(result)


class TestSendContactCheckSubmitted(TasksTestCase):
    @CELERY_EAGER
    @patch("ngen.tasks.EmailBackend")
    @use_test_email_env()
    @override_config(EMAIL_AUTO_SEND=True)
    @override_config(FRONTEND_PUBLIC_URL="http://test.com")
    @override_config(TEAM_EMAIL="team@ngen.com")
    @override_config(TEAM_NAME="TEAM")
    @override_config(NGEN_LANG="en")
    def test_sends_submitted(self, mock_backend):
        from ngen.models.constituency import ContactCheck

        mock_backend.return_value = mail.get_connection(
            "django.core.mail.backends.locmem.EmailBackend"
        )

        contact = Contact.objects.create(
            username="submitted@test.com",
            type="email",
            name="Submitted",
            priority=self.priority,
        )
        check = ContactCheck.objects.create(contact=contact)

        result = tasks.send_contact_check_submitted(check.id)
        self.assertIsNone(result)


class TestGetAffectedContactsAndCommunicate(TasksTestCase):
    @CELERY_EAGER
    def test_no_external_contacts(self):
        case = self._create_case(lifecycle="manual")

        result = tasks.get_affected_contacts_and_communicate_event(
            self.event.id,
            "case_report",
            {},
            False,
        )
        self.assertIsNone(result)
