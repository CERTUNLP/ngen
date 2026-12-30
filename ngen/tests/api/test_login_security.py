import os
import warnings
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIRequestFactory, APITestCase

from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)
from rest_framework_simplejwt.tokens import RefreshToken

from ngen.models import User
from ngen.services.client_address import client_address
from ngen.services.login_attempts import LoginAttemptLimiter
from ngen.throttling import ClientAddressScopedRateThrottle
from project.settings import _login_num_proxies, _num_proxies


class TestLoginAttempts(APITestCase):
    """
    This will handle a password not being free to guess: every way in ends up
    calling authenticate(), so the count is kept there
    """

    fixtures = [
        "tests/priority.json",
        "tests/user.json",
    ]

    def setUp(self):
        cache.clear()
        self.url = reverse("token-create")
        self.password = "Passw0rd!x"
        self.user = User.objects.create_user(
            username="attempts",
            email="attempts@ngen.test",
            password=self.password,
        )

    def login(self, password, identifier=None, **extra):
        return self.client.post(
            self.url,
            data={"username": identifier or self.user.email, "password": password},
            **extra,
        )

    def fail_until_locked(self, **extra):
        for attempt in range(10):
            self.login(f"wrong{attempt}", **extra)

    def test_the_right_password_stops_working_after_enough_failures(self):
        self.assertEqual(self.login(self.password).status_code, status.HTTP_200_OK)

        self.fail_until_locked()

        self.assertEqual(
            self.login(self.password).status_code, status.HTTP_401_UNAUTHORIZED
        )

    def test_the_count_is_kept_per_account(self):
        """
        Otherwise anyone could lock an account out of its owner, or lock a whole
        office out by failing from its address
        """
        self.fail_until_locked()

        response = self.client.post(
            self.url, data={"username": "ngen", "password": "ngen"}
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_the_count_is_kept_per_address(self):
        self.fail_until_locked(REMOTE_ADDR="10.0.0.1")

        response = self.login(self.password, REMOTE_ADDR="10.0.0.2")

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_the_username_is_counted_as_the_email_is(self):
        self.fail_until_locked()

        self.assertEqual(
            self.login(self.password, identifier="attempts").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

    def test_a_login_that_works_clears_the_count(self):
        for attempt in range(9):
            self.login(f"wrong{attempt}")

        self.assertEqual(self.login(self.password).status_code, status.HTTP_200_OK)

        for attempt in range(9):
            self.login(f"wrong{attempt}")
        self.assertEqual(self.login(self.password).status_code, status.HTTP_200_OK)

    @override_settings(LOGIN_MAX_ATTEMPTS=0)
    def test_the_limit_can_be_turned_off(self):
        self.fail_until_locked()

        self.assertEqual(self.login(self.password).status_code, status.HTTP_200_OK)

    # One setting says where the client address is: the request limits and
    # the count of failed logins read it the same way

    def proxies(self, num_proxies):
        rest_framework = {**settings.REST_FRAMEWORK, "NUM_PROXIES": num_proxies}
        return override_settings(
            NUM_PROXIES=num_proxies,
            LOGIN_NUM_PROXIES=num_proxies,
            REST_FRAMEWORK=rest_framework,
        )

    def test_the_limits_and_the_login_attempts_see_the_same_client(self):
        connection = "172.18.0.2"
        cases = [
            # (proxies, X-Forwarded-For, the client)
            (0, None, connection),
            (0, "6.6.6.6", connection),
            (0, "6.6.6.6, 1.2.3.4", connection),
            (1, None, connection),
            (1, "1.2.3.4", "1.2.3.4"),
            (1, "6.6.6.6, 1.2.3.4", "1.2.3.4"),
            (1, "6.6.6.6,1.2.3.4 ", "1.2.3.4"),
            (2, None, connection),
            (2, "1.2.3.4, 10.0.0.9", "1.2.3.4"),
            (2, "6.6.6.6, 1.2.3.4, 10.0.0.9", "1.2.3.4"),
            # fewer entries than proxies: the first one there is
            (2, "1.2.3.4", "1.2.3.4"),
            # an entry that is no address: the connection
            (1, "", connection),
            (1, " ", connection),
            (1, "1.2.3.4, ", connection),
            (2, ", 10.0.0.9", connection),
            # addresses are taken as written
            (1, "6.6.6.6, 2001:db8::1", "2001:db8::1"),
        ]
        for num_proxies, forwarded, expected in cases:
            with self.subTest(num_proxies=num_proxies, forwarded=forwarded):
                extra = {"REMOTE_ADDR": connection}
                if forwarded is not None:
                    extra["HTTP_X_FORWARDED_FOR"] = forwarded
                request = APIRequestFactory().post("/api/token/", **extra)
                with self.proxies(num_proxies):
                    throttled = ClientAddressScopedRateThrottle().get_ident(request)
                    counted = LoginAttemptLimiter("someone", request).ip
                self.assertEqual(throttled, expected)
                self.assertEqual(counted, expected)
                with self.proxies(num_proxies):
                    self.assertEqual(client_address(request), expected)

    def test_the_views_are_throttled_by_that_address(self):
        from rest_framework.settings import api_settings

        self.assertEqual(
            api_settings.DEFAULT_THROTTLE_CLASSES, [ClientAddressScopedRateThrottle]
        )

    def test_a_client_cannot_choose_its_address_with_the_header(self):
        # behind the nginx of the stack: whatever the client writes in the
        # header, nginx appends the address it really came from
        real = "1.2.3.4"
        with self.proxies(1):
            for attempt in range(settings.LOGIN_MAX_ATTEMPTS):
                self.login(
                    f"wrong{attempt}",
                    REMOTE_ADDR="172.18.0.2",
                    HTTP_X_FORWARDED_FOR=f"10.{attempt}.0.1, {real}",
                )
            # locked, and a new forged address does not get a count of its own
            response = self.login(
                self.password,
                REMOTE_ADDR="172.18.0.2",
                HTTP_X_FORWARDED_FOR=f"9.9.9.9, {real}",
            )
            self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
            # the owner, from another address, is not locked out by it
            response = self.login(
                self.password,
                REMOTE_ADDR="172.18.0.2",
                HTTP_X_FORWARDED_FOR=f"{real}, 5.6.7.8",
            )
            self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_without_a_proxy_the_header_is_not_looked_at(self):
        with self.proxies(0):
            for attempt in range(settings.LOGIN_MAX_ATTEMPTS):
                self.login(
                    f"wrong{attempt}",
                    REMOTE_ADDR="1.2.3.4",
                    HTTP_X_FORWARDED_FOR=f"10.{attempt}.0.1",
                )
            response = self.login(
                self.password, REMOTE_ADDR="1.2.3.4", HTTP_X_FORWARDED_FOR="9.9.9.9"
            )
            self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    @patch.dict(
        "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
        {"login": "3/min"},
    )
    def test_the_request_limit_is_not_reset_with_the_header_either(self):
        with self.proxies(1):
            for attempt in range(3):
                self.login(
                    "wrong",
                    identifier=f"someone{attempt}@ngen.test",
                    REMOTE_ADDR="172.18.0.2",
                    HTTP_X_FORWARDED_FOR=f"10.{attempt}.0.1, 1.2.3.4",
                )
            response = self.login(
                "wrong",
                identifier="another@ngen.test",
                REMOTE_ADDR="172.18.0.2",
                HTTP_X_FORWARDED_FOR="9.9.9.9, 1.2.3.4",
            )
            self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_the_old_variable_still_works_and_says_it_is_deprecated(self):
        # (NGEN_LOGIN_TRUST_FORWARDED_FOR, NGEN_NUM_PROXIES) -> proxies the
        # login attempts go by, the limits going by 1 unless told otherwise
        cases = [
            ((None, None), 1, False),
            (("", None), 1, False),
            ((None, "2"), 2, False),
            # asked to read the header: read where the proxy wrote
            (("true", None), 1, True),
            (("True", "2"), 2, True),
            # asked to ignore the header: ignored, until the new one is set
            (("false", None), 0, True),
            (("false", "1"), 1, True),
            (("false", "0"), 0, True),
            # the values the old variable took for yes, and anything else
            (("yes", None), 1, True),
            (("1", None), 1, True),
            (("0", None), 0, True),
            (("banana", None), 0, True),
            ((" ", None), 1, False),
        ]
        for (legacy, num_proxies), expected, warns in cases:
            with self.subTest(legacy=legacy, num_proxies=num_proxies):
                env = {
                    name: value
                    for name, value in [
                        ("NGEN_LOGIN_TRUST_FORWARDED_FOR", legacy),
                        ("NGEN_NUM_PROXIES", num_proxies),
                    ]
                    if value is not None
                }
                with patch.dict(os.environ, env):
                    for name in ["NGEN_LOGIN_TRUST_FORWARDED_FOR", "NGEN_NUM_PROXIES"]:
                        if name not in env:
                            os.environ.pop(name, None)
                    with warnings.catch_warnings(record=True) as caught:
                        warnings.simplefilter("always")
                        result = _login_num_proxies(_num_proxies())
                self.assertEqual(result, expected)
                ours = [
                    w
                    for w in caught
                    if "NGEN_LOGIN_TRUST_FORWARDED_FOR" in str(w.message)
                ]
                self.assertEqual(len(ours), 1 if warns else 0)
                for warning in ours:
                    self.assertTrue(issubclass(warning.category, FutureWarning))
                    self.assertIn("NGEN_NUM_PROXIES", str(warning.message))

    def test_the_stack_reads_both_from_the_same_setting(self):
        self.assertEqual(settings.REST_FRAMEWORK["NUM_PROXIES"], settings.NUM_PROXIES)
        if os.environ.get("NGEN_LOGIN_TRUST_FORWARDED_FOR", "").strip():
            self.assertIn(settings.LOGIN_NUM_PROXIES, [0, settings.NUM_PROXIES])
        else:
            self.assertEqual(settings.LOGIN_NUM_PROXIES, settings.NUM_PROXIES)

    # DRF reads the rates once, when it is imported, so overriding the setting
    # afterwards changes nothing: the table it kept is what has to be patched
    @patch.dict(
        "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
        {"login": "3/min"},
    )
    def test_asking_too_often_is_refused_before_anything_else(self):
        """
        The counter is per account, so the rate is what keeps a list of accounts
        from being tried one attempt each
        """
        for attempt in range(3):
            self.login(f"wrong{attempt}", identifier=f"someone{attempt}@ngen.test")

        response = self.login("wrong", identifier="another@ngen.test")

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)


class TestSignup(APITestCase):
    """
    This will handle creating an account without being logged in, which is off
    unless the deployment asks for it and, when on, asks for a real password
    """

    fixtures = [
        "tests/priority.json",
        "tests/user.json",
    ]

    def setUp(self):
        cache.clear()
        self.url = reverse("register-list")
        self.data = {
            "username": "newcomer",
            "email": "newcomer@ngen.test",
            "password": "Passw0rd!x",
        }

    def test_signing_up_is_refused_by_default(self):
        response = self.client.post(self.url, data=self.data)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(User.objects.filter(username="newcomer").exists())

    @override_settings(ALLOW_SIGNUP=True)
    def test_signing_up_works_when_it_is_asked_for(self):
        response = self.client.post(self.url, data=self.data)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)

    @override_settings(ALLOW_SIGNUP=True)
    def test_signing_up_asks_for_the_same_password_the_users_page_asks_for(self):
        response = self.client.post(self.url, data={**self.data, "password": "1234"})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("password", response.data)
        self.assertFalse(User.objects.filter(username="newcomer").exists())


