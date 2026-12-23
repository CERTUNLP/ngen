import { describe, expect, it, vi } from "vitest";
import { eventId, eventInfo, getDeletionScope, loadDeletionInfo, summarizeDeletion } from "./bulkDeleteEvents";

/**
 * A bulk delete tells the user how many events will go before asking for
 * confirmation, and how many went afterwards. Both numbers depend on the merge
 * tree of the selected events, which the backend deletes whole.
 */

const url = (id) => `http://localhost/api/event/${id}/`;
const adminUrl = (id) => `http://localhost/api/networkadmin/event/${id}/`;

// Fake API over a set of events: { id: { parent, children, case } }, ids as numbers
const apiOf = (events, { failing = [], urlOf = url } = {}) =>
  vi.fn((requested) => {
    const id = eventId(requested);
    if (failing.includes(Number(id))) return Promise.reject({ response: { status: 500 } });
    const event = events[id];
    if (!event) return Promise.reject({ response: { status: 404 } });
    return Promise.resolve({
      data: {
        url: requested,
        case: event.case || null,
        parent: event.parent ? url(event.parent) : null,
        children: (event.children || []).map(urlOf)
      }
    });
  });

const scopeOf = async (selected, events, options) => {
  const { infoById } = await loadDeletionInfo(selected, apiOf(events, options));
  return getDeletionScope(selected, infoById);
};

describe("eventId", () => {
  it("is the same for the regular and the network admin URL of an event", () => {
    expect(eventId(url(7))).toBe("7");
    expect(eventId(adminUrl(7))).toBe("7");
  });
});

describe("eventInfo", () => {
  it("keeps the relations of an event as ids", () => {
    expect(eventInfo({ case: "http://localhost/api/case/3/", parent: url(1), children: [url(5), url(6)] })).toEqual({
      case: "http://localhost/api/case/3/",
      parent: "1",
      children: ["5", "6"]
    });
    expect(eventInfo({ case: null, parent: null })).toEqual({ case: null, parent: null, children: [] });
  });
});

describe("loadDeletionInfo", () => {
  it("reads the descendants of the selected events at every depth", async () => {
    const events = { 1: { children: [2] }, 2: { parent: 1, children: [3] }, 3: { parent: 2 } };
    const fetchEvent = apiOf(events);

    const { infoById, missing, error } = await loadDeletionInfo([url(1)], fetchEvent);

    expect(error).toBe(false);
    expect(missing).toEqual([]);
    expect(Object.keys(infoById).sort()).toEqual(["1", "2", "3"]);
    expect(fetchEvent).toHaveBeenCalledTimes(3);
  });

  it("asks for each event once, even if it is selected and also a descendant", async () => {
    const events = { 1: { children: [2] }, 2: { parent: 1 } };
    const fetchEvent = apiOf(events);

    await loadDeletionInfo([url(2), url(1)], fetchEvent);

    expect(fetchEvent).toHaveBeenCalledTimes(2);
  });

  it("reports the selected events that no longer exist", async () => {
    const { missing, error } = await loadDeletionInfo([url(1), url(9)], apiOf({ 1: {} }));

    expect(error).toBe(false);
    expect(missing).toEqual([url(9)]);
  });

  it("does not report a descendant that can't be read as missing", async () => {
    // 2 is listed by its parent but answers 404: already gone, or out of the reach of the user
    const { infoById, missing, error } = await loadDeletionInfo([url(1)], apiOf({ 1: { children: [2] } }));

    expect(error).toBe(false);
    expect(missing).toEqual([]);
    expect(infoById["1"].children).toEqual(["2"]);
  });

  it("gives nothing to work with when an event can't be verified", async () => {
    const events = { 1: { children: [2] }, 2: { parent: 1 } };

    const result = await loadDeletionInfo([url(1)], apiOf(events, { failing: [2] }));

    expect(result).toEqual({ infoById: {}, missing: [], error: true });
  });
});

