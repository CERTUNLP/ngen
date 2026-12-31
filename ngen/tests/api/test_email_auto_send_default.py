"""
The queue is released by default: unless somebody turns EMAIL_AUTO_SEND off,
every message ngen writes is handed over to be sent as soon as it is stored,
with nobody having to release it.
"""

import glob
import os
import re
from unittest import skipIf
from unittest.mock import patch

from constance.test import override_config
from django.conf import settings
from django.test import SimpleTestCase, TestCase

from ngen.mailer.email_handler import EmailHandler
from ngen.models import EmailMessage

AUTO_SEND_LINES = re.compile(r"^[\s#-]*EMAIL_AUTO_SEND\s*[=:]\s*(.*)$", re.MULTILINE)


def setting_of(value):
    """
    What a line of an example sets: without the comment after it and the
    quotes around it, and empty when it is left to the environment (${...})
    """
    value = value.split(" #")[0].strip().strip("\"'").lower()
    return "" if value.startswith("${") else value


class TestAutoSendDefault(SimpleTestCase):
    @skipIf("EMAIL_AUTO_SEND" in os.environ, "EMAIL_AUTO_SEND is set here")
    def test_a_new_installation_sends_by_itself(self):
        default, _, kind = settings.CONSTANCE_CONFIG["EMAIL_AUTO_SEND"]
        self.assertIs(default, True)
        self.assertIs(kind, bool)

    def test_the_example_configuration_does_not_hold_the_queue(self):
        # nothing names the setting today; if a file ever does, it is with on
        root = os.path.join(settings.BASE_DIR, "docker")
        examples = glob.glob(os.path.join(root, ".env", "*.example"))
        examples += glob.glob(os.path.join(root, "*.yml"))
        if not examples:
            self.skipTest("the example configuration is not shipped here")
        for path in examples:
            with open(path, encoding="utf-8") as example:
                for value in AUTO_SEND_LINES.findall(example.read()):
                    with self.subTest(path=path):
                        self.assertIn(setting_of(value), ("", *settings.VALUES_TRUE))

    def test_the_lines_that_would_hold_the_queue_are_seen(self):
        for line in (
            "EMAIL_AUTO_SEND=false",
            "# EMAIL_AUTO_SEND=false",
            "      - EMAIL_AUTO_SEND=false",
            '      EMAIL_AUTO_SEND: "false"',
            "EMAIL_AUTO_SEND=false  # held",
        ):
            with self.subTest(line=line):
                found = AUTO_SEND_LINES.findall(f"OTHER=1\n{line}\nMORE=2\n")
                self.assertEqual([setting_of(value) for value in found], ["false"])

    def test_the_lines_that_leave_it_on_or_to_the_environment_pass(self):
        for line, read in (
            ("EMAIL_AUTO_SEND=true", "true"),
            ('      EMAIL_AUTO_SEND: "true"  # sends by itself', "true"),
            ("      - EMAIL_AUTO_SEND=${EMAIL_AUTO_SEND:-true}", ""),
        ):
            with self.subTest(line=line):
                (value,) = AUTO_SEND_LINES.findall(line)
                self.assertEqual(setting_of(value), read)


@override_config(
    EMAIL_HOST="ngen-mail", EMAIL_SENDER="ngen@ngen.test", EMAIL_USERNAME="ngen"
)
class TestAutoSendBehaviour(TestCase):
    fixtures = ["tests/priority.json", "tests/user.json"]

    def send(self):
        with patch("ngen.mailer.email_handler.async_send_email.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                message = EmailHandler().send_email(
                    recipients=[{"name": "to", "email": "to@other.test"}],
                    subject="Hi",
                    body="There",
                )
        message.refresh_from_db()
        return message, delay

    @skipIf("EMAIL_AUTO_SEND" in os.environ, "EMAIL_AUTO_SEND is set here")
    def test_a_message_is_handed_over_without_anybody_releasing_it(self):
        # the default of the settings, not what somebody may have switched in
        # the store these tests share with a development instance
        default = settings.CONSTANCE_CONFIG["EMAIL_AUTO_SEND"][0]
        with override_config(EMAIL_AUTO_SEND=default):
            message, delay = self.send()
        self.assertEqual(message.status, EmailMessage.Status.SENDING)
        delay.assert_called_once_with(message.pk)

    @override_config(EMAIL_AUTO_SEND=True)
    def test_with_auto_send_on_the_message_is_handed_over(self):
        message, delay = self.send()
        self.assertEqual(message.status, EmailMessage.Status.SENDING)
        delay.assert_called_once_with(message.pk)

    @override_config(EMAIL_AUTO_SEND=False)
    def test_an_installation_that_turned_it_off_keeps_holding_the_queue(self):
        message, delay = self.send()
        self.assertEqual(message.status, EmailMessage.Status.PENDING)
        delay.assert_not_called()