class TestRefreshCookie(APITestCase):
    """
    This will handle the cookie that holds the refresh token, which is the one
    thing of the login that the browser keeps
    """

    fixtures = [
        "tests/priority.json",
        "tests/user.json",
    ]

    def setUp(self):
        cache.clear()

    @override_settings(DEBUG=False)
    def test_the_refresh_cookie_is_not_handed_over_in_the_open(self):
        response = self.client.post(
            reverse("ctoken-create"), data={"username": "ngen", "password": "ngen"}
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        cookie = response.cookies["refresh_token"]
        self.assertTrue(cookie["httponly"])
        self.assertTrue(cookie["secure"])
        self.assertEqual(cookie["samesite"], "Lax")
        # Narrow enough that it only travels to the endpoints of the session,
        # wide enough to reach the one that takes it out of circulation
        self.assertEqual(cookie["path"], reverse("ctoken-create"))

    @override_settings(DEBUG=False)
    def test_the_refresh_cookie_does_not_outlive_its_token(self):
        response = self.client.post(
            reverse("ctoken-create"), data={"username": "ngen", "password": "ngen"}
        )

        from django.conf import settings

        self.assertEqual(
            int(response.cookies["refresh_token"]["max-age"]),
            int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
        )

    def test_the_refresh_token_is_not_in_the_body(self):
        response = self.client.post(
            reverse("ctoken-create"), data={"username": "ngen", "password": "ngen"}
        )

        self.assertNotIn("refresh", response.data)


class TestLogout(APITestCase):
    """
    This will handle closing a session actually taking its refresh token out of
    circulation: the cookie has to reach the endpoint that revokes it, and what
    gets revoked has to be the token of the user
    """

    fixtures = [
        "tests/priority.json",
        "tests/user.json",
    ]

    def setUp(self):
        cache.clear()

    def login(self):
        response = self.client.post(
            reverse("ctoken-create"), data={"username": "ngen", "password": "ngen"}
        )
        token = response.cookies["refresh_token"].value
        return token, RefreshToken(token).payload["jti"]

    def logout(self, **extra):
        return self.client.post(
            reverse("ctoken-logout"), HTTP_X_REQUESTED_WITH="XMLHttpRequest", **extra
        )

    def test_the_cookie_reaches_the_endpoint_that_revokes_it(self):
        """
        A browser only sends a cookie to the paths under the one it was written
        with, so naming the endpoint that renews it left the logout without it,
        and the test client sends every cookie no matter the path, which is why
        this looks at the path itself
        """
        self.login()

        path = self.client.cookies["refresh_token"]["path"]

        self.assertTrue(reverse("ctoken-logout").startswith(path))
        self.assertTrue(reverse("ctoken-refresh").startswith(path))

    def test_closing_a_session_takes_its_refresh_token_out_of_circulation(self):
        _, jti = self.login()

        response = self.logout()

        self.assertEqual(response.status_code, status.HTTP_205_RESET_CONTENT)
        self.assertTrue(BlacklistedToken.objects.filter(token__jti=jti).exists())

    def test_the_token_it_revoked_does_not_work_anymore(self):
        refresh_token, _ = self.login()

        self.logout()
        # The browser was told to drop it, so it goes back by hand: what is
        # checked here is that it stopped working, not that it stopped being sent
        self.client.cookies["refresh_token"] = refresh_token
        response = self.client.post(reverse("ctoken-refresh"))

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_a_browser_whose_access_token_expired_can_still_close_its_session(self):
        """
        Which is the usual state of a browser that was left alone for a while,
        and the moment somebody closes the session. Asking for an access token
        on top answered 401 and left the refresh token alive for its whole hour
        """
        _, jti = self.login()

        response = self.logout(HTTP_AUTHORIZATION="Bearer expired.and.invalid")

        self.assertEqual(response.status_code, status.HTTP_205_RESET_CONTENT)
        self.assertTrue(BlacklistedToken.objects.filter(token__jti=jti).exists())

    def test_a_logout_without_the_cookie_mints_nothing_and_says_so(self):
        """
        simplejwt makes a brand new token when it is handed none, so blacklisting
        that one answered as if the session had been closed while the token of
        the user stayed valid
        """
        self.login()
        del self.client.cookies["refresh_token"]
        outstanding = OutstandingToken.objects.count()

        response = self.logout()

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(OutstandingToken.objects.count(), outstanding)

    def test_a_post_that_did_not_come_from_the_application_is_refused(self):
        """
        The cookie is the only credential here and a browser attaches it to any
        post of the same site, so a form served from another subdomain would be
        enough to close a session. A form cannot add a header
        """
        _, jti = self.login()

        response = self.client.post(reverse("ctoken-logout"))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(BlacklistedToken.objects.filter(token__jti=jti).exists())
        self.assertNotIn("refresh_token", response.cookies)

    def test_the_cookie_is_taken_out_of_the_browser(self):
        self.login()

        response = self.logout()

        cookie = response.cookies["refresh_token"]
        self.assertEqual(cookie.value, "")
        # A cookie is only removed by naming the path it was written with
        self.assertEqual(cookie["path"], reverse("ctoken-create"))

    def test_closing_a_session_that_was_already_closed_is_not_an_error(self):
        """
        Two tabs of the same browser close the same session
        """
        refresh_token, _ = self.login()
        self.logout()
        self.client.cookies["refresh_token"] = refresh_token

        response = self.logout()

        self.assertEqual(response.status_code, status.HTTP_205_RESET_CONTENT)


class TestRefreshThrottle(APITestCase):
    """
    This will handle renewing a token not eating the budget of the login: every
    browser of the deployment comes back here every few minutes, and the bucket
    can only be keyed by address because simplejwt leaves the endpoint without
    authentication, so a whole organization behind one nat shares it
    """

    fixtures = [
        "tests/priority.json",
        "tests/user.json",
    ]

    def setUp(self):
        cache.clear()

    def login(self):
        return self.client.post(
            reverse("ctoken-create"), data={"username": "ngen", "password": "ngen"}
        )

    def refresh(self):
        return self.client.post(reverse("ctoken-refresh"))

    # DRF reads the rates once, when it is imported, so overriding the setting
    # afterwards changes nothing: the table it kept is what has to be patched
    @patch.dict(
        "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
        {"login": "2/min", "token_refresh": "100/min"},
    )
    def test_renewing_does_not_use_up_the_budget_of_the_login(self):
        self.assertEqual(self.login().status_code, status.HTTP_200_OK)

        for _ in range(10):
            self.assertEqual(self.refresh().status_code, status.HTTP_200_OK)

        self.assertEqual(self.login().status_code, status.HTTP_200_OK)

    @patch.dict(
        "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
        {"login": "100/min", "token_refresh": "3/min"},
    )
    def test_renewing_still_has_a_limit_of_its_own(self):
        self.login()

        for _ in range(3):
            self.assertEqual(self.refresh().status_code, status.HTTP_200_OK)

        self.assertEqual(
            self.refresh().status_code, status.HTTP_429_TOO_MANY_REQUESTS
        )

    @patch.dict(
        "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
        {"login": "100/min", "token_refresh": "3/min"},
    )
    def test_the_refresh_that_takes_the_token_in_the_body_is_counted_the_same(self):
        token = self.login().cookies["refresh_token"].value

        for _ in range(3):
            self.assertEqual(self.refresh().status_code, status.HTTP_200_OK)

        response = self.client.post(
            reverse("token-refresh"), data={"refresh": token}
        )

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_the_answer_says_how_long_to_wait(self):
        """
        The frontend backs off with this instead of throwing the session away
        """
        with patch.dict(
            "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
            {"login": "100/min", "token_refresh": "1/min"},
        ):
            self.login()
            self.refresh()

            response = self.refresh()

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("Retry-After", response)


@override_settings(
    OIDC_ENABLED=True,
    OIDC_RP_CLIENT_ID="ngen",
    OIDC_RP_CLIENT_SECRET="secret",
    OIDC_OP_AUTHORIZATION_ENDPOINT="https://sso.test/auth",
    OIDC_REDIRECT_URL="http://testserver",
)
class TestSsoFlow(APITestCase):
    """
    This will handle the login of the sso being the one that was started by this
    browser and answered by the provider for it
    """

    fixtures = [
        "tests/priority.json",
        "tests/user.json",
    ]

    def setUp(self):
        cache.clear()
        self.url_login = reverse("sso-login")
        self.url_callback = reverse("sso-callback")

    def start(self):
        response = self.client.get(self.url_login)
        query = response.url.split("?", 1)[1]
        from urllib.parse import parse_qs

        return response, {k: v[0] for k, v in parse_qs(query).items()}

    def test_the_authorization_request_asks_for_a_code_only_this_login_can_use(self):
        response, params = self.start()

        self.assertEqual(params["code_challenge_method"], "S256")
        self.assertTrue(params["code_challenge"])
        self.assertTrue(params["nonce"])
        self.assertEqual(response.cookies["sso_state"].value, params["state"])
        self.assertTrue(response.cookies["sso_state"]["httponly"])

    def test_a_callback_from_another_browser_is_refused(self):
        """
        An attacker can start a login and hand the finished callback to someone
        else, who would land inside the attacker's account
        """
        _, params = self.start()
        self.client.cookies.pop("sso_state")

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": params["state"]}
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_a_state_that_was_never_started_is_refused(self):
        self.client.cookies["sso_state"] = "made-up"

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": "made-up"}
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("ngen.views.sso.SsoCallbackView._verify_id_token")
    @patch("ngen.views.sso.SsoCallbackView._get_jwks", return_value={})
    @patch("ngen.views.sso.SsoCallbackView._get_userinfo", return_value={})
    @patch("ngen.views.sso.SsoCallbackView._exchange_code")
    def test_a_token_that_answers_another_login_is_refused(
        self, exchange, userinfo, jwks, verify
    ):
        _, params = self.start()
        exchange.return_value = {"id_token": "token", "access_token": "access"}
        verify.return_value = {"email": "ngen@ngen.com", "nonce": "another-login"}

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": params["state"]}
        )

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    @patch("ngen.views.sso.SsoCallbackView._verify_id_token")
    @patch("ngen.views.sso.SsoCallbackView._get_jwks", return_value={})
    @patch("ngen.views.sso.SsoCallbackView._get_userinfo", return_value={})
    @patch("ngen.views.sso.SsoCallbackView._exchange_code")
    def test_the_code_of_the_login_is_given_back_in_the_fragment(
        self, exchange, userinfo, jwks, verify
    ):
        """
        A query string ends up in the history of the browser and in the referer
        of whatever the page loads, and this code is worth a session
        """
        _, params = self.start()
        code_verifier = cache.get(f"sso_state_{params['state']}")["code_verifier"]
        exchange.return_value = {"id_token": "token", "access_token": "access"}
        verify.return_value = {"email": "ngen@ngen.com", "nonce": params["nonce"]}

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": params["state"]}
        )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertIn("#code=", response.url)
        self.assertNotIn("?code=", response.url)
        # And the code was exchanged with the proof that this login started it
        self.assertEqual(exchange.call_args.args[2], code_verifier)
