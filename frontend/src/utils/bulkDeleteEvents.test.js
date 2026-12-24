import { describe, expect, it, vi } from "vitest";
import { countMergedEvents, eventId, eventInfo, getDeletionScope, loadDeletionInfo, summarizeDeletion } from "./bulkDeleteEvents";

/**
 * Deleting an event takes the events merged into it along. The user is told
 * how many before confirming, and how many went afterwards. Merging makes a
 * tree of a single level: a parent and the events merged into it.
 */

const url = (id) => `http://localhost/api/event/${id}/`;
const adminUrl = (id) => `http://localhost/api/networkadmin/event/${id}/`;

// Fake API over a set of events: { id: { parent, children, case } }, ids as numbers.
//   failing: ids whose detail answers 500
//   urlOf: how this API writes the URL of an event
const apiOf = (events, { failing = [], urlOf = url } = {}) =>
  vi.fn((requested) => {
    const id = Number(eventId(requested));
    if (failing.includes(id)) return Promise.reject({ response: { status: 500 } });
    if (!events[id]) return Promise.reject({ response: { status: 404 } });
    return Promise.resolve({
      data: {
        url: urlOf(id),
        case: events[id].case || null,
        parent: events[id].parent ? url(events[id].parent) : null,
        children: (events[id].children || []).map(urlOf)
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
  it("reads each selected event once, with the events merged into it", async () => {
    const events = { 1: { children: [2, 3] }, 2: { parent: 1 }, 3: { parent: 1 }, 5: {} };
    const fetchEvent = apiOf(events);

    const { infoById, missing, error } = await loadDeletionInfo([url(1), url(5)], fetchEvent);

    expect(error).toBe(false);
    expect(missing).toEqual([]);
    expect(infoById).toEqual({
      1: { case: null, parent: null, children: ["2", "3"] },
      5: { case: null, parent: null, children: [] }
    });
    // The merged events are not read: their parent already names them
    expect(fetchEvent.mock.calls).toEqual([[url(1)], [url(5)]]);
  });

  it("reports the selected events that no longer exist", async () => {
    const { missing, error } = await loadDeletionInfo([url(1), url(9)], apiOf({ 1: {} }));

    expect(error).toBe(false);
    expect(missing).toEqual([url(9)]);
  });

  it("gives nothing to work with when a selected event can't be verified", async () => {
    const result = await loadDeletionInfo([url(1), url(2)], apiOf({ 1: {}, 2: {} }, { failing: [2] }));

    expect(result).toEqual({ infoById: {}, missing: [], error: true });
  });
});

describe("countMergedEvents", () => {
  it("counts the events merged into an event as the server has them now", async () => {
    // The list had one merged event; another one was merged since
    const listed = { url: url(1), children: [url(2)] };

    expect(await countMergedEvents(listed, apiOf({ 1: { children: [2, 3] } }))).toBe(2);
  });

  it("is zero for an event with nothing merged into it", async () => {
    expect(await countMergedEvents({ url: url(1), children: [] }, apiOf({ 1: {} }))).toBe(0);
  });

  it("falls back to what the list had when the event can't be read", async () => {
    const listed = { url: url(1), children: [url(2), url(3)] };

    expect(await countMergedEvents(listed, apiOf({ 1: {} }, { failing: [1] }))).toBe(2);
    expect(await countMergedEvents({ url: url(1) }, apiOf({ 1: {} }, { failing: [1] }))).toBe(0);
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

  it("does not request a selected event that goes with its selected parent", async () => {
    const events = { 1: { children: [2, 3] }, 2: { parent: 1 }, 3: { parent: 1 } };

    const scope = await scopeOf([url(3), url(1)], events);

    expect(scope.toDelete).toEqual([url(1)]);
    expect(scope.cascadeByUrl[url(1)]).toEqual({ selectedUrls: [url(3)], merged: 1 });
    expect(scope.cascaded).toBe(1);
  });

  it("requests a merged event selected without its parent on its own", async () => {
    const scope = await scopeOf([url(2)], { 1: { children: [2] }, 2: { parent: 1 } });

    expect(scope.toDelete).toEqual([url(2)]);
    expect(scope.cascaded).toBe(0);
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
