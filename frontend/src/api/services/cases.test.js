import { beforeEach, describe, expect, it, vi } from "vitest";
import { isNetworkAdminCase } from "../../utils/networkAdminCase";

/**
 * A network admin solves a case through the endpoint of the case itself, and
 * the table tells their cases from the ones of an analyst by the url.
 */

const post = vi.fn();
const setAlert = vi.fn();

vi.mock("../api", () => ({
  default: {
    post: (...args) => post(...args)
  }
}));
vi.mock("../../utils/setAlert", () => ({
  default: (...args) => setAlert(...args)
}));
vi.mock("i18next", () => ({
  default: { t: (key) => key }
}));

const { solveCase } = await import("./cases");

describe("solveCase", () => {
  beforeEach(() => {
    post.mockReset();
    setAlert.mockReset();
  });

  it("posts to the solve action of the case and tells the user", async () => {
    const response = { data: { detail: "Case solved" } };
    post.mockResolvedValue(response);

    await expect(solveCase("http://localhost/api/networkadmin/case/7/")).resolves.toBe(response);

    expect(post).toHaveBeenCalledWith("http://localhost/api/networkadmin/case/7/solve/");
    expect(setAlert).toHaveBeenCalledWith("ngen.case.solve.success", "success", "case");
  });

  it("leaves the error to the caller, who knows what the API answered", async () => {
    const error = { response: { status: 403, data: { detail: "not yours" } } };
    post.mockRejectedValue(error);

    await expect(solveCase("http://localhost/api/networkadmin/case/7/")).rejects.toBe(error);

    expect(setAlert).not.toHaveBeenCalled();
  });
});

describe("isNetworkAdminCase", () => {
  it("is a case read through the network admin API", () => {
    expect(isNetworkAdminCase({ url: "http://localhost/api/networkadmin/case/7/" })).toBe(true);
  });

  it("is not a case of the analyst API, nor one without a url", () => {
    expect(isNetworkAdminCase({ url: "http://localhost/api/case/7/" })).toBe(false);
    expect(isNetworkAdminCase({})).toBe(false);
    expect(isNetworkAdminCase(undefined)).toBe(false);
  });
});
