import { describe, expect, it, vi } from "vitest";
import { eventId, eventInfo, getDeletionScope, loadDeletionInfo, summarizeDeletion } from "./bulkDeleteEvents";

/**
 * A bulk delete tells the user how many events will go before asking for
 * confirmation, and how many went afterwards. Both numbers depend on the merge
 * tree of the selected events, which the backend deletes whole.
 */

const url = (id) => `http://localhost/api/event/${id}/`;
const adminUrl = (id) => `http://localhost/api/networkadmin/event/${id}/`;

// Fake API over a set of events: { id: { parent, children, case } }, ids as numbers.
//   failing: ids whose detail answers 500; failingLists: ids whose listing of children answers 500
//   hidden: ids that the listing of children leaves out (out of the reach of the user)
//   urlOf: how this API writes the URL of an event
const apiOf = (events, { failing = [], failingLists = [], hidden = [], urlOf = url } = {}) => {
  const serialize = (id) => ({
    url: urlOf(id),
    case: events[id].case || null,
    parent: events[id].parent ? url(events[id].parent) : null,
    children: (events[id].children || []).map(urlOf)
  });
  const fetchEvent = vi.fn((requested) => {
    const id = Number(eventId(requested));
    if (failing.includes(id)) return Promise.reject({ response: { status: 500 } });
    if (!events[id]) return Promise.reject({ response: { status: 404 } });
    return Promise.resolve({ data: serialize(id) });
  });
  const fetchChildren = vi.fn((requested) => {
    const id = Number(eventId(requested));
    if (failingLists.includes(id)) return Promise.reject({ response: { status: 500 } });
    return Promise.resolve((events[id]?.children || []).filter((child) => events[child] && !hidden.includes(child)).map(serialize));
  });
  return { fetchEvent, fetchChildren };
};

const load = (selected, events, options) => {
  const api = apiOf(events, options);
  return loadDeletionInfo(selected, api.fetchEvent, api.fetchChildren).then((result) => ({ ...result, ...api }));
};

const scopeOf = async (selected, events, options) => {
  const { infoById } = await load(selected, events, options);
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

    const { infoById, missing, error } = await load([url(1)], events);

    expect(error).toBe(false);
    expect(missing).toEqual([]);
    expect(Object.keys(infoById).sort()).toEqual(["1", "2", "3"]);
  });

  it("lists the children of a parent instead of reading them one by one", async () => {
    const events = { 1: { children: [2, 3, 4] }, 2: { parent: 1 }, 3: { parent: 1 }, 4: { parent: 1 }, 5: {} };

    const { fetchEvent, fetchChildren } = await load([url(1), url(5)], events);

    // One request per selected event, and one listing for the only event that has children
    expect(fetchEvent.mock.calls).toEqual([[url(1)], [url(5)]]);
    expect(fetchChildren.mock.calls).toEqual([[url(1)]]);
  });

  it("lists the children of an event once, even if it is selected and also a descendant", async () => {
    const events = { 1: { children: [2] }, 2: { parent: 1, children: [3] }, 3: { parent: 2 } };

    const { fetchChildren } = await load([url(2), url(1)], events);

    expect(fetchChildren.mock.calls.map(([requested]) => requested).sort()).toEqual([url(1), url(2)]);
  });

  it("reports the selected events that no longer exist", async () => {
    const { missing, error } = await load([url(1), url(9)], { 1: {} });

    expect(error).toBe(false);
    expect(missing).toEqual([url(9)]);
  });

  it("keeps a child that the listing leaves out as named by its parent", async () => {
    const events = { 1: { children: [2, 3] }, 2: { parent: 1 }, 3: { parent: 1, children: [4] }, 4: { parent: 3 } };

    const { infoById, missing, error } = await load([url(1)], events, { hidden: [3] });

    expect(error).toBe(false);
    expect(missing).toEqual([]);
    expect(infoById["1"].children).toEqual(["2", "3"]);
    expect(Object.keys(infoById).sort()).toEqual(["1", "2"]);
  });

  it("gives nothing to work with when a selected event can't be verified", async () => {
    const result = await load([url(1), url(2)], { 1: {}, 2: {} }, { failing: [2] });

    expect(result).toMatchObject({ infoById: {}, missing: [], error: true });
  });

  it("gives nothing to work with when the children of an event can't be listed", async () => {
    const events = { 1: { children: [2] }, 2: { parent: 1 } };

    const result = await load([url(1)], events, { failingLists: [1] });

    expect(result).toMatchObject({ infoById: {}, missing: [], error: true });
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
    expect(scope.cascadeByUrl[url(1)]).toEqual({ selectedUrls: [], merged: 2 });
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
    expect(scope.cascadeByUrl[url(1)]).toEqual({ selectedUrls: [url(3)], merged: 1 });
    expect(scope.cascaded).toBe(1);
  });

  it("matches a parent and its children across the regular and the network admin API", async () => {
    // On the network admin routes `children` come with that API's URLs and `parent` with the regular one
    const events = { 1: { children: [2] }, 2: { parent: 1 } };

    const scope = await scopeOf([adminUrl(1), adminUrl(2)], events, { urlOf: adminUrl });

    expect(scope.toDelete).toEqual([adminUrl(1)]);
    expect(scope.cascadeByUrl[adminUrl(1)]).toEqual({ selectedUrls: [adminUrl(2)], merged: 0 });
  });

  it("still covers a selected child that its parent does not list", () => {
    // The parent was read before the merge, the child after it
    const infoById = { 1: { case: null, parent: null, children: [] }, 2: { case: null, parent: "1", children: [] } };

    const scope = getDeletionScope([url(1), url(2)], infoById);

    expect(scope.toDelete).toEqual([url(1)]);
    expect(scope.cascadeByUrl[url(1)].selectedUrls).toEqual([url(2)]);
  });

  it("counts a descendant that could not be read as one event", async () => {
    const scope = await scopeOf([url(1)], { 1: { children: [2] }, 2: { parent: 1 } }, { hidden: [2] });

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
      [url(1)]: { selectedUrls: [url(3)], merged: 2 },
      [url(5)]: { selectedUrls: [], merged: 0 }
    };

    expect(summarizeDeletion([url(1), url(5)], [ok, ok], cascadeByUrl)).toEqual({ deleted: 3, failed: 0, merged: 2, failedUrls: [] });
  });

  it("keeps apart the events that failed, with the selected ones that went with them", () => {
    const cascadeByUrl = {
      [url(1)]: { selectedUrls: [url(3)], merged: 2 },
      [url(5)]: { selectedUrls: [], merged: 1 }
    };

    const summary = summarizeDeletion([url(1), url(5)], [ko, ok], cascadeByUrl);

    // The merged events under the one that failed were not deleted either
    expect(summary).toEqual({ deleted: 1, failed: 2, merged: 1, failedUrls: [url(1), url(3)] });
  });

  it("takes an event that was already gone as deleted", () => {
    const gone = { status: "rejected", reason: { response: { status: 404 } } };
    const cascadeByUrl = { [url(1)]: { selectedUrls: [url(3)], merged: 2 } };

    // What was merged into it is not reported: it is not known to have been deleted by this request
    expect(summarizeDeletion([url(1)], [gone], cascadeByUrl)).toEqual({ deleted: 2, failed: 0, merged: 0, failedUrls: [] });
  });

  it("works without cascade information", () => {
    expect(summarizeDeletion([url(1), url(2)], [ok, ko])).toEqual({ deleted: 1, failed: 1, merged: 0, failedUrls: [url(2)] });
  });
});
