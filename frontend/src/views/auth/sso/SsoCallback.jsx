import React, { useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { LOGIN } from "../../../store/actions";
import { COMPONENT_URL } from "../../../config/constant";
import { sessionPayload } from "../../../api/services/auth";
import setAlert from "../../../utils/setAlert";
import store from "../../../store";
import Loader from "../../../components/Loader/Loader";

// The backend sends a reason in the fragment when the login cannot go on (an
// expired or mismatched state, too many attempts): turn it into the message the
// login screen shows
const ssoErrorMessage = (t, reason) => {
  if (reason === "expired") return t("ngen.auth.sso.expired");
  if (reason === "throttled") return t("ngen.auth.sso.throttled");
  return t("ngen.auth.sso.error");
};

// Where to go after the login comes in the fragment, which is whatever the link
// that brought the browser here says: only a path of this application is taken
// ("//host" and "/\host" are other sites for a browser, which also drops tabs
// and line breaks before reading a url)
const safeNext = (next) => (next && /^\/(?![/\\])\S*$/.test(next) ? next : "/home");

const SsoCallback = () => {
  const navigate = useNavigate();
  // This is the first screen the browser loads when it comes back from the
  // provider, so the translations may still be on their way: the hook waits for
  // them (i18next.t would hand back the bare key as the message)
  const { t } = useTranslation();
  const handled = useRef(false);

  useEffect(() => {
    // The code is worth one exchange: a new `t` (the language changing under
    // us) must not send it twice nor repeat the message
    if (handled.current) return;
    handled.current = true;

    // The api answers with the code in the fragment, which the browser keeps to
    // itself: it never reaches a server log nor the referer of the page
    const fragment = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    const exchangeCode = fragment.get("code");
    const errorReason = fragment.get("error");
    const nextUrl = safeNext(fragment.get("next"));

    // The login expired, was never this browser's or was refused for asking too
    // often: show why and let the user start over from the login screen instead
    // of leaving them on a blank page
    if (errorReason) {
      setAlert(ssoErrorMessage(t, errorReason), "error");
      navigate("/login", { replace: true });
      return;
    }

    if (!exchangeCode) {
      navigate("/login", { replace: true });
      return;
    }

    const apiServer = localStorage.getItem("API_SERVER") || "";

    fetch(apiServer + COMPONENT_URL.ssoExchange, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: exchangeCode })
    })
      .then((res) => {
        // Asking too often is refused with a 429: it has its own message
        if (res.status === 429) throw Object.assign(new Error("Exchange throttled"), { reason: "throttled" });
        if (!res.ok) throw new Error("Exchange failed");
        return res.json();
      })
      .then((data) => {
        const { dispatch } = store;

        dispatch({
          type: LOGIN,
          payload: {
            user: data.user_data,
            ...sessionPayload(data.access_token)
          }
        });

        navigate(nextUrl, { replace: true });
      })
      .catch((error) => {
        console.error("SSO exchange error:", error);
        setAlert(ssoErrorMessage(t, error.reason), "error");
        navigate("/login", { replace: true });
      });
  }, [navigate, t]);

  return <Loader />;
};

export default SsoCallback;
