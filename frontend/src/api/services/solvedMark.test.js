import { beforeEach, describe, expect, it, vi } from "vitest";

/**
 * The solved mark goes through the API the event or the case was read from,
 * and what the API answers is what the user is told.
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
  default: { t: (key, values) => (values ? `${key} ${JSON.stringify(values)}` : key) }
}));

const { markSolved, unmarkSolved } = await import("./events");
const { markCaseEventsSolved, unmarkCaseEventsSolved } = await import("./cases");

const uuid = "0f0e0d0c-0b0a-4a09-8807-060504030201";

describe("solved mark of an event", () => {
  beforeEach(() => {
    post.mockReset();
    setAlert.mockReset();
  });

  it("marks an event of a network admin through their API", async () => {
    post.mockResolvedValue({ data: {} });

    await markSolved({ url: "http://localhost/api/networkadmin/event/7/", uuid });

    expect(post).toHaveBeenCalledWith(`networkadmin/event/marksolved/${uuid}/`);
    expect(setAlert).toHaveBeenCalledWith("ngen.event.solved.mark.success", "success", "event");
  });

  it("unmarks an event of an analyst through the API of the analysts", async () => {
    post.mockResolvedValue({ data: {} });

    await unmarkSolved({ url: "http://localhost/api/event/7/", uuid });

    expect(post).toHaveBeenCalledWith(`event/unmarksolved/${uuid}/`);
    expect(setAlert).toHaveBeenCalledWith("ngen.event.solved.unmark.success", "success", "event");
  });

  it("tells why the API refused, and rejects", async () => {
    const error = { response: { status: 403, data: { detail: "User is not a contact of the network" } } };
    post.mockRejectedValue(error);

    await expect(markSolved({ url: "http://localhost/api/networkadmin/event/7/", uuid })).rejects.toBe(error);

    expect(setAlert).toHaveBeenCalledWith("User is not a contact of the network", "error", "event");
  });

  it("falls back to its own message when the API gave none", async () => {
    post.mockRejectedValue(new Error("Network Error"));

    await expect(unmarkSolved({ url: "http://localhost/api/event/7/", uuid })).rejects.toThrow("Network Error");

    expect(setAlert).toHaveBeenCalledWith("ngen.event.solved.unmark.error", "error", "event");
  });
});

describe("solved mark of the events of a case", () => {
  beforeEach(() => {
    post.mockReset();
    setAlert.mockReset();
  });

  it("marks through the url of the case and tells how many were left out", async () => {
    const data = { marked: 1, already_solved: 0, skipped: 1 };
    post.mockResolvedValue({ data });

    await markCaseEventsSolved("http://localhost/api/networkadmin/case/3/");

    expect(post).toHaveBeenCalledWith("http://localhost/api/networkadmin/case/3/marksolved/");
    expect(setAlert).toHaveBeenCalledWith(`ngen.case.events_solved.mark.success ${JSON.stringify(data)}`, "success", "case");
  });

  it("unmarks through the url of the case", async () => {
    const data = { unmarked: 2, not_solved: 0, skipped: 0 };
    post.mockResolvedValue({ data });

    await unmarkCaseEventsSolved("http://localhost/api/case/3/");

    expect(post).toHaveBeenCalledWith("http://localhost/api/case/3/unmarksolved/");
    expect(setAlert).toHaveBeenCalledWith(`ngen.case.events_solved.unmark.success ${JSON.stringify(data)}`, "success", "case");
  });

  it("tells the error and rejects", async () => {
    const error = { response: { status: 404, data: { detail: "Not found." } } };
    post.mockRejectedValue(error);

    await expect(markCaseEventsSolved("http://localhost/api/networkadmin/case/9/")).rejects.toBe(error);

    expect(setAlert).toHaveBeenCalledWith("Not found.", "error", "case");
  });
});
