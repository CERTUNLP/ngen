from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework.throttling import ScopedRateThrottle

from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)
from rest_framework_simplejwt.tokens import RefreshToken

from ngen.models import User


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

    def start(self, **query):
        response = self.client.get(self.url_login, query)
        asked = response.url.split("?", 1)[1]
        from urllib.parse import parse_qs

        return response, {k: v[0] for k, v in parse_qs(asked).items()}

    def test_the_authorization_request_asks_for_a_code_only_this_login_can_use(self):
        response, params = self.start()

        self.assertEqual(params["code_challenge_method"], "S256")
        self.assertTrue(params["code_challenge"])
        self.assertTrue(params["nonce"])
        self.assertEqual(response.cookies["sso_state"].value, params["state"])
        self.assertTrue(response.cookies["sso_state"]["httponly"])

    @override_settings(SSO_STATE_TIMEOUT=120)
    def test_the_state_window_follows_the_setting(self):
        """
        The anti-CSRF window is configurable so a deployment can line it up with
        the Keycloak realm "login timeout"
        """
        response = self.client.get(self.url_login)

        self.assertEqual(int(response.cookies["sso_state"]["max-age"]), 120)

    def test_a_window_of_zero_or_less_falls_back_to_the_default(self):
        """
        A state that is born expired -and a cookie the browser drops at once-
        would leave no SSO login able to finish
        """
        for timeout in (0, -30, True, "600"):
            with self.subTest(timeout=timeout), override_settings(
                SSO_STATE_TIMEOUT=timeout
            ):
                response, params = self.start()

                self.assertEqual(
                    int(response.cookies["sso_state"]["max-age"]), 600
                )
                self.assertIsNotNone(cache.get(f"sso_state_{params['state']}"))

    def test_a_restart_marks_the_new_state_so_it_only_bounces_once(self):
        """
        A login the callback bounced back here (retry=1) mints a state the
        callback can recognise as the retry, so a second failure stops instead
        of looping; a first attempt is not marked
        """
        first = self.client.get(self.url_login)
        self.assertTrue(first.cookies["sso_state"].value.startswith("n_"))

        retried = self.client.get(self.url_login, {"retry": "1"})
        self.assertTrue(retried.cookies["sso_state"].value.startswith("r_"))

    def test_a_callback_from_another_browser_restarts_the_flow_once(self):
        """
        The cookie is gone, so this callback cannot be accepted (an attacker's
        finished login is never taken). The Keycloak session may still be alive,
        so the flow starts over once -with this browser's own fresh state- and
        no session code from this callback is handed back
        """
        _, params = self.start()
        self.client.cookies.pop("sso_state")

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": params["state"]}
        )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertIn(reverse("sso-login"), response.url)
        self.assertIn("retry=1", response.url)
        self.assertNotIn("#code=", response.url)

    def test_a_restart_does_not_carry_the_next_of_a_state_that_is_not_ours(self):
        """
        Somebody else can start a login with the `next` of their choice and hand
        its callback over: the restart must not look that state up, or they
        would pick the page this browser lands on once it is logged in
        """
        _, params = self.start(next="/cases/42")
        self.assertEqual(
            cache.get(f"sso_state_{params['state']}")["next"], "/cases/42"
        )
        self.client.cookies.pop("sso_state")

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": params["state"]}
        )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertEqual(response.url, f"{reverse('sso-login')}?retry=1")
        self.assertNotIn("next", response.url)

    def test_a_login_overwritten_by_another_tab_restarts_the_flow_once(self):
        """
        Two tabs start a login and the cookie keeps the state of the last one.
        The callback of the first is not this cookie's: it is not accepted, it
        does not use up the login of the other tab, and it starts over once
        """
        _, first = self.start()
        _, second = self.start()
        self.assertNotEqual(first["state"], second["state"])
        self.assertEqual(self.client.cookies["sso_state"].value, second["state"])

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": first["state"]}
        )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertEqual(response.url, f"{reverse('sso-login')}?retry=1")
        self.assertIsNotNone(cache.get(f"sso_state_{second['state']}"))

    def test_a_state_that_was_never_started_restarts_the_flow_once(self):
        """
        The cookie matches the state but the login behind it expired (or never
        existed): start the flow over once instead of showing an error
        """
        self.client.cookies["sso_state"] = "n_made-up"

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": "n_made-up"}
        )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertIn(reverse("sso-login"), response.url)
        self.assertIn("retry=1", response.url)
        self.assertNotIn("#code=", response.url)

    def test_a_retry_that_still_has_no_cookie_goes_to_the_login_screen(self):
        """
        The automatic retry bounces only once: a second failure -here the cookie
        is still missing- lands on the login screen, it does not loop
        """
        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": "r_made-up"}
        )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertIn("#error=expired", response.url)
        self.assertNotIn(reverse("sso-login"), response.url)

    def test_a_retry_with_an_expired_state_goes_to_the_login_screen(self):
        """
        The retry matched its cookie but its state is already gone from the
        cache: give up on the login screen rather than restart again
        """
        self.client.cookies["sso_state"] = "r_made-up"

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": "r_made-up"}
        )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertIn("#error=expired", response.url)
        self.assertNotIn(reverse("sso-login"), response.url)

    def test_a_state_that_is_not_ascii_is_not_an_error_of_the_server(self):
        """
        The state of the query is whatever the request says: one that cannot be
        compared as text is a state that does not match, not a 500
        """
        self.client.cookies["sso_state"] = "n_made-up"

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": "n_ñandú"}
        )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertEqual(response.url, f"{reverse('sso-login')}?retry=1")

    def test_giving_up_forgets_the_cookie_of_the_login(self):
        """
        The login screen is the end of this attempt: its cookie is removed, on
        the path it was set, so nothing of it is left for the next one
        """
        self.client.cookies["sso_state"] = "r_made-up"

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": "r_made-up"}
        )

        self.assertIn("#error=expired", response.url)
        self.assertEqual(response.cookies["sso_state"].value, "")
        self.assertEqual(response.cookies["sso_state"]["max-age"], 0)
        self.assertEqual(response.cookies["sso_state"]["path"], self.url_callback)

    @override_settings(OIDC_REDIRECT_URL="")
    def test_without_a_frontend_to_go_back_to_the_error_is_answered_as_is(self):
        response = self.client.get(self.url_callback, {"state": "whatever"})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.json(), {"error": "invalid"})

    def test_a_callback_without_a_code_is_sent_back_to_the_login(self):
        response = self.client.get(self.url_callback, {"state": "whatever"})

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertIn("#error=invalid", response.url)

    def test_a_callback_without_a_state_is_sent_back_to_the_login(self):
        response = self.client.get(self.url_callback, {"code": "whatever"})

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertIn("#error=invalid", response.url)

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

    @patch("ngen.views.sso.SsoCallbackView._verify_id_token")
    @patch("ngen.views.sso.SsoCallbackView._get_jwks", return_value={})
    @patch("ngen.views.sso.SsoCallbackView._get_userinfo", return_value={})
    @patch("ngen.views.sso.SsoCallbackView._exchange_code")
    def test_the_retry_logs_in_when_it_comes_back_right(
        self, exchange, userinfo, jwks, verify
    ):
        """
        The marker of the retry only stops a second restart: a retried login
        that matches its cookie and its stored state is a login like any other
        """
        _, params = self.start(retry="1")
        self.assertTrue(params["state"].startswith("r_"))
        exchange.return_value = {"id_token": "token", "access_token": "access"}
        verify.return_value = {"email": "ngen@ngen.com", "nonce": params["nonce"]}

        response = self.client.get(
            self.url_callback, {"code": "whatever", "state": params["state"]}
        )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertIn("#code=", response.url)
        self.assertNotIn("#error=", response.url)
        # The state is spent: the same callback cannot be played again
        self.assertIsNone(cache.get(f"sso_state_{params['state']}"))

    def throttled_sso(self):
        """One request a minute, the way the suite of the refresh does it"""
        return patch.dict(
            "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
            {"sso": "1/min"},
        )

    def test_a_throttled_login_in_a_browser_goes_to_the_login_screen(self):
        """
        A browser that navigates here and is refused for asking too often would
        be left in front of the JSON of the 429: it is sent to the login screen
        with the reason instead, and not back to sso-login, which would loop
        """
        with self.throttled_sso():
            self.client.get(self.url_login, HTTP_ACCEPT="text/html")

            response = self.client.get(
                self.url_login,
                {"next": "https://evil.test/"},
                HTTP_ACCEPT="text/html,application/xhtml+xml,*/*;q=0.8",
            )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertEqual(
            response.url, "http://testserver/sso-callback#error=throttled"
        )
        # The login of another tab is still on its way: its cookie is not touched
        self.assertNotIn("sso_state", response.cookies)

    def test_a_throttled_callback_in_a_browser_goes_to_the_login_screen(self):
        with self.throttled_sso():
            _, params = self.start()

            response = self.client.get(
                self.url_callback,
                {"code": "whatever", "state": params["state"]},
                HTTP_ACCEPT="text/html",
            )

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertEqual(
            response.url, "http://testserver/sso-callback#error=throttled"
        )
        # The callback was never looked at: its state is not spent
        self.assertIsNotNone(cache.get(f"sso_state_{params['state']}"))

    def test_a_throttled_client_of_the_api_is_still_answered_429(self):
        """
        Only a navigation is redirected: whoever does not ask for html gets the
        429 and how long to wait, as with any other endpoint
        """
        with self.throttled_sso():
            self.client.get(self.url_login)

            for accept in (
                {},
                {"HTTP_ACCEPT": "application/json"},
                {"HTTP_ACCEPT": "*/*"},
                {"HTTP_ACCEPT": "application/json, text/plain, */*"},
            ):
                with self.subTest(accept=accept):
                    response = self.client.get(self.url_login, **accept)

                    self.assertEqual(
                        response.status_code, status.HTTP_429_TOO_MANY_REQUESTS
                    )
                    self.assertIn("Retry-After", response)

    def test_the_exchange_of_the_frontend_is_still_answered_429(self):
        """
        The exchange is a request of the frontend and not a navigation, even if
        it says it accepts html: the frontend shows the message by itself
        """
        with self.throttled_sso():
            self.client.get(self.url_login)

            response = self.client.post(
                reverse("sso-exchange"), {"code": "whatever"}, HTTP_ACCEPT="text/html"
            )

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("Retry-After", response)

    def test_a_restart_that_is_throttled_ends_on_the_login_screen(self):
        """
        The automatic retry asks sso-login once more: when that is one request
        too many the browser is left on the login screen, it does not bounce
        """
        with patch.dict(
            "rest_framework.throttling.SimpleRateThrottle.THROTTLE_RATES",
            {"sso": "2/min"},
        ):
            _, params = self.start()
            self.client.cookies.pop("sso_state")
            restart = self.client.get(
                self.url_callback,
                {"code": "whatever", "state": params["state"]},
                HTTP_ACCEPT="text/html",
            )
            self.assertEqual(restart.url, f"{reverse('sso-login')}?retry=1")

            response = self.client.get(restart.url, HTTP_ACCEPT="text/html")

        self.assertEqual(response.status_code, status.HTTP_302_FOUND)
        self.assertEqual(
            response.url, "http://testserver/sso-callback#error=throttled"
        )

    def test_being_sent_to_the_login_screen_does_not_use_up_the_rate(self):
        """
        Only the requests that were let through are counted, so the refused
        navigations -and the redirect that answers them- do not make the wait
        any longer
        """
        with self.throttled_sso():
            self.client.get(self.url_login, HTTP_ACCEPT="text/html")
            # The key under which rest framework keeps the requests it let in
            key = ScopedRateThrottle.cache_format % {
                "scope": "sso",
                "ident": "127.0.0.1",
            }
            counted = cache.get(key)
            self.assertEqual(len(counted), 1)

            for _ in range(3):
                response = self.client.get(self.url_login, HTTP_ACCEPT="text/html")
                self.assertIn("#error=throttled", response.url)

            self.assertEqual(cache.get(key), counted)

    @override_settings(OIDC_REDIRECT_URL="")
    def test_a_throttled_browser_with_no_frontend_to_go_to_is_answered_429(self):
        with self.throttled_sso():
            self.client.get(self.url_login, HTTP_ACCEPT="text/html")

            response = self.client.get(self.url_login, HTTP_ACCEPT="text/html")

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
