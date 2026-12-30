import base64
import hashlib
import json
import logging
import secrets
import urllib.parse

import jwt as pyjwt
import requests
from django.conf import settings
from django.contrib.auth import login as auth_login
from django.core.cache import cache
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from rest_framework import permissions, status
from rest_framework.exceptions import Throttled
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from ngen.views.auth import set_refresh_cookie

logger = logging.getLogger(__name__)

# Default lifetime of the login `state` (anti-CSRF window of the OIDC flow).
# Overridable per deployment through settings.SSO_STATE_TIMEOUT so it can be
# lined up with the Keycloak realm "login timeout"; see _state_timeout().
SSO_STATE_TIMEOUT = 600
SSO_EXCHANGE_TIMEOUT = 60
SSO_STATE_COOKIE = "sso_state"

# A one-shot marker carried inside the `state` so the server can tell a first
# attempt from the single automatic retry. It rides in the `state` (not in a
# cookie) because Keycloak echoes the `state` back even when the cookie is
# missing, which is exactly when a cookie flag would be useless and a retry
# loop would form. The prefix is cosmetic: the `state` is still a full random
# token that must match the cookie and the cache before anything is accepted.
SSO_STATE_PREFIX_FIRST = "n_"
SSO_STATE_PREFIX_RETRY = "r_"


def _get_allowed_hosts():
    from django.conf import settings

    hosts = set(settings.ALLOWED_HOSTS)
    frontend_url = settings.OIDC_REDIRECT_URL
    if frontend_url:
        parsed = urllib.parse.urlparse(frontend_url)
        if parsed.hostname:
            hosts.add(parsed.hostname)
    return list(hosts)


def _code_challenge(code_verifier):
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _is_safe_redirect(url):
    allowed = _get_allowed_hosts()
    return url_has_allowed_host_and_scheme(url, allowed_hosts=allowed if allowed else None)


