"""
An email contact is loaded only with an address that passes django's email
validator, through the api and wherever else a contact is saved. The frontend
mirrors the same rule in `frontend/src/utils/validators/contact.jsx`, and its
test walks the same addresses: the two lists below are to be kept equal to the
ones in `frontend/src/utils/validators/contact.test.js`.
"""

from django.core.exceptions import ValidationError
from django.urls import reverse

from ngen import models
from ngen.tests.api.api_test_case_with_login import APITestCaseWithLogin

VALID_EMAILS = [
    "mesa@cert.unlp.edu.ar",
    "Soporte.Tecnico+abuse@Example.COM",
    "o'brien_x-1@sub-domain.example.org",
    "a@b.co",
    "user@123.com",
    "user@example.museum",
    "user@xn--and-6ma2c.com.ar",
    "user@ñandú.com.ar",
    "noc@localhost",
    "postmaster@[192.168.0.1]",
    "postmaster@[2001:db8::1]",
    "postmaster@[::ffff:192.168.0.1]",
    "postmaster@[1:2:3:4:5:6:7::]",
    "\u017foporte@example.com",
    "\u212a\u0130\u0131@example.com",
    '"john.doe"@example.com',
]

INVALID_EMAILS = [
    "soporte",
    "cert.unlp.edu.ar",
    "@example.com",
    "soporte@",
    "soporte@intranet",
    "soporte@example.c",
    "soporte@cert unlp.edu.ar",
    "so porte@example.com",
    " soporte@example.com",
    "soporte@example.com ",
    "soporte@example.com\n",
    ".soporte@example.com",
    "soporte.@example.com",
    "so..porte@example.com",
    "soporte@.example.com",
    "soporte@example..com",
    "soporte@-example.com",
    "soporte@example-.com",
    "soporte@example.com-",
    "soporte@exam_ple.com",
    "ñandú@example.com",
    "a@b@example.com",
    '"john doe"@example.com',
    "Soporte <soporte@example.com>",
    "soporte@example.com,otro@example.com",
    "soporte@[999.1.1.1]",
    "soporte@[01.2.3.4]",
    "soporte@[2001:db8::zz]",
    "soporte@[::ffff:01.2.3.4]",
    "soporte@[12345::1]",
    "soporte@[1::2::3]",
    "soporte@[:1]",
    "soporte@[1:2:3:4:5:6:7:8:9]",
    "soporte@[0000:0000:0000:0000:0000:ffff:192.168.100.200]",
    "soporte@[1.2.3.4:5]",
    "\u00e9@example.com",
    "soporte@example.com\x00",
]


