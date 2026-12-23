import { beforeEach, describe, expect, it, vi } from "vitest";

/**
 * A bulk delete sends one request per event and shows a single alert for all
 * of them. What is covered here is that alert, and what the caller gets back
 * to know which events are still there.
 */

const remove = vi.fn();
const setAlert = vi.fn();

vi.mock("../api", () => ({
  default: {
    delete: (...args) => remove(...args)
  }
}));
vi.mock("../../utils/setAlert", () => ({
  default: (...args) => setAlert(...args)
}));
// The translation is replaced by its key and its values, so the alert can be read
vi.mock("i18next", () => ({
  default: { t: (key, values) => (values ? `${key} ${JSON.stringify(values)}` : key) }
}));

import { deleteEvents } from "./events";

const url = (id) => `http://localhost/api/event/${id}/`;

describe("deleteEvents", () => {
  beforeEach(() => {
    remove.mockReset();
    setAlert.mockReset();
  });

  it("sends one request per event and a single success alert", async () => {
    remove.mockResolvedValue({ status: 204 });

    const summary = await deleteEvents([url(1), url(2)]);

    expect(remove.mock.calls).toEqual([[url(1)], [url(2)]]);
    expect(setAlert).toHaveBeenCalledTimes(1);
    expect(setAlert).toHaveBeenCalledWith('ngen.delete.events.success {"count":2}', "success", "event");
    expect(summary.failedUrls).toEqual([]);
  });

  it("counts the selected events deleted with an ancestor and mentions the ones not selected", async () => {
    remove.mockResolvedValue({ status: 204 });

    await deleteEvents([url(1)], { [url(1)]: { selected: 1, merged: 2, selectedUrls: [url(3)] } });

    expect(remove).toHaveBeenCalledTimes(1);
    expect(setAlert).toHaveBeenCalledWith(
      'ngen.delete.events.success {"count":2} ngen.delete.events.merged_deleted {"count":2}',
      "success",
      "event"
    );
  });

  it("resolves with the events that failed instead of rejecting", async () => {
    remove.mockImplementation((requested) =>
      requested === url(2) ? Promise.reject(new Error("refused")) : Promise.resolve({ status: 204 })
    );

    const summary = await deleteEvents([url(1), url(2), url(3)], { [url(2)]: { selected: 1, merged: 0, selectedUrls: [url(4)] } });

    expect(setAlert).toHaveBeenCalledTimes(1);
    expect(setAlert).toHaveBeenCalledWith('ngen.delete.events.error {"failed":2,"total":4}', "error", "event");
    expect(summary.failedUrls).toEqual([url(2), url(4)]);
  });
});
