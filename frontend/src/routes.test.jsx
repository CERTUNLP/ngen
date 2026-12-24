import { describe, expect, it, vi } from "vitest";

/**
 * A network admin reads their events and does not create or edit them. The
 * forms of events are reached through a route, and the buttons that lead to
 * one are only rendered when the route exists (CrudButton with
 * checkPermRoute asks routePermissions): without the route there is neither
 * the button nor the page behind a typed url.
 */

vi.mock("./layouts/AdminLayout", () => ({ default: () => null }));
vi.mock("./layouts/PublicLayout", () => ({ default: () => null }));
vi.mock("./components/Loader/Loader", () => ({ default: () => null }));
vi.mock("./components/Auth/GuestGuard", () => ({ default: () => null }));
vi.mock("./components/Auth/AuthGuard", () => ({ default: () => null }));
vi.mock("./components/Auth/PermissionGuard", () => ({ default: () => null }));
vi.mock("./store", () => ({ default: { getState: () => ({ account: { user: {} } }), dispatch: () => {} } }));

const { default: routes } = await import("./routes");
const { routePermissions } = await import("./utils/permissions");

const paths = routes.map((route) => route.path);

describe("routes of the network admin", () => {
  it("have no form to create or edit an event", () => {
    expect(paths.filter((path) => /^\/networkadmin\/events\/(create|edit)/.test(path))).toEqual([]);
    expect(routePermissions("/networkadmin/events/create")).toBe(false);
    expect(routePermissions("/networkadmin/events/edit/7")).toBe(false);
  });

  it("still list and show their events", () => {
    expect(routePermissions("/networkadmin/events")).toEqual(["view_event_network_admin"]);
    expect(routePermissions("/networkadmin/events/view/7")).toEqual(["view_event_network_admin"]);
  });

  it("leave the forms of the analysts where they were", () => {
    expect(routePermissions("/events/create")).toEqual(["add_event"]);
    expect(routePermissions("/events/edit/7")).toEqual(["change_event"]);
  });

  it("send an unknown url to the start", () => {
    expect(paths[paths.length - 1]).toBe("*");
  });
});
