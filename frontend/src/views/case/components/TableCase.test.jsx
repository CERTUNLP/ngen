import React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

/**
 * The solved mark in the table of cases: how many events of the case are
 * solved, who is offered to mark or unmark them, and that nothing is sent
 * before the user confirms.
 */

const markCaseEventsSolved = vi.fn();
const unmarkCaseEventsSolved = vi.fn();
let permissions;

vi.mock("api/services/cases", () => ({
  deleteCase: vi.fn(),
  patchCaseState: vi.fn(),
  markCaseEventsSolved: (...args) => markCaseEventsSolved(...args),
  unmarkCaseEventsSolved: (...args) => unmarkCaseEventsSolved(...args)
}));
vi.mock("api/services/states", () => ({ getState: vi.fn(() => Promise.resolve({ data: {} })) }));
vi.mock("api/api", () => ({ default: { get: vi.fn(() => Promise.resolve({ data: {} })) } }));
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
vi.mock("views/tanstackquery/PriorityComponent", () => ({ default: () => null }));
vi.mock("views/tanstackquery/StateComponent", () => ({ default: () => null }));
vi.mock("views/tanstackquery/UserComponent", () => ({ default: () => null }));

const { default: TableCase } = await import("./TableCase");

const NETWORK_ADMIN = "http://localhost/api/networkadmin/case/";
const ANALYST = "http://localhost/api/case/";

const caseItem = (fields = {}) => ({
  url: `${NETWORK_ADMIN}3/`,
  uuid: "0f0e0d0c-0b0a-4a09-8807-060504030201",
  name: "A case",
  events: [],
  tags: [],
  events_solved: 0,
  events_total: 2,
  ...fields
});

const renderTable = (cases, props = {}) =>
  render(
    <MemoryRouter>
      <TableCase
        cases={cases}
        loading={false}
        selectedCases={[]}
        disableCheckbox={true}
        disableEvents={true}
        priorityNames={{}}
        stateNames={{}}
        tlpNames={{}}
        userNames={{}}
        {...props}
      />
    </MemoryRouter>
  );

const counter = (solved, total) => `ngen.case.events_solved ${JSON.stringify({ solved, total })}`;
const markButton = () => screen.queryByTitle("ngen.case.events_solved.mark");
const unmarkButton = () => screen.queryByTitle("ngen.case.events_solved.unmark");
// The button of the question, not the one of the row that opened it
const confirmButton = (action) => within(screen.getByRole("dialog")).getByRole("button", { name: `ngen.case.events_solved.${action}` });

describe("solved mark in the table of cases", () => {
  beforeEach(() => {
    cleanup();
    markCaseEventsSolved.mockReset();
    unmarkCaseEventsSolved.mockReset();
    permissions = ["can_mark_event_as_solved"];
  });

  it("tells how many events of the case are solved", () => {
    renderTable([caseItem({ events_solved: 1, events_total: 2 })]);

    expect(screen.getByText(counter(1, 2))).not.toBeNull();
  });

  it("marks the events of a network admin only after they confirm, and reads the list again", async () => {
    const response = { data: { marked: 1, already_solved: 1, skipped: 0 } };
    markCaseEventsSolved.mockResolvedValue(response);
    const setIfModify = vi.fn();
    renderTable([caseItem({ events_solved: 1 })], { setIfModify });

    expect(unmarkButton()).toBeNull();
    fireEvent.click(markButton());

    expect(screen.getByText("ngen.case.events_solved.mark.confirm")).not.toBeNull();
    expect(markCaseEventsSolved).not.toHaveBeenCalled();

    fireEvent.click(confirmButton("mark"));

    expect(markCaseEventsSolved).toHaveBeenCalledWith(`${NETWORK_ADMIN}3/`);
    await waitFor(() => expect(setIfModify).toHaveBeenCalledWith(response));
    await waitFor(() => expect(screen.queryByText("ngen.case.events_solved.mark.confirm")).toBeNull());
    expect(unmarkCaseEventsSolved).not.toHaveBeenCalled();
  });

  it("sends nothing when the user cancels", async () => {
    renderTable([caseItem()]);

    fireEvent.click(markButton());
    fireEvent.click(screen.getByRole("button", { name: "ngen.cancel" }));

    await waitFor(() => expect(screen.queryByText("ngen.case.events_solved.mark.confirm")).toBeNull());
    expect(markCaseEventsSolved).not.toHaveBeenCalled();
  });

  it("offers a network admin the way back once all of their events are marked", async () => {
    unmarkCaseEventsSolved.mockResolvedValue({ data: { unmarked: 2, not_solved: 0, skipped: 0 } });
    renderTable([caseItem({ events_solved: 2 })]);

    expect(markButton()).toBeNull();
    fireEvent.click(unmarkButton());
    expect(screen.getByText("ngen.case.events_solved.unmark.confirm")).not.toBeNull();
    fireEvent.click(confirmButton("unmark"));

    expect(unmarkCaseEventsSolved).toHaveBeenCalledWith(`${NETWORK_ADMIN}3/`);
    // A table that reloads nothing closes the question all the same
    await waitFor(() => expect(screen.queryByText("ngen.case.events_solved.unmark.confirm")).toBeNull());
  });

  it("offers an analyst only to take the marks away, as soon as there is one", () => {
    renderTable([caseItem({ url: `${ANALYST}3/` })]);
    expect(markButton()).toBeNull();
    expect(unmarkButton()).toBeNull();

    cleanup();
    renderTable([caseItem({ url: `${ANALYST}3/`, events_solved: 1 })]);
    expect(markButton()).toBeNull();
    expect(unmarkButton()).not.toBeNull();
  });

  it("offers nothing on a case without events, nor without the permission", () => {
    renderTable([caseItem({ events_total: 0 })]);
    expect(markButton()).toBeNull();
    expect(unmarkButton()).toBeNull();
    expect(screen.queryByText("ngen.case.events_solved", { exact: false })).toBeNull();

    cleanup();
    permissions = [];
    renderTable([caseItem({ events_solved: 1 })]);
    expect(markButton()).toBeNull();
    expect(unmarkButton()).toBeNull();
    expect(screen.getByText(counter(1, 2))).not.toBeNull();
  });

  it("keeps the question open when the API refuses", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    markCaseEventsSolved.mockRejectedValue(new Error("refused"));
    const setIfModify = vi.fn();
    renderTable([caseItem()], { setIfModify });

    fireEvent.click(markButton());
    fireEvent.click(confirmButton("mark"));

    await waitFor(() => expect(confirmButton("mark").disabled).toBe(false));
    expect(screen.getByText("ngen.case.events_solved.mark.confirm")).not.toBeNull();
    expect(setIfModify).not.toHaveBeenCalled();
  });
});
