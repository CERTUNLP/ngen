import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

/**
 * The solved mark in the table of events: who is offered to mark and to
 * unmark, what the button asks the API for, and that the list is read again
 * afterwards.
 */

const markSolved = vi.fn();
const unmarkSolved = vi.fn();
let permissions;

vi.mock("api/services/events", () => ({
  deleteEvent: vi.fn(),
  markSolved: (...args) => markSolved(...args),
  unmarkSolved: (...args) => unmarkSolved(...args)
}));
vi.mock("utils/permissions", () => ({
  currentUserHasPermissions: (required) => [].concat(required || []).every((permission) => permissions.includes(permission)),
  routePermissions: () => []
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key, values) => (values ? `${key} ${JSON.stringify(values)}` : key) })
}));
// What the rows read from the API on their own is not what is under test
vi.mock("components/Badges/TagContainer", () => ({ default: () => null }));
vi.mock("views/tanstackquery/TlpComponent", () => ({ default: () => null }));
vi.mock("views/tanstackquery/TaxonomyComponent", () => ({ default: () => null }));
vi.mock("views/tanstackquery/FeedComponent", () => ({ default: () => null }));
vi.mock("components/Tooltip/CidrContactTooltip", () => ({ default: ({ address_value }) => <span>{address_value}</span> }));

const { default: TableEvents } = await import("./TableEvents");

const NETWORK_ADMIN = "http://localhost/api/networkadmin/event/";
const ANALYST = "http://localhost/api/event/";
const solved_date = "2026-12-18T12:00:00Z";

const event = (fields = {}) => ({
  url: `${NETWORK_ADMIN}7/`,
  uuid: "0f0e0d0c-0b0a-4a09-8807-060504030201",
  address_value: "10.10.1.1",
  solved_date: null,
  solved_recurrences: 0,
  merged: false,
  parent: null,
  children: [],
  tags: [],
  ...fields
});

const renderTable = (events, props = {}) =>
  render(
    <MemoryRouter>
      <TableEvents events={events} loading={false} disableMarkSolved={false} disableCheckbox={true} disableOrdering={true} {...props} />
    </MemoryRouter>
  );

// The badge of the mark, told from the one of the recurrences by its title
const solvedBadge = () => screen.queryByTitle(/^ngen\.event\.solved\.(since|by) /);
const markButton = () => screen.queryByTitle("ngen.event.solved.mark");
const unmarkButton = () => screen.queryByTitle("ngen.event.solved.unmark");

describe("solved mark in the table of events", () => {
  beforeEach(() => {
    cleanup();
    markSolved.mockReset();
    unmarkSolved.mockReset();
    permissions = ["can_mark_event_as_solved"];
  });

  it("offers a network admin to mark their event, and reads the list again", async () => {
    const response = { data: { solved_date } };
    markSolved.mockResolvedValue(response);
    const setRefresh = vi.fn();
    const item = event();
    renderTable([item], { setRefresh });

    expect(unmarkButton()).toBeNull();
    fireEvent.click(markButton());

    expect(markSolved).toHaveBeenCalledWith(item);
    await waitFor(() => expect(setRefresh).toHaveBeenCalledWith(response));
    expect(unmarkSolved).not.toHaveBeenCalled();
  });

  it("shows the mark and offers to take it away", async () => {
    unmarkSolved.mockResolvedValue({ data: { solved_date: null } });
    const setRefresh = vi.fn();
    const item = event({ solved_date, solved_recurrences: 2 });
    renderTable([item], { setRefresh });

    expect(solvedBadge()).not.toBeNull();
    expect(screen.getByText(`ngen.event.solved.recurrences ${JSON.stringify({ count: 2 })}`, { exact: false })).not.toBeNull();
    expect(markButton()).toBeNull();
    fireEvent.click(unmarkButton());

    expect(unmarkSolved).toHaveBeenCalledWith(item);
    await waitFor(() => expect(setRefresh).toHaveBeenCalled());
  });

  it("offers an analyst only to take a mark away", () => {
    renderTable([event({ url: `${ANALYST}7/` })]);
    expect(markButton()).toBeNull();
    expect(unmarkButton()).toBeNull();

    cleanup();
    renderTable([event({ url: `${ANALYST}7/`, solved_date, solved_by: "netadmin" })]);
    expect(markButton()).toBeNull();
    expect(unmarkButton()).not.toBeNull();
  });

  it("does not offer to mark a merged event, only to take away the mark it holds", () => {
    renderTable([event({ merged: true, parent: `${NETWORK_ADMIN}1/` })]);
    expect(markButton()).toBeNull();
    expect(unmarkButton()).toBeNull();

    cleanup();
    renderTable([event({ merged: true, parent: `${NETWORK_ADMIN}1/`, solved_date })]);
    expect(markButton()).toBeNull();
    expect(unmarkButton()).not.toBeNull();
  });

  it("offers nothing without the permission, but still shows the mark", () => {
    permissions = [];
    renderTable([event(), event({ url: `${NETWORK_ADMIN}8/`, solved_date })]);

    expect(markButton()).toBeNull();
    expect(unmarkButton()).toBeNull();
    expect(solvedBadge()).not.toBeNull();
  });

  it("offers nothing in a table that does not handle the mark, but still shows it", () => {
    renderTable([event(), event({ url: `${NETWORK_ADMIN}8/`, solved_date })], { disableMarkSolved: true });

    expect(markButton()).toBeNull();
    expect(unmarkButton()).toBeNull();
    expect(solvedBadge()).not.toBeNull();
  });

  it("sends one request at a time", async () => {
    let answer;
    markSolved.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      })
    );
    renderTable([event()]);

    fireEvent.click(markButton());
    await waitFor(() => expect(markButton().disabled).toBe(true));
    fireEvent.click(markButton());
    expect(markSolved).toHaveBeenCalledTimes(1);

    answer({ data: {} });
    await waitFor(() => expect(markButton().disabled).toBe(false));
  });

  it("stays usable when the API refuses, and in a table that reloads nothing", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    markSolved.mockRejectedValueOnce(new Error("refused")).mockResolvedValueOnce({ data: {} });
    renderTable([event()]);

    fireEvent.click(markButton());
    await waitFor(() => expect(markButton().disabled).toBe(false));
    fireEvent.click(markButton());

    await waitFor(() => expect(markSolved).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(markButton().disabled).toBe(false));
  });
});
