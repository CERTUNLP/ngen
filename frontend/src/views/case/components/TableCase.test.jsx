import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TableCase from "./TableCase";

/**
 * "Close case" is a PATCH to the url of the case: the button is there for
 * whoever holds the permission of that endpoint, and for nobody else.
 */

let permissions;

vi.mock("../../../store", () => ({
  default: {
    getState: () => ({ account: { user: { permissions } } })
  }
}));
vi.mock("api/api", () => ({
  default: { get: () => Promise.resolve({ data: { solved: false } }) }
}));
vi.mock("api/services/cases", () => ({ deleteCase: vi.fn(), patchCaseState: vi.fn() }));
vi.mock("api/services/states", () => ({ getState: vi.fn() }));
vi.mock("utils/setAlert", () => ({ default: vi.fn() }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key) => key })
}));
// The cells that ask the api for their own data are not what is tested
vi.mock("../../tanstackquery/TlpComponent", () => ({ default: () => null }));
vi.mock("../../tanstackquery/PriorityComponent", () => ({ default: () => null }));
vi.mock("../../tanstackquery/StateComponent", () => ({ default: () => null }));
vi.mock("views/tanstackquery/EventComponent", () => ({ default: () => null }));
vi.mock("views/tanstackquery/TaxonomyComponent", () => ({ default: () => null }));
vi.mock("components/Badges/TagContainer", () => ({ default: () => null }));

const CLOSE = "ngen.case.close";
const analystCase = { url: "http://ngen.test/api/case/3/", state: "http://ngen.test/api/state/1/", events_count: 1 };
const networkAdminCase = { url: "http://ngen.test/api/networkadmin/case/7/", state: "http://ngen.test/api/state/1/", events_count: 1 };

const table = async (cases, props = {}) => {
  render(
    <MemoryRouter>
      <TableCase
        cases={cases}
        loading={false}
        selectedCases={[]}
        stateNames={{}}
        userNames={{}}
        selectCase={true}
        disableCheckbox={true}
        disableEvents={true}
        {...props}
      />
    </MemoryRouter>
  );
  // one row for the header and one for each case, once the list is taken
  await waitFor(() => expect(screen.getAllByRole("row")).toHaveLength(cases.length + 1));
};

// The cases, by the number in their url, whose row has the button
const closable = () =>
  screen
    .queryAllByTitle(CLOSE)
    .filter((element) => element.tagName === "BUTTON")
    .map((button) => button.closest("tr").querySelector('a[href*="/cases/view/"]').getAttribute("href").split("/").slice(-1)[0]);

describe("TableCase, the button that closes a case", () => {
  afterEach(cleanup);

  it("is shown to an analyst on the cases of the analyst api", async () => {
    permissions = ["view_case", "change_case"];
    await table([analystCase, networkAdminCase]);
    expect(closable()).toEqual(["3"]);
  });

  it("is shown on the cases of the network admin api to whoever may change them there", async () => {
    permissions = ["view_case_network_admin", "change_case_network_admin"];
    await table([analystCase, networkAdminCase]);
    expect(closable()).toEqual(["7"]);
  });

  it("is not shown to whoever may only read the cases", async () => {
    permissions = ["view_case", "view_case_network_admin"];
    await table([analystCase, networkAdminCase]);
    expect(closable()).toEqual([]);
  });

  it("is not shown where the table is asked not to", async () => {
    permissions = ["view_case", "change_case", "change_case_network_admin"];
    await table([analystCase, networkAdminCase], { disableCloseCase: true });
    expect(closable()).toEqual([]);
  });

  it("links every case to the views of the prefix it is given", async () => {
    permissions = ["view_case_network_admin"];
    await table([networkAdminCase], { basePath: "/networkadmin" });
    const views = screen.getAllByRole("link").map((link) => link.getAttribute("href"));
    expect(views.filter((to) => to.includes("/cases/view/"))).toEqual(["/networkadmin/cases/view/7"]);
  });
});