def _state_timeout():
    """
    Lifetime of the login `state` (anti-CSRF window of the OIDC flow). Read
    from settings so a deployment can line it up with the Keycloak realm
    "login timeout"; it stays short on purpose and must not outlast it. Anything
    that is not a positive whole number of seconds falls back to the default.
    """
    timeout = getattr(settings, "SSO_STATE_TIMEOUT", SSO_STATE_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        # Zero or less would write a state that is already expired (and a
        # cookie the browser drops at once), so no SSO login could ever finish
        logger.warning(
            "SSO_STATE_TIMEOUT must be a positive whole number of seconds, using %s",
            SSO_STATE_TIMEOUT,
        )
        return SSO_STATE_TIMEOUT
    return timeout


def _sso_error_redirect(reason, forget_state=True):
    """
    Send the browser back to the frontend SSO landing with an error instead of
    answering a navigation with raw JSON. The landing then shows the login
    screen with a message and lets the user start the login over. The reason
    travels in the fragment, like the success code, so it stays out of the
    server logs and the referer of whatever the page loads.

    Returns None when there is no frontend to go back to, and the caller then
    answers the error as it is.
    """
    frontend_url = (settings.OIDC_REDIRECT_URL or "").rstrip("/")
    if not frontend_url:
        return None
    response = HttpResponseRedirect(f"{frontend_url}/sso-callback#error={reason}")
    if forget_state:
        response.delete_cookie(SSO_STATE_COOKIE, path=reverse("sso-callback"))
    return response


def _sso_error(reason):
    """
    The end of a login attempt that cannot go on: the login screen with the
    reason, or the raw error when there is nowhere safe to send the browser
    """
    response = _sso_error_redirect(reason)
    if response is None:
        return JsonResponse({"error": reason}, status=400)
    return response


class SsoNavigationMixin:
    """
    For the SSO endpoints the browser reaches by navigating (the login and the
    callback), not with a request of the frontend. Being refused for asking too
    often would leave the user in front of the raw 429 of the api, so a
    navigation is sent to the login screen with the reason instead, the way an
    expired login is.

    It is a navigation when the request accepts html: a client of the api (a
    script, a monitor, the fetch of the frontend) does not, and keeps getting
    the 429 with its Retry-After. The destination is the fixed frontend URL, it
    is not sso-login, and the landing asks the SSO endpoints for nothing when it
    is given a reason: the redirect cannot loop, and it costs nothing of the
    rate, which only counts the requests that were let through. The state
    cookie is left alone: this request never got to look at any login.
    """

    def handle_exception(self, exc):
        accept = self.request.META.get("HTTP_ACCEPT", "").lower()
        if isinstance(exc, Throttled) and "text/html" in accept:
            response = _sso_error_redirect("throttled", forget_state=False)
            if response is not None:
                logger.warning("SSO navigation throttled, sent to the login screen")
                return response
        return super().handle_exception(exc)


def _restart_sso():
    """
    Start the SSO login over once, without a prompt. A fresh `state` is minted
    and validated as always, so an invalid callback is never accepted -the flow
    just begins again. If the Keycloak session is still alive it answers the new
    authorization request immediately and the user ends up logged in having seen
    nothing; if it is not, Keycloak shows its own login. The retry marker rides
    in the new `state` (SSO_STATE_PREFIX_RETRY), so a login that keeps failing
    can only bounce once before it falls back to the login screen.

    The target is our own sso-login endpoint and, from there, the fixed
    OIDC_OP_AUTHORIZATION_ENDPOINT: no part of the destination comes from the
    request, so there is no open redirect. No `next` is carried over either: the
    callback being restarted was not accepted, so nothing its `state` points to
    can be trusted -it may belong to a login somebody else started- and the
    retried login lands on the default page.
    """
    return HttpResponseRedirect(f"{reverse('sso-login')}?retry=1")


class SsoLoginView(SsoNavigationMixin, APIView):
    permission_classes = [permissions.AllowAny]
    throttle_scope = "sso"

    def get(self, request):
        if not settings.OIDC_ENABLED:
            return Response(
                {"error": "SSO is not enabled"},
                status=status.HTTP_404_NOT_FOUND,
            )

        # A login that the callback bounced back here carries retry=1 so its new
        # state is marked, and a second failure stops instead of looping
        retried = request.GET.get("retry") == "1"
        prefix = SSO_STATE_PREFIX_RETRY if retried else SSO_STATE_PREFIX_FIRST
        state = prefix + secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        state_timeout = _state_timeout()
        next_url = request.GET.get("next", settings.OIDC_REDIRECT_URL)

        if not _is_safe_redirect(next_url):
            next_url = settings.OIDC_REDIRECT_URL

        cache.set(
            f"sso_state_{state}",
            {"next": next_url, "nonce": nonce, "code_verifier": code_verifier},
            timeout=state_timeout,
        )

        redirect_uri = request.build_absolute_uri(reverse("sso-callback"))
        params = {
            "response_type": "code",
            "client_id": settings.OIDC_RP_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "scope": settings.OIDC_RP_SCOPES,
            "state": state,
            "nonce": nonce,
            # The code is only worth something to whoever started the flow
            "code_challenge": _code_challenge(code_verifier),
            "code_challenge_method": "S256",
        }
        auth_url = f"{settings.OIDC_OP_AUTHORIZATION_ENDPOINT}?{urllib.parse.urlencode(params)}"

        response = HttpResponseRedirect(auth_url)
        # The callback has to be the browser that asked for the login, or an
        # attacker can hand its own half finished login to somebody else and
        # have them land inside its account
        response.set_cookie(
            SSO_STATE_COOKIE,
            state,
            max_age=state_timeout,
            httponly=True,
            secure=not settings.DEBUG,
            samesite="Lax",
            path=reverse("sso-callback"),
        )
        return response


class SsoCallbackView(SsoNavigationMixin, APIView):
    permission_classes = [permissions.AllowAny]
    throttle_scope = "sso"

    def _exchange_code(self, code, redirect_uri, code_verifier=None):
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": settings.OIDC_RP_CLIENT_ID,
            "client_secret": settings.OIDC_RP_CLIENT_SECRET,
        }
        if code_verifier:
            data["code_verifier"] = code_verifier
        token_response = requests.post(
            settings.OIDC_OP_TOKEN_ENDPOINT,
            data=data,
            timeout=30,
        )
        token_response.raise_for_status()
        return token_response.json()

    def _get_jwks(self):
        jwks_response = requests.get(
            settings.OIDC_OP_JWKS_ENDPOINT,
            timeout=30,
        )
        jwks_response.raise_for_status()
        return jwks_response.json()

    def _get_userinfo(self, access_token):
        if not settings.OIDC_OP_USER_ENDPOINT:
            logger.warning("SSO: OIDC_OP_USER_ENDPOINT not configured, skipping UserInfo")
            return {}
        try:
            userinfo_response = requests.get(
                settings.OIDC_OP_USER_ENDPOINT,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=30,
            )
            userinfo_response.raise_for_status()
            data = userinfo_response.json()
            logger.debug("SSO: UserInfo fetched, keys=%s", list(data.keys()))
            return data
        except Exception as e:
            logger.warning("SSO: UserInfo fetch failed: %s", e)
            return {}

    def _verify_id_token(self, id_token, jwks_data):
        unverified_header = pyjwt.get_unverified_header(id_token)
        kid = unverified_header.get("kid")
        alg = unverified_header.get("alg", "")

        signing_key = None

        if alg and alg.startswith("HS"):
            signing_key = settings.OIDC_RP_CLIENT_SECRET
        elif jwks_data:
            for key_data in jwks_data.get("keys", []):
                kty = key_data.get("kty", "")
                if kid and key_data.get("kid") != kid:
                    continue
                if kty in ("RSA",):
                    signing_key = pyjwt.algorithms.RSAAlgorithm.from_jwk(
                        json.dumps(key_data)
                    )
                elif kty in ("EC",):
                    signing_key = pyjwt.algorithms.ECAlgorithm.from_jwk(
                        json.dumps(key_data)
                    )
                elif kty in ("OKP",):
                    signing_key = pyjwt.algorithms.OKPAlgorithm.from_jwk(
                        json.dumps(key_data)
                    )
                if signing_key is not None:
                    break

        if signing_key is None:
            raise pyjwt.InvalidKeyError("Invalid token signing key")

        return pyjwt.decode(
            id_token,
            signing_key,
            algorithms=[settings.OIDC_RP_SIGN_ALGO],
            audience=settings.OIDC_RP_CLIENT_ID,
            options={"verify_exp": True},
        )

    def get(self, request):
        if not settings.OIDC_ENABLED:
            return Response(
                {"error": "SSO is not enabled"},
                status=status.HTTP_404_NOT_FOUND,
            )

        code = request.GET.get("code")
        state = request.GET.get("state", "")
        # Marked in the state by sso-login when _restart_sso sent the browser
        # there (retry=1), so it survives the round trip to Keycloak even when
        # the cookie does not. Anybody can ask for a marked state: all it does
        # is give up the one automatic retry
        already_retried = state.startswith(SSO_STATE_PREFIX_RETRY)

        if not code:
            # A navigation that lands here without a code never came from
            # Keycloak; restarting it could loop, so send it to the login screen
            return _sso_error("invalid")

        if not state:
            return _sso_error("invalid")

        # As bytes: compare_digest refuses text that is not ascii, and the state
        # of the query is whatever the request says
        cookie_state = request.COOKIES.get(SSO_STATE_COOKIE, "")
        if not secrets.compare_digest(state.encode(), cookie_state.encode()):
            # The cookie is gone or does not match (its window passed, another
            # tab overwrote it, the login finished in another browser). The
            # Keycloak session may still be alive, so start the flow over once
            # and the user is logged back in with no prompt; only if this was
            # already the retry do we give up and show the login screen. The
            # state is never accepted here, it is only regenerated: it is not
            # even looked up, so the `next` of a login started somewhere else
            # cannot choose where this browser lands.
            logger.warning("SSO callback state does not match the browser cookie")
            if already_retried:
                return _sso_error("expired")
            return _restart_sso()

        started = cache.get(f"sso_state_{state}")
        if started is None:
            logger.warning("SSO callback with invalid or expired state")
            if already_retried:
                return _sso_error("expired")
            return _restart_sso()
        cache.delete(f"sso_state_{state}")
        next_url = started["next"]

        try:
            redirect_uri = request.build_absolute_uri(reverse("sso-callback"))

            token_data = self._exchange_code(
                code, redirect_uri, started.get("code_verifier")
            )
            id_token = token_data.get("id_token", "")

            if not id_token:
                return JsonResponse(
                    {"error": "Authentication failed"},
                    status=400,
                )

            jwks_data = self._get_jwks()
            claims = self._verify_id_token(id_token, jwks_data)
            logger.debug("SSO: ID token claims keys=%s", list(claims.keys()))

            # The token has to be the answer to this login and not one replayed
            # from another
            if not secrets.compare_digest(
                str(claims.get("nonce", "")), started["nonce"]
            ):
                logger.warning("SSO id token does not answer this login")
                return JsonResponse({"error": "Invalid nonce"}, status=401)

            userinfo = self._get_userinfo(token_data.get("access_token", ""))
            if userinfo:
                claims = {**claims, **userinfo}
                logger.debug("SSO: merged claims keys=%s", list(claims.keys()))
            else:
                logger.debug("SSO: no userinfo data returned")

            from ngen.backends import NgenOidcBackend

            backend = NgenOidcBackend()
            user = backend.authenticate(
                request,
                claims=claims,
                id_token=id_token,
                access_token=token_data.get("access_token", ""),
            )

            if not user:
                return JsonResponse(
                    {"error": "User not found or not authorized"},
                    status=401,
                )

            auth_login(request, user, backend="ngen.backends.NgenOidcBackend")

            refresh = RefreshToken.for_user(user)
            access_jwt = str(refresh.access_token)

            from django.contrib.auth.models import Permission
            from rest_framework.reverse import reverse as drf_reverse

            perms = (
                Permission.objects.filter(group__in=user.groups.all())
                | user.user_permissions.all()
            )
            perms = sorted({p.codename for p in perms.distinct()})

            if user.priority:
                priority_url = drf_reverse(
                    "priority-detail",
                    kwargs={"pk": user.priority.id},
                    request=request,
                )
            else:
                priority_url = None

            user_data = {
                "id": user.id,
                "url": drf_reverse(
                    "user-detail",
                    kwargs={"pk": user.id},
                    request=request,
                ),
                "email": user.email,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "priority": priority_url,
                "last_login": str(user.last_login) if user.last_login else None,
                "date_joined": str(user.date_joined) if user.date_joined else None,
                "is_superuser": user.is_superuser,
                "is_staff": user.is_staff,
                "is_network_admin": user.is_network_admin,
                "permissions": perms,
            }

            exchange_code = secrets.token_urlsafe(32)
            cache.set(
                f"sso_exchange_{exchange_code}",
                {"access_token": access_jwt, "user_data": user_data},
                timeout=SSO_EXCHANGE_TIMEOUT,
            )

            frontend_url = settings.OIDC_REDIRECT_URL or ""
            if not frontend_url:
                logger.error("SSO: OIDC_REDIRECT_URL is not configured")
                return JsonResponse(
                    {"error": "SSO misconfigured"},
                    status=500,
                )
            frontend_url = frontend_url.rstrip("/")

            # In the fragment and not in the query, so that the code that is
            # worth a session does not end up in the browser history, in the
            # logs of the frontend or in the referer of whatever it loads
            redirect_url = (
                f"{frontend_url}/sso-callback"
                f"#code={exchange_code}"
                f"&next={urllib.parse.quote(next_url)}"
            )

            response = set_refresh_cookie(
                HttpResponseRedirect(redirect_url), str(refresh)
            )
            response.delete_cookie(SSO_STATE_COOKIE, path=reverse("sso-callback"))
            return response

        except pyjwt.ExpiredSignatureError:
            logger.warning("SSO token expired")
            return JsonResponse({"error": "Token expired"}, status=401)
        except pyjwt.InvalidAudienceError:
            logger.warning("SSO token audience mismatch")
            return JsonResponse({"error": "Token audience mismatch"}, status=401)
        except pyjwt.InvalidSignatureError:
            logger.warning("SSO token signature invalid")
            return JsonResponse({"error": "Token signature invalid"}, status=401)
        except (pyjwt.PyJWTError, ValueError) as e:
            logger.warning("SSO token verification failed: %s", e)
            return JsonResponse(
                {"error": "Token verification failed"},
                status=401,
            )
        except requests.RequestException:
            logger.exception("SSO provider connection failed")
            return JsonResponse(
                {"error": "Authentication service unavailable"},
                status=502,
            )
        except Exception:
            logger.exception("SSO authentication failed")
            return JsonResponse(
                {"error": "Authentication failed"},
                status=500,
            )


class SsoExchangeView(APIView):
    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_scope = "sso"

    def post(self, request):
        if not settings.OIDC_ENABLED:
            return Response(
                {"error": "SSO is not enabled"},
                status=status.HTTP_404_NOT_FOUND,
            )

        exchange_code = request.data.get("code", "")
        if not exchange_code:
            return JsonResponse({"error": "Missing exchange code"}, status=400)

        data = cache.get(f"sso_exchange_{exchange_code}")
        if not data:
            return JsonResponse({"error": "Invalid or expired exchange code"}, status=400)

        cache.delete(f"sso_exchange_{exchange_code}")
        return JsonResponse(data)