describe("getDeletionScope", () => {
  it("requests every selected event when none is merged", async () => {
    const scope = await scopeOf([url(1), url(2)], { 1: {}, 2: {} });

    expect(scope.toDelete).toEqual([url(1), url(2)]);
    expect(scope.cascaded).toBe(0);
    expect(scope.inCase).toBe(0);
  });

  it("counts the merged events that go with a selected one", async () => {
    const events = { 1: { children: [2, 3] }, 2: { parent: 1 }, 3: { parent: 1 } };

    const scope = await scopeOf([url(1)], events);

    expect(scope.toDelete).toEqual([url(1)]);
    expect(scope.cascaded).toBe(2);
    expect(scope.cascadeByUrl[url(1)]).toEqual({ selected: 0, merged: 2, selectedUrls: [] });
  });

  it("counts the descendants below the direct children too", async () => {
    // 1 <- 2 <- 3: the API lets an event be created under one that is already merged
    const events = { 1: { children: [2] }, 2: { parent: 1, children: [3] }, 3: { parent: 2 } };

    const scope = await scopeOf([url(1)], events);

    expect(scope.cascaded).toBe(2);
  });

  it("does not request a selected event that goes with a selected ancestor", async () => {
    const events = { 1: { children: [2] }, 2: { parent: 1, children: [3] }, 3: { parent: 2 } };

    const scope = await scopeOf([url(3), url(1)], events);

    expect(scope.toDelete).toEqual([url(1)]);
    expect(scope.cascadeByUrl[url(1)]).toEqual({ selected: 1, merged: 1, selectedUrls: [url(3)] });
    expect(scope.cascaded).toBe(1);
  });

  it("matches a parent and its children across the regular and the network admin API", async () => {
    // On the network admin routes `children` come with that API's URLs and `parent` with the regular one
    const events = { 1: { children: [2] }, 2: { parent: 1 } };

    const scope = await scopeOf([adminUrl(1), adminUrl(2)], events, { urlOf: adminUrl });

    expect(scope.toDelete).toEqual([adminUrl(1)]);
    expect(scope.cascadeByUrl[adminUrl(1)]).toEqual({ selected: 1, merged: 0, selectedUrls: [adminUrl(2)] });
  });

  it("still covers a selected child that its parent does not list", () => {
    // The parent was read before the merge, the child after it
    const infoById = { 1: { case: null, parent: null, children: [] }, 2: { case: null, parent: "1", children: [] } };

    const scope = getDeletionScope([url(1), url(2)], infoById);

    expect(scope.toDelete).toEqual([url(1)]);
    expect(scope.cascadeByUrl[url(1)].selected).toBe(1);
  });

  it("counts a descendant that could not be read as one event", async () => {
    const scope = await scopeOf([url(1)], { 1: { children: [2] } });

    expect(scope.cascaded).toBe(1);
  });

  it("counts the selected events that belong to a case", async () => {
    const events = { 1: { case: "http://localhost/api/case/4/" }, 2: {}, 3: { case: "http://localhost/api/case/5/" } };

    const scope = await scopeOf([url(1), url(2), url(3)], events);

    expect(scope.inCase).toBe(2);
  });
});

describe("summarizeDeletion", () => {
  const ok = { status: "fulfilled", value: {} };
  const ko = { status: "rejected", reason: {} };

  it("counts every selected event as deleted when all the requests succeed", () => {
    const cascadeByUrl = {
      [url(1)]: { selected: 1, merged: 2, selectedUrls: [url(3)] },
      [url(5)]: { selected: 0, merged: 0, selectedUrls: [] }
    };

    expect(summarizeDeletion([url(1), url(5)], [ok, ok], cascadeByUrl)).toEqual({ deleted: 3, failed: 0, merged: 2, failedUrls: [] });
  });

  it("keeps apart the events that failed, with the selected ones that went with them", () => {
    const cascadeByUrl = {
      [url(1)]: { selected: 1, merged: 2, selectedUrls: [url(3)] },
      [url(5)]: { selected: 0, merged: 1, selectedUrls: [] }
    };

    const summary = summarizeDeletion([url(1), url(5)], [ko, ok], cascadeByUrl);

    // The merged events under the one that failed were not deleted either
    expect(summary).toEqual({ deleted: 1, failed: 2, merged: 1, failedUrls: [url(1), url(3)] });
  });

  it("works without cascade information", () => {
    expect(summarizeDeletion([url(1), url(2)], [ok, ko])).toEqual({ deleted: 1, failed: 1, merged: 0, failedUrls: [url(2)] });
  });
});
