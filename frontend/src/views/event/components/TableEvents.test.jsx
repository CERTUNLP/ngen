import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TableEvents from "./TableEvents";

/**
 * The links of a row: the event goes to the views of the prefix of the
 * events, its case to the one of the cases, which is chosen on its own.
 */

vi.mock("../../../store", () => ({
  default: {
    getState: () => ({ account: { user: { permissions: [] } } })
  }
}));
vi.mock("api/services/events", () => ({ deleteEvent: vi.fn(), markSolved: vi.fn() }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key) => key })
}));
// The cells that ask the api for their own data are not what is tested
vi.mock("../../tanstackquery/TlpComponent", () => ({ default: () => null }));
vi.mock("../../tanstackquery/TaxonomyComponent", () => ({ default: () => null }));
vi.mock("views/tanstackquery/FeedComponent", () => ({ default: () => null }));
vi.mock("components/Tooltip/CidrContactTooltip", () => ({ default: () => null }));
vi.mock("components/Badges/TagContainer", () => ({ default: () => null }));

const event = {
  url: "http://ngen.test/api/networkadmin/event/12/",
  case: "http://ngen.test/api/networkadmin/case/7/",
  address_value: "10.0.0.1",
  tags: []
};

const hrefs = async (props) => {
  render(
    <MemoryRouter>
      <TableEvents
        events={[event]}
        loading={false}
        selectedEvent={[]}
        disableCheckbox={true}
        disableColumnEdit={true}
        disableColumnDelete={true}
        disableTemplate={true}
        disableMarkSolved={true}
        disableOrdering={true}
        {...props}
      />
    </MemoryRouter>
  );
  await waitFor(() => expect(screen.getAllByRole("link").length).toBeGreaterThan(0));
  // whatever else the row links to, and wherever its columns are
  const href = (view) =>
    screen
      .getAllByRole("link")
      .map((link) => link.getAttribute("href"))
      .filter((to) => to.includes(view));
  return { event: href("/events/view/"), case: href("/cases/view/") };
};

describe("TableEvents, the links of a row", () => {
  afterEach(cleanup);

  it("go to the analyst views without a prefix", async () => {
    expect(await hrefs({})).toEqual({ event: ["/events/view/12"], case: ["/cases/view/7"] });
  });

  it("go to the views of the prefix, the case included", async () => {
    expect(await hrefs({ basePath: "/networkadmin" })).toEqual({
      event: ["/networkadmin/events/view/12"],
      case: ["/networkadmin/cases/view/7"]
    });
  });

  it("take the prefix of the case on its own", async () => {
    expect(await hrefs({ basePath: "/networkadmin", casesBasePath: "" })).toEqual({
      event: ["/networkadmin/events/view/12"],
      case: ["/cases/view/7"]
    });
    cleanup();
    expect(await hrefs({ basePath: "", casesBasePath: "/networkadmin" })).toEqual({
      event: ["/events/view/12"],
      case: ["/networkadmin/cases/view/7"]
    });
  });
});
