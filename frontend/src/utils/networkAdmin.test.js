import { describe, expect, it, vi } from "vitest";
import { closeCasePermission, networkAdminPath } from "./networkAdmin";

const hasPermissions = vi.fn();

vi.mock("utils/permissions", () => ({
  currentUserHasPermissions: (...args) => hasPermissions(...args)
}));

const holding = (...permissions) => hasPermissions.mockImplementation((required) => required.every((p) => permissions.includes(p)));

describe("networkAdminPath", () => {
  it("is empty for whoever may list the resource as an analyst", () => {
    holding("view_event", "view_event_network_admin");
    expect(networkAdminPath("event")).toBe("");
  });

  it("is the network admin prefix for whoever may list it only as one", () => {
    holding("view_case_network_admin");
    expect(networkAdminPath("case")).toBe("/networkadmin");
  });

  it("is empty for whoever may list it neither way", () => {
    holding();
    expect(networkAdminPath("event")).toBe("");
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
