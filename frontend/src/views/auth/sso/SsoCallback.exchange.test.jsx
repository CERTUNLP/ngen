import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, waitFor } from "@testing-library/react";
import { LOGIN } from "../../../store/actions";
import SsoCallback from "./SsoCallback";

/**
 * What is covered here is the trade of the code for the session: the api only
 * accepts it along with the cookie it gave this browser, so the request has to
 * carry it, and a code that is refused must not leave anybody logged in.
 */

const navigate = vi.fn();
const dispatch = vi.fn();

vi.mock("react-router-dom", () => ({
  useNavigate: () => navigate
}));
vi.mock("../../../store", () => ({
  default: { dispatch: (...args) => dispatch(...args) }
}));
vi.mock("../../../api/services/auth", () => ({
  sessionPayload: (token) => ({ token })
}));
vi.mock("../../../components/Loader/Loader", () => ({
  default: () => null
}));

const refused = {
  ok: false,
  status: 400,
  json: () => Promise.resolve({ error: "Invalid or expired exchange code" })
};

beforeEach(() => {
  navigate.mockReset();
  dispatch.mockReset();
  localStorage.setItem("API_SERVER", "http://api.test/api/");
  vi.stubGlobal("fetch", vi.fn());
  window.location.hash = "#code=the-code&next=/cases";
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
  window.location.hash = "";
});

describe("SsoCallback exchange", () => {
  it("sends the code along with the cookies, also to an api on another origin", async () => {
    fetch.mockResolvedValue({ ok: true, status: 200, json: () => Promise.resolve({ access_token: "access", user_data: { id: 1 } }) });

    render(<SsoCallback />);

    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/cases", { replace: true }));
    expect(fetch).toHaveBeenCalledTimes(1);
    const [url, options] = fetch.mock.calls[0];
    expect(url).toBe("http://api.test/api/sso/exchange/");
    expect(options).toMatchObject({ method: "POST", credentials: "include" });
    expect(JSON.parse(options.body)).toEqual({ code: "the-code" });
    expect(dispatch).toHaveBeenCalledWith({ type: LOGIN, payload: { user: { id: 1 }, token: "access" } });
  });

  // Another browser, a code already used and an expired one get the same answer
  it("goes to the login screen without a session when the code is refused", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    fetch.mockResolvedValue(refused);

    render(<SsoCallback />);

    await waitFor(() => expect(navigate).toHaveBeenCalledWith("/login", { replace: true }));
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(dispatch).not.toHaveBeenCalledWith(expect.objectContaining({ type: LOGIN }));
  });
});