class TestContactEmail(APITestCaseWithLogin):
    fixtures = [
        "tests/priority.json",
        "tests/user.json",
        "tests/network_entity.json",
        "tests/network.json",
        "tests/contact.json",
    ]

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.url = reverse("contact-list")
        cls.priority = models.Priority.objects.first()
        cls.priority_url = reverse("priority-detail", kwargs={"pk": cls.priority.pk})

    def payload(self, username, **fields):
        return {
            "name": "Mesa de ayuda",
            "username": username,
            "type": "email",
            "role": "technical",
            "priority": self.priority_url,
            "networks": [],
            **fields,
        }

    def detail(self, contact):
        return reverse("contact-detail", kwargs={"pk": contact.pk})

    def legacy(self, username="mesa de ayuda"):
        """A contact loaded before the rule, with what is not an address."""
        contact = models.Contact.objects.create(
            name="Legacy", username="legacy@example.com", type="email", role="noc"
        )
        models.Contact.objects.filter(pk=contact.pk).update(username=username)
        contact.refresh_from_db()
        return contact

    def test_valid_addresses_are_taken_by_the_model(self):
        for email in VALID_EMAILS:
            contact = models.Contact(
                name="x", username=email, type="email", priority=self.priority
            )
            contact.full_clean()

    def test_invalid_addresses_are_refused_by_the_model(self):
        for email in INVALID_EMAILS:
            contact = models.Contact(
                name="x", username=email, type="email", priority=self.priority
            )
            with self.assertRaises(ValidationError, msg=repr(email)) as raised:
                contact.full_clean()
            self.assertIn("username", raised.exception.message_dict, repr(email))

    def test_create_with_a_valid_address(self):
        response = self.client.post(
            self.url, self.payload("mesa@example.com"), format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(
            models.Contact.objects.filter(username="mesa@example.com").exists()
        )

    def test_create_with_an_invalid_address_is_400(self):
        for email in ["mesa", "mesa@intranet", "ñandú@example.com", "a@b@example.com"]:
            response = self.client.post(self.url, self.payload(email), format="json")
            self.assertEqual(response.status_code, 400, email)
            self.assertIn("username", response.data, email)
            self.assertFalse(models.Contact.objects.filter(username=email).exists())

    def test_spaces_around_the_address_are_trimmed_by_the_api(self):
        response = self.client.post(
            self.url, self.payload("  mesa@example.com \n"), format="json"
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(
            models.Contact.objects.filter(username="mesa@example.com").exists()
        )

    def test_edit_to_an_invalid_address_is_400(self):
        contact = models.Contact.objects.get(username="soporte@cert.unlp.edu.ar")
        response = self.client.patch(
            self.detail(contact), {"username": "soporte"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.data)
        contact.refresh_from_db()
        self.assertEqual(contact.username, "soporte@cert.unlp.edu.ar")

        response = self.client.put(
            self.detail(contact), self.payload("soporte@intranet"), format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.data)

    def test_edit_to_another_valid_address(self):
        contact = models.Contact.objects.get(username="soporte@cert.unlp.edu.ar")
        response = self.client.patch(
            self.detail(contact), {"username": "soc@cert.unlp.edu.ar"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        contact.refresh_from_db()
        self.assertEqual(contact.username, "soc@cert.unlp.edu.ar")

    def test_address_longer_than_a_username_is_400(self):
        domain = "@example.com"
        response = self.client.post(
            self.url, self.payload("a" * (256 - len(domain)) + domain), format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.data)

    def test_other_types_are_not_checked_as_emails(self):
        for kind, username in [
            ("telegram", "certunlp"),
            ("phone", "542214236609"),
            ("uri", "https://example.com/abuse"),
        ]:
            response = self.client.post(
                self.url, self.payload(username, type=kind), format="json"
            )
            self.assertEqual(response.status_code, 201, response.data)

    def test_turning_a_contact_into_an_email_checks_its_address(self):
        contact = models.Contact.objects.create(
            name="Phone", username="542214236609", type="phone", role="noc"
        )
        response = self.client.patch(
            self.detail(contact), {"type": "email"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.data)
        response = self.client.patch(
            self.detail(contact),
            {"type": "email", "username": "guardia@example.com"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)

    def test_contact_loaded_before_the_rule_is_saved_for_other_reasons(self):
        contact = self.legacy()
        response = self.client.patch(
            self.detail(contact), {"name": "Mesa de ayuda"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        contact.refresh_from_db()
        self.assertEqual(contact.name, "Mesa de ayuda")
        self.assertEqual(contact.username, "mesa de ayuda")
        # the whole contact sent back as it is, which is what the form does
        response = self.client.put(
            self.detail(contact),
            self.payload("mesa de ayuda", name="Mesa"),
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)

    def test_contact_loaded_before_the_rule_changes_only_to_an_address(self):
        contact = self.legacy()
        response = self.client.patch(
            self.detail(contact), {"username": "mesa"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.data)
        # a change of case alone is a change of the address as well
        response = self.client.patch(
            self.detail(contact), {"username": "Mesa de ayuda"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.data)
        response = self.client.patch(
            self.detail(contact), {"username": "mesa@example.com"}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
