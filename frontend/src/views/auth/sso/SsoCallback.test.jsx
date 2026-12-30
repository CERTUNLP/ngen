import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, waitFor } from "@testing-library/react";
import SsoCallback from "./SsoCallback";

/**
 * What is covered here is where the browser ends up when it comes back from
 * the provider: with a reason to give up it goes to the login screen saying
 * why -in words, not with the key of the message-, and with a code it trades
 * it for the session once.
 */

const navigate = vi.fn();
const dispatch = vi.fn();
const setAlert = vi.fn();

vi.mock("react-router-dom", () => ({
  useNavigate: () => navigate
}));
// The message has to be the one the hook translates. A new `t` on every render
// is what a change of language looks like from inside the component
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key) => `translated:${key}` })
}));
vi.mock("../../../store", () => ({
  default: { dispatch: (...args) => dispatch(...args) }
}));
vi.mock("../../../utils/setAlert", () => ({
  default: (...args) => setAlert(...args)
}));
vi.mock("../../../api/services/auth", () => ({
  sessionPayload: (token) => ({ token })
}));
vi.mock("../../../components/Loader/Loader", () => ({
  default: () => null
}));

const landWith = (fragment) => {
  window.location.hash = fragment;
  return render(<SsoCallback />);
};

beforeEach(() => {
  navigate.mockReset();
  dispatch.mockReset();
  setAlert.mockReset();
  localStorage.setItem("API_SERVER", "http://api.test/api/");
  globalThis.fetch = vi.fn();
});

afterEach(() => {
  cleanup();
  window.location.hash = "";
});

describe("SsoCallback", () => {
  it("says the login expired and goes to the login screen", () => {
    landWith("#error=expired");

    expect(setAlert).toHaveBeenCalledTimes(1);
    expect(setAlert).toHaveBeenCalledWith("translated:ngen.auth.sso.expired", "error");
    expect(navigate).toHaveBeenCalledWith("/login", { replace: true });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("says there were too many attempts when the login was throttled", () => {
    landWith("#error=throttled");

    expect(setAlert).toHaveBeenCalledTimes(1);
    expect(setAlert).toHaveBeenCalledWith("translated:ngen.auth.sso.throttled", "error");
    expect(navigate).toHaveBeenCalledWith("/login", { replace: true });
    // Nothing is asked of the api: saying so costs nothing of the rate
    expect(fetch).not.toHaveBeenCalled();
  });

  it("gives the general message for any other reason", () => {
    landWith("#error=invalid");

    expect(setAlert).toHaveBeenCalledWith("translated:ngen.auth.sso.error", "error");
    expect(navigate).toHaveBeenCalledWith("/login", { replace: true });
  });

  it("does not trade the code when there is a reason to give up", () => {
    landWith("#error=expired&code=abc");

    expect(fetch).not.toHaveBeenCalled();
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("goes to the login screen without a message when there is nothing to do", () => {
    landWith("");

    expect(setAlert).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith("/login", { replace: true });
  });

  it("says the login failed when the code is not taken", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    fetch.mockResolvedValue({ ok: false });

    landWith("#code=abc");

    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/login", { replace: true }));
    expect(setAlert).toHaveBeenCalledWith("translated:ngen.auth.sso.error", "error");
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("says there were too many attempts when the exchange is throttled", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    fetch.mockResolvedValue({ ok: false, status: 429 });

    landWith("#code=abc");

    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/login", { replace: true }));
    expect(setAlert).toHaveBeenCalledWith("translated:ngen.auth.sso.throttled", "error");
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("trades the code for the session once and goes where the login was headed", async () => {
    fetch.mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ access_token: "access", user_data: { id: 1 } })
    });

    const { rerender } = landWith("#code=abc&next=%2Fcases");
    rerender(<SsoCallback />);

    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/cases", { replace: true }));
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe("http://api.test/api/sso/exchange/");
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ code: "abc" });
    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(dispatch.mock.calls[0][0].payload).toEqual({ user: { id: 1 }, token: "access" });
    expect(setAlert).not.toHaveBeenCalled();
  });

  it.each(["https://evil.test/", "//evil.test/", "/\\evil.test/", "/\t/evil.test/", "evil"])(
    "does not follow a next that is not a path of the application (%s)",
    async (next) => {
      fetch.mockResolvedValue({
        ok: true,
        json: () => Promise.resolve({ access_token: "access", user_data: { id: 1 } })
      });

      landWith(`#code=abc&next=${encodeURIComponent(next)}`);

      await waitFor(() => expect(navigate).toHaveBeenCalledWith("/home", { replace: true }));
    }
  );
});
