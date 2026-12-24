import { describe, expect, it, vi } from "vitest";
import { closeCasePermission, dashboardBasePath } from "./networkAdmin";

let user;

// What utils/permissions answers for the user of the store
vi.mock("utils/permissions", () => ({
  currentUserHasPermissions: (required) => user.is_superuser || required.every((p) => user.permissions.includes(p)),
  userIsStaff: () => user.is_staff
}));

const as = ({ permissions = [], is_staff = false, is_superuser = false }) => {
  user = { permissions, is_staff, is_superuser };
};

/**
 * The same rule as DashboardView._get_presenter of the api: the dashboard is
 * the one of a network admin for whoever is not a superuser, not staff and
 * may not list every event.
 */
describe("dashboardBasePath", () => {
  it("is the network admin prefix for a network admin", () => {
    as({ permissions: ["view_event_network_admin", "view_case_network_admin"] });
    expect(dashboardBasePath()).toBe("/networkadmin");
  });

  it("is empty for whoever may list every event", () => {
    as({ permissions: ["view_event", "view_event_network_admin"] });
    expect(dashboardBasePath()).toBe("");
  });

  it("is empty for a staff member, whatever they may list", () => {
    as({ is_staff: true, permissions: ["view_event_network_admin", "view_case_network_admin"] });
    expect(dashboardBasePath()).toBe("");
  });

  it("is empty for a superuser", () => {
    as({ is_superuser: true });
    expect(dashboardBasePath()).toBe("");
  });

  it("does not depend on the cases: they are scoped along with the events", () => {
    as({ permissions: ["view_event", "view_case_network_admin"] });
    expect(dashboardBasePath()).toBe("");
    as({ permissions: ["view_case", "view_event_network_admin"] });
    expect(dashboardBasePath()).toBe("/networkadmin");
  });
});

describe("closeCasePermission", () => {
  it("is the network admin permission for a case of the network admin api", () => {
    expect(closeCasePermission({ url: "http://ngen.test/api/networkadmin/case/3/" })).toBe("change_case_network_admin");
  });

  it("is the analyst permission otherwise", () => {
    expect(closeCasePermission({ url: "http://ngen.test/api/case/3/" })).toBe("change_case");
    expect(closeCasePermission({})).toBe("change_case");
    expect(closeCasePermission(undefined)).toBe("change_case");
  });
});
