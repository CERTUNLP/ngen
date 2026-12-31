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
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from ngen.views.auth import set_refresh_cookie

logger = logging.getLogger(__name__)

SSO_STATE_TIMEOUT = 600
SSO_EXCHANGE_TIMEOUT = 60
SSO_STATE_COOKIE = "sso_state"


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


class SsoLoginView(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_scope = "sso"

    def get(self, request):
        if not settings.OIDC_ENABLED:
            return Response(
                {"error": "SSO is not enabled"},
                status=status.HTTP_404_NOT_FOUND,
            )

        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        next_url = request.GET.get("next", settings.OIDC_REDIRECT_URL)

        if not _is_safe_redirect(next_url):
            next_url = settings.OIDC_REDIRECT_URL

        cache.set(
            f"sso_state_{state}",
            {"next": next_url, "nonce": nonce, "code_verifier": code_verifier},
            timeout=SSO_STATE_TIMEOUT,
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
            max_age=SSO_STATE_TIMEOUT,
            httponly=True,
            secure=not settings.DEBUG,
            samesite="Lax",
            path=reverse("sso-callback"),
        )
        return response


class SsoCallbackView(APIView):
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

        if not code:
            return JsonResponse(
                {"error": "Authorization code not provided"},
                status=400,
            )

        if not state:
            return JsonResponse(
                {"error": "Missing state parameter"},
                status=400,
            )

        if not secrets.compare_digest(state, request.COOKIES.get(SSO_STATE_COOKIE, "")):
            logger.warning("SSO callback from a browser that did not start the login")
            return JsonResponse(
                {"error": "Invalid state parameter"},
                status=400,
            )

        started = cache.get(f"sso_state_{state}")
        if started is None:
            logger.warning("SSO callback with invalid or expired state")
            return JsonResponse(
                {"error": "Invalid or expired state parameter"},
                status=400,
            )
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
            exchange_browser = secrets.token_urlsafe(32)
            cache.set(
                f"sso_exchange_{exchange_code}",
                {
                    "browser": exchange_browser,
                    "session": {"access_token": access_jwt, "user_data": user_data},
                },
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
            # The code travels in a url, so on its own it does not say who is
            # presenting it: the browser that finished this login, which the
            # state already checked is the one that started it, is the only one
            # that gets the other half
            response.set_cookie(
                _exchange_cookie(exchange_code),
                exchange_browser,
                max_age=SSO_EXCHANGE_TIMEOUT,
                httponly=True,
                secure=not settings.DEBUG,
                samesite="Lax",
                path=reverse("sso-exchange"),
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


def _exchange_cookie(exchange_code):
    """
    The name of the cookie that goes with an exchange code. Each code has its
    own, so two tabs that finish a login at the same time do not overwrite each
    other's
    """
    digest = hashlib.sha256(exchange_code.encode()).hexdigest()
    return f"sso_exchange_{digest[:16]}"


class SsoExchangeView(APIView):
    """
    Trades the code the callback left in the url for the session. The code is
    good for one try, for SSO_EXCHANGE_TIMEOUT seconds, and only together with
    the cookie the callback gave to the browser that did the login: otherwise a
    link with somebody else's code would log whoever opens it into that account
    """

    authentication_classes = []
    permission_classes = [permissions.AllowAny]
    throttle_scope = "sso"

    def _refuse(self):
        # The same answer whatever failed: which half was wrong is not something
        # to tell whoever is asking
        return JsonResponse({"error": "Invalid or expired exchange code"}, status=400)

    def post(self, request):
        if not settings.OIDC_ENABLED:
            return Response(
                {"error": "SSO is not enabled"},
                status=status.HTTP_404_NOT_FOUND,
            )

        exchange_code = str(request.data.get("code") or "")
        if not exchange_code:
            return JsonResponse({"error": "Missing exchange code"}, status=400)

        key = f"sso_exchange_{exchange_code}"
        exchange = cache.get(key)
        # Only one request gets to delete the key, so two that arrive together
        # with the same code cannot both take the session. It is spent before
        # looking at who asks: a code that reached another browser is not worth
        # anything anymore
        if exchange is None or not cache.delete(key):
            logger.warning("SSO exchange with an invalid, used or expired code")
            return self._refuse()

        # As bytes: compare_digest refuses text that is not ascii, and the
        # cookie is whatever the request says
        cookie = _exchange_cookie(exchange_code)
        browser = request.COOKIES.get(cookie, "")
        if not browser:
            # Another browser, or this one if the frontend and the api are not
            # on the same site: it does not send the cookie then
            logger.warning("SSO exchange without the cookie of the login")
            return self._refuse()
        if not secrets.compare_digest(
            browser.encode(), exchange.get("browser", "").encode()
        ):
            logger.warning("SSO exchange with a cookie that is not of this login")
            return self._refuse()

        response = JsonResponse(exchange["session"])
        response.delete_cookie(cookie, path=reverse("sso-exchange"))
        return response
