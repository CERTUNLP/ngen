// What a bulk delete of events affects, worked out apart from the view so it can be tested.
//
// Deleting an event also deletes every event merged into it, at any depth: the backend removes
// all its descendants. An event only lists its direct children, so the whole tree has to be read
// before telling the user how many events will go.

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

// Reads the selected events and all their descendants again, so the scope is not computed from
// relations that changed after their page was loaded (e.g. new events merged automatically).
//   fetchEvent: url -> promise of the axios response of that event
// Returns { infoById, missing, error }:
//   missing: selected URLs that no longer exist (404)
//   error: true when some event could not be verified for any other reason; nothing else is valid then
// A descendant that answers 404 is kept as a leaf: it was listed by its parent, but it is either
// already gone or out of the reach of this user, and in both cases its own children can't be read.
const loadDeletionInfo = async (selectedUrls, fetchEvent) => {
  const infoById = {};
  const missing = [];
  const selectedIds = new Set(selectedUrls.map(eventId));
  const requested = new Set(selectedIds);
  let pending = [...selectedUrls];

  while (pending.length > 0) {
    const results = await Promise.allSettled(pending.map((url) => fetchEvent(url)));
    const next = [];
    for (let i = 0; i < results.length; i++) {
      const url = pending[i];
      const result = results[i];
      if (result.status === "fulfilled") {
        const event = result.value.data;
        infoById[eventId(url)] = eventInfo(event);
        (event.children || []).forEach((childUrl) => {
          const childId = eventId(childUrl);
          if (!requested.has(childId)) {
            requested.add(childId);
            next.push(childUrl);
          }
        });
      } else if (result.reason?.response?.status === 404) {
        if (selectedIds.has(eventId(url))) missing.push(url);
      } else {
        return { infoById: {}, missing: [], error: true };
      }
    }
    pending = next;
  }

  return { infoById, missing, error: false };
};

// Which requests a bulk delete needs and what each one takes with it.
//   selectedUrls: URLs chosen by the user
//   infoById: id -> eventInfo of the selected events and their descendants (see loadDeletionInfo)
// Returns:
//   toDelete: selected URLs to request; the ones under another selected event are left out,
//     because deleting that ancestor already deletes them
//   cascadeByUrl: url of toDelete -> { selected, merged, selectedUrls }: its descendants, split into
//     the ones the user also selected (they share its outcome) and the ones not selected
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
      return [url, { selected: selectedBelow.length, merged: below.size - selectedBelow.length, selectedUrls: selectedBelow }];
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
const summarizeDeletion = (urls, results, cascadeByUrl = {}) => {
  const summary = { deleted: 0, failed: 0, merged: 0, failedUrls: [] };
  results.forEach((result, i) => {
    const { selected = 0, merged = 0, selectedUrls = [] } = cascadeByUrl[urls[i]] || {};
    if (result.status === "fulfilled") {
      summary.deleted += 1 + selected;
      summary.merged += merged;
    } else {
      summary.failed += 1 + selected;
      summary.failedUrls.push(urls[i], ...selectedUrls);
    }
  });
  return summary;
};

export { eventId, eventInfo, loadDeletionInfo, getDeletionScope, summarizeDeletion };
