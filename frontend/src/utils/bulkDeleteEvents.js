// What deleting events affects, worked out apart from the views so it can be tested.
//
// Merging groups the occurrences of the same event: the oldest one is the parent of the similar
// events that follow, in a tree of a single level. Deleting a parent deletes the events merged
// into it, so the user is told how many go with it before confirming.

// Events are compared by id: the same event has one URL in the regular API and another one in the
// network admin API, and `parent` is always serialized with the regular one.
const eventId = (url) =>
  String(url ?? "")
    .split("/")
    .filter(Boolean)
    .pop();

// The relations of an event that matter for a deletion, as ids
const eventInfo = (event) => ({
  case: event.case || null,
  parent: event.parent ? eventId(event.parent) : null,
  children: (event.children || []).map(eventId)
});

// Reads the selected events again, so the scope is not computed from relations that changed after
// their page was loaded (e.g. new events merged automatically). Each event names the events merged
// into it, which is all there is below it.
//   fetchEvent: url -> promise of the axios response of that event
// Returns { infoById, missing, error }:
//   missing: selected URLs that no longer exist (404)
//   error: true when some event could not be verified for any other reason; nothing else is valid then
const loadDeletionInfo = async (selectedUrls, fetchEvent) => {
  const infoById = {};
  const missing = [];

  const results = await Promise.allSettled(selectedUrls.map((url) => fetchEvent(url)));
  for (let i = 0; i < results.length; i++) {
    const result = results[i];
    if (result.status === "fulfilled") {
      infoById[eventId(selectedUrls[i])] = eventInfo(result.value.data);
    } else if (result.reason?.response?.status === 404) {
      missing.push(selectedUrls[i]);
    } else {
      return { infoById: {}, missing: [], error: true };
    }
  }

  return { infoById, missing, error: false };
};

// How many events are merged into the given one, to warn about them before deleting it alone.
// It is read again for the same reason as above; if that fails, what the list had is used.
//   event: the event as the list gave it; fetchEvent: as in loadDeletionInfo
const countMergedEvents = async (event, fetchEvent) => {
  try {
    const response = await fetchEvent(event.url);
    return (response.data.children || []).length;
  } catch (error) {
    return (event.children || []).length;
  }
};

// Which requests a bulk delete needs and what each one takes with it.
//   selectedUrls: URLs chosen by the user
//   infoById: id -> eventInfo of the selected events (see loadDeletionInfo)
// Returns:
//   toDelete: selected URLs to request; the ones under another selected event are left out,
//     because deleting that ancestor already deletes them
//   cascadeByUrl: url of toDelete -> { selectedUrls, merged }: its descendants, split into the ones
//     the user also selected (they share its outcome) and how many were not selected
//   cascaded: events that are deleted without having been selected
//   inCase: selected events that belong to a case
const getDeletionScope = (selectedUrls, infoById) => {
  const selectedIds = new Set(selectedUrls.map(eventId));

  // Both sides of the relation are used (the parent's `children` and the child's `parent`), so a
  // side that was read before a merge can't drop an event from the count
  const childrenOf = {};
  const link = (parent, child) => {
    if (!childrenOf[parent]) childrenOf[parent] = new Set();
    childrenOf[parent].add(child);
  };
  Object.entries(infoById).forEach(([id, info]) => {
    (info.children || []).forEach((child) => link(id, child));
    if (info.parent) link(info.parent, id);
  });

  const descendantsOf = (id) => {
    const found = new Set();
    const stack = [id];
    while (stack.length > 0) {
      (childrenOf[stack.pop()] || []).forEach((child) => {
        if (child !== id && !found.has(child)) {
          found.add(child);
          stack.push(child);
        }
      });
    }
    return found;
  };

  const descendants = {};
  const covered = new Set();
  selectedIds.forEach((id) => {
    descendants[id] = descendantsOf(id);
    descendants[id].forEach((descendant) => covered.add(descendant));
  });

  const toDelete = selectedUrls.filter((url) => !covered.has(eventId(url)));
  const cascadeByUrl = Object.fromEntries(
    toDelete.map((url) => {
      const below = descendants[eventId(url)];
      const selectedBelow = selectedUrls.filter((selected) => below.has(eventId(selected)));
      return [url, { selectedUrls: selectedBelow, merged: below.size - selectedBelow.length }];
    })
  );
  const cascaded = Object.values(cascadeByUrl).reduce((total, cascade) => total + cascade.merged, 0);
  const inCase = selectedUrls.filter((url) => infoById[eventId(url)]?.case).length;

  return { toDelete, cascadeByUrl, cascaded, inCase };
};

// Outcome of the requests of a bulk delete.
//   urls: requested URLs (toDelete); results: what Promise.allSettled gave for them, in the same order
// Returns:
//   deleted / failed: selected events deleted or not, counting the selected ones under each request
//   merged: events not selected that were deleted along
//   failedUrls: selected URLs that are still there, to keep them selected and be able to retry
// A request answered with 404 counts as deleted: the event is gone, which is what was asked for
// (someone else deleted it, or it went with another event of the same batch).
const summarizeDeletion = (urls, results, cascadeByUrl = {}) => {
  const summary = { deleted: 0, failed: 0, merged: 0, failedUrls: [] };
  results.forEach((result, i) => {
    const { selectedUrls = [], merged = 0 } = cascadeByUrl[urls[i]] || {};
    if (result.status === "fulfilled") {
      summary.deleted += 1 + selectedUrls.length;
      summary.merged += merged;
    } else if (result.reason?.response?.status === 404) {
      summary.deleted += 1 + selectedUrls.length;
    } else {
      summary.failed += 1 + selectedUrls.length;
      summary.failedUrls.push(urls[i], ...selectedUrls);
    }
  });
  return summary;
};

export { eventId, eventInfo, loadDeletionInfo, countMergedEvents, getDeletionScope, summarizeDeletion };
