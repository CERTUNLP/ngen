import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from ngen.views.sso import SSO_EXCHANGE_TIMEOUT, _exchange_cookie


@override_settings(
    OIDC_ENABLED=True,
    OIDC_RP_CLIENT_ID="ngen",
    OIDC_RP_CLIENT_SECRET="secret",
    OIDC_OP_AUTHORIZATION_ENDPOINT="https://sso.test/auth",
    OIDC_REDIRECT_URL="http://testserver",
)
class TestSsoExchange(APITestCase):
    """
    This will handle the last step of the sso: the code that comes back in the
    url is worth a session once, for a short while, and only to the browser that
    did the login
    """

    fixtures = [
        "tests/priority.json",
        "tests/user.json",
    ]

    def setUp(self):
        cache.clear()
        self.url_exchange = reverse("sso-exchange")

    def finish_login(self, client=None):
        """
        A whole login up to the code, with the provider answering that it is the
        user of the fixtures
        """
        client = client or self.client
        params = parse_qs(urlsplit(client.get(reverse("sso-login")).url).query)
        view = "ngen.views.sso.SsoCallbackView"
        with patch(
            f"{view}._exchange_code",
            return_value={"id_token": "token", "access_token": "access"},
        ), patch(f"{view}._get_jwks", return_value={}), patch(
            f"{view}._get_userinfo", return_value={}
        ), patch(
            f"{view}._verify_id_token",
            return_value={"email": "ngen@ngen.com", "nonce": params["nonce"][0]},
        ):
            response = client.get(
                reverse("sso-callback"),
                {"code": "whatever", "state": params["state"][0]},
            )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        return response, parse_qs(urlsplit(response.url).fragment)["code"][0]

    def exchange(self, code, client=None):
        return (client or self.client).post(
            self.url_exchange, data={"code": code}, format="json"
        )

    def assertRefused(self, response):
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json(), {"error": "Invalid or expired exchange code"}
        )

    def test_the_browser_that_did_the_login_gets_the_session(self):
        _, code = self.finish_login()

        response = self.exchange(code)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # Nothing else: what ties the code to the browser stays in the cookie
        self.assertEqual(set(response.json()), {"access_token", "user_data"})
        self.assertEqual(response.json()["user_data"]["email"], "ngen@ngen.com")
        cookie = response.cookies[_exchange_cookie(code)]
        self.assertEqual(cookie.value, "")
        # A cookie is only removed by naming the path it was written with
        self.assertEqual(cookie["path"], self.url_exchange)

    @override_settings(DEBUG=False)
    def test_the_cookie_is_written_for_the_exchange_and_nothing_else(self):
        response, code = self.finish_login()

        cookie = response.cookies[_exchange_cookie(code)]
        self.assertTrue(cookie["httponly"])
        self.assertTrue(cookie["secure"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["path"], self.url_exchange)
        self.assertEqual(cookie["max-age"], SSO_EXCHANGE_TIMEOUT)
        # And it is not something the url gives away
        self.assertNotIn(cookie.value, response.url)

    def test_another_browser_is_refused(self):
        """
        Otherwise a link with the code of somebody's own login leaves whoever
        opens it inside that account
        """
        _, code = self.finish_login()

        self.assertRefused(self.exchange(code, client=APIClient()))

    def test_a_browser_with_a_login_of_its_own_is_refused_too(self):
        """
        Also when it presents what it was given for its own code as if it were
        for this one
        """
        other = APIClient()
        response, own_code = self.finish_login(client=other)
        _, code = self.finish_login()
        other.cookies[_exchange_cookie(code)] = response.cookies[
            _exchange_cookie(own_code)
        ].value

        self.assertRefused(self.exchange(code, client=other))

    def test_a_cookie_with_another_value_is_refused(self):
        for value in ("", "made-up", "\u00f1and\u00fa"):
            with self.subTest(value=value):
                _, code = self.finish_login()
                self.client.cookies[_exchange_cookie(code)] = value

                self.assertRefused(self.exchange(code))

    def test_a_code_tried_by_another_browser_is_spent(self):
        _, code = self.finish_login()
        self.exchange(code, client=APIClient())

        self.assertRefused(self.exchange(code))

    def test_two_tabs_that_finish_together_both_get_their_session(self):
        _, first = self.finish_login()
        _, second = self.finish_login()

        self.assertEqual(self.exchange(first).status_code, status.HTTP_200_OK)
        self.assertEqual(self.exchange(second).status_code, status.HTTP_200_OK)

    def test_a_code_works_once(self):
        response, code = self.finish_login()
        self.assertEqual(self.exchange(code).status_code, status.HTTP_200_OK)

        # The browser was told to drop the cookie, so it goes back by hand: what
        # is checked here is the code, not the cookie
        cookie = _exchange_cookie(code)
        self.client.cookies[cookie] = response.cookies[cookie].value

        self.assertRefused(self.exchange(code))

    def test_two_requests_at_once_do_not_both_get_the_session(self):
        """
        The second one arrives when the first already read the code and did not
        delete it yet, and only the one that deletes it goes on
        """
        _, code = self.finish_login()
        read = cache.get
        answers = []

        def read_and_let_the_other_in(key, *args, **kwargs):
            value = read(key, *args, **kwargs)
            if key == f"sso_exchange_{code}" and not answers:
                answers.append(None)
                answers[0] = self.exchange(code)
            return value

        with patch("ngen.views.sso.cache.get", side_effect=read_and_let_the_other_in):
            self.assertRefused(self.exchange(code))

        self.assertEqual(answers[0].status_code, status.HTTP_200_OK)

    def test_a_code_expires(self):
        # The clock of the whole process, which is the one the cache of the suite
        # looks at
        clock = "time.time"
        now = time.time()
        for elapsed, expected in (
            (SSO_EXCHANGE_TIMEOUT - 5, status.HTTP_200_OK),
            (SSO_EXCHANGE_TIMEOUT + 5, status.HTTP_400_BAD_REQUEST),
        ):
            with self.subTest(elapsed=elapsed):
                with patch(clock, return_value=now):
                    _, code = self.finish_login()
                with patch(clock, return_value=now + elapsed):
                    self.assertEqual(self.exchange(code).status_code, expected)
