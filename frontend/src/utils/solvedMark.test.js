import { describe, expect, it } from "vitest";
import { caseSolvedAction, caseSolvedCounters, eventSolvedAction, isNetworkAdminUrl } from "./solvedMark";

/**
 * Who is offered what about the solved mark: a network admin marks and
 * unmarks what is theirs, an analyst only takes a mark away, and a merged
 * event is not marked on its own.
 */

const NETWORK_ADMIN = "http://localhost/api/networkadmin/";
const ANALYST = "http://localhost/api/";

describe("isNetworkAdminUrl", () => {
  it("tells what was read through the network admin API", () => {
    expect(isNetworkAdminUrl(`${NETWORK_ADMIN}event/7/`)).toBe(true);
    expect(isNetworkAdminUrl(`${ANALYST}event/7/`)).toBe(false);
    expect(isNetworkAdminUrl(undefined)).toBe(false);
  });
});

describe("eventSolvedAction", () => {
  it("offers a network admin to mark an event that is not solved", () => {
    expect(eventSolvedAction({ url: `${NETWORK_ADMIN}event/7/`, solved_date: null })).toBe("mark");
  });

  it("does not offer an analyst to mark", () => {
    expect(eventSolvedAction({ url: `${ANALYST}event/7/`, solved_date: null })).toBe(null);
  });

  it("offers both to take the mark away", () => {
    const solved_date = "2026-12-18T12:00:00Z";
    expect(eventSolvedAction({ url: `${NETWORK_ADMIN}event/7/`, solved_date })).toBe("unmark");
    expect(eventSolvedAction({ url: `${ANALYST}event/7/`, solved_date })).toBe("unmark");
  });

  it("does not offer to mark a merged event", () => {
    expect(eventSolvedAction({ url: `${NETWORK_ADMIN}event/7/`, merged: true })).toBe(null);
    expect(eventSolvedAction({ url: `${NETWORK_ADMIN}event/7/`, parent: `${NETWORK_ADMIN}event/1/`, solved_date: null })).toBe(null);
    expect(eventSolvedAction(undefined)).toBe(null);
  });

  it("offers to take away the mark a merged event still holds", () => {
    const solved_date = "2026-12-18T12:00:00Z";
    expect(eventSolvedAction({ url: `${NETWORK_ADMIN}event/7/`, merged: true, solved_date })).toBe("unmark");
    expect(eventSolvedAction({ url: `${ANALYST}event/7/`, parent: `${ANALYST}event/1/`, solved_date })).toBe("unmark");
  });
});

describe("caseSolvedAction", () => {
  const networkAdminCase = (events_solved, events_total) => ({ url: `${NETWORK_ADMIN}case/3/`, events_solved, events_total });
  const analystCase = (events_solved, events_total) => ({ url: `${ANALYST}case/3/`, events_solved, events_total });

  it("offers a network admin to mark while an event of theirs is left", () => {
    expect(caseSolvedAction(networkAdminCase(0, 2))).toBe("mark");
    expect(caseSolvedAction(networkAdminCase(1, 2))).toBe("mark");
  });

  it("offers a network admin to unmark once all of theirs are marked", () => {
    expect(caseSolvedAction(networkAdminCase(2, 2))).toBe("unmark");
  });

  it("offers an analyst only to unmark, as soon as an event is marked", () => {
    expect(caseSolvedAction(analystCase(0, 2))).toBe(null);
    expect(caseSolvedAction(analystCase(1, 2))).toBe("unmark");
  });

  it("offers nothing on a case without events or without the counters", () => {
    expect(caseSolvedAction(networkAdminCase(0, 0))).toBe(null);
    expect(caseSolvedAction({ url: `${ANALYST}case/3/` })).toBe(null);
    expect(caseSolvedAction(undefined)).toBe(null);
  });
});

describe("caseSolvedCounters", () => {
  const networkAdminCase = (events_solved, events_total) => ({ url: `${NETWORK_ADMIN}case/3/`, events_solved, events_total });
  const analystCase = (events_solved, events_total) => ({ url: `${ANALYST}case/3/`, events_solved, events_total });

  it("takes the counters from the answer, not from a row that may be old", () => {
    // The row said 0/2, and another user had marked one meanwhile
    expect(caseSolvedCounters(analystCase(0, 2), { marked: 1, already_solved: 1, skipped: 0 })).toEqual({
      events_solved: 2,
      events_total: 2
    });
    expect(caseSolvedCounters(analystCase(2, 2), { unmarked: 1, not_solved: 1, skipped: 0 })).toEqual({
      events_solved: 0,
      events_total: 2
    });
    // And an event had been added to the case
    expect(caseSolvedCounters(analystCase(1, 2), { marked: 2, already_solved: 1, skipped: 0 })).toEqual({
      events_solved: 3,
      events_total: 3
    });
  });

  it("leaves the row as it was without the answer of the action", () => {
    for (const answer of [undefined, null, "", "<html>", {}, { detail: "ok" }]) {
      expect(caseSolvedCounters(analystCase(1, 2), answer)).toEqual({ events_solved: 1, events_total: 2 });
    }
  });

  it("tells a case that was left without events to mark", () => {
    expect(caseSolvedCounters(networkAdminCase(1, 2), { marked: 0, already_solved: 0, skipped: 2 })).toEqual({
      events_solved: 0,
      events_total: 0
    });
    expect(caseSolvedCounters(analystCase(1, 2), { unmarked: 0, not_solved: 0, skipped: 0 })).toEqual({
      events_solved: 0,
      events_total: 0
    });
  });

  it("does not count to a network admin the events of other networks that were left out", () => {
    expect(caseSolvedCounters(networkAdminCase(0, 2), { marked: 2, already_solved: 0, skipped: 3 })).toEqual({
      events_solved: 2,
      events_total: 2
    });
    expect(caseSolvedCounters(networkAdminCase(2, 2), { unmarked: 2, not_solved: 0, skipped: 3 })).toEqual({
      events_solved: 0,
      events_total: 2
    });
  });

  it("keeps what the row told of the events the API of the analysts left out", () => {
    // Four events, one of them reached: the solved ones among the other three stay
    expect(caseSolvedCounters(analystCase(2, 4), { marked: 1, already_solved: 0, skipped: 3 })).toEqual({
      events_solved: 3,
      events_total: 4
    });
    expect(caseSolvedCounters(analystCase(3, 4), { unmarked: 1, not_solved: 0, skipped: 3 })).toEqual({
      events_solved: 2,
      events_total: 4
    });
    // Never under the ones just marked nor over the events of the case
    expect(caseSolvedCounters(analystCase(0, 4), { marked: 0, already_solved: 1, skipped: 3 })).toEqual({
      events_solved: 1,
      events_total: 4
    });
    expect(caseSolvedCounters(analystCase(9, 4), { marked: 1, already_solved: 0, skipped: 3 })).toEqual({
      events_solved: 4,
      events_total: 4
    });
    expect(caseSolvedCounters(analystCase(0, 4), { unmarked: 1, not_solved: 0, skipped: 3 })).toEqual({
      events_solved: 0,
      events_total: 4
    });
  });
});
