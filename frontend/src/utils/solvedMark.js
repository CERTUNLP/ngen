/**
 * The solved mark of an event is a date on the event that stands for its
 * merged ones. Whoever may interact with the event may set it or take it
 * away, but each role is only offered what is theirs to do:
 * - a network admin (their events and cases come from the network admin API)
 *   marks and unmarks;
 * - an analyst only takes the mark away: marking is the answer of the network.
 */
const isNetworkAdminUrl = (url) => Boolean(url?.includes("/networkadmin/"));

/**
 * What to offer on an event: "mark", "unmark" or nothing. A merged event is
 * not marked on its own, the event it was merged into stands for it, but the
 * mark it still holds from before the merge may be taken away.
 */
const eventSolvedAction = (event) => {
  if (!event) {
    return null;
  }
  if (event.solved_date) {
    return "unmark";
  }
  if (event.merged || event.parent) {
    return null;
  }
  return isNetworkAdminUrl(event.url) ? "mark" : null;
};

/**
 * What to offer on a case, from how many of its events are marked. A network
 * admin marks while one of theirs is left, and unmarks once all are; an
 * analyst unmarks as soon as one is.
 */
const caseSolvedAction = (caseItem) => {
  const total = caseItem?.events_total || 0;
  const solved = caseItem?.events_solved || 0;
  if (!total) {
    return null;
  }
  if (isNetworkAdminUrl(caseItem.url)) {
    return solved < total ? "mark" : "unmark";
  }
  return solved > 0 ? "unmark" : null;
};

/**
 * The counters of a case after its events were marked or unmarked, from what
 * the API answered and not from what the row showed, which may be old: the
 * events the action reached are now all solved, or none of them is.
 *
 * The events it left out (`skipped`) are of other networks. The network admin
 * API does not count them. The API of the analysts does, and only leaves
 * events out for a user who may not edit events: how many of those are solved
 * is not in the answer, so what the row showed of them is kept.
 */
const caseSolvedCounters = (caseItem, answer) => {
  const { marked, already_solved = 0, unmarked, not_solved = 0, skipped = 0 } = answer || {};
  const marking = Number.isInteger(marked);
  if (!marking && !Number.isInteger(unmarked)) {
    // Not the answer of the action: the row stays as it was
    return { events_solved: caseItem?.events_solved, events_total: caseItem?.events_total };
  }
  const reached = marking ? marked + already_solved : unmarked + not_solved;
  const solved = marking ? reached : 0;
  if (isNetworkAdminUrl(caseItem?.url) || !skipped) {
    return { events_solved: solved, events_total: reached };
  }
  const total = reached + skipped;
  const before = (caseItem?.events_solved || 0) + (marking ? marked : -unmarked);
  return { events_solved: Math.min(Math.max(before, solved), total), events_total: total };
};

export { isNetworkAdminUrl, eventSolvedAction, caseSolvedAction, caseSolvedCounters };
