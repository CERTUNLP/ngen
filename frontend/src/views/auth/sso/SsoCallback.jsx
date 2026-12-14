import React, { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import i18next from "i18next";
import { LOGIN } from "../../../store/actions";
import { COMPONENT_URL } from "../../../config/constant";
import { sessionPayload } from "../../../api/services/auth";
import setAlert from "../../../utils/setAlert";
import store from "../../../store";
import Loader from "../../../components/Loader/Loader";

// The backend sends a reason in the fragment when the login cannot go on (an
// expired or mismatched state): turn it into the message the login screen shows
const ssoErrorMessage = (reason) => (reason === "expired" ? i18next.t("ngen.auth.sso.expired") : i18next.t("ngen.auth.sso.error"));

const SsoCallback = () => {
  const navigate = useNavigate();

  useEffect(() => {
    // The api answers with the code in the fragment, which the browser keeps to
    // itself: it never reaches a server log nor the referer of the page
    const fragment = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    const exchangeCode = fragment.get("code");
    const errorReason = fragment.get("error");
    const nextUrl = fragment.get("next") || "/home";

    // The login expired or was never this browser's: show why and let the user
    // start over from the login screen instead of leaving them on a blank page
    if (errorReason) {
      setAlert(ssoErrorMessage(errorReason), "error");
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
        setAlert(i18next.t("ngen.auth.sso.error"), "error");
        navigate("/login", { replace: true });
      });
  }, [navigate]);

  return <Loader />;
};

export default SsoCallback;
