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

export { isNetworkAdminUrl, eventSolvedAction, caseSolvedAction };
