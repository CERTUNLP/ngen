import { describe, expect, it, vi } from "vitest";
import { closeCasePermission, dashboardBasePath } from "./networkAdmin";

let user;

// utils/permissions is the real one, reading the user of the store
vi.mock("../store", () => ({
  default: {
    getState: () => ({ account: { user } })
  }
}));

const as = ({ permissions = [], is_staff = false, is_superuser = false }) => {
  user = { permissions, is_staff, is_superuser };
};

// What the shipped groups hold of what the dashboard looks at; the network
// admin, as the group is once its permissions are fixed in the api
const INCIDENT_RESPONDER = ["view_dashboard", "view_event", "view_case", "view_contact"];
const NETWORK_ADMIN = [
  "view_dashboard",
  "view_event_network_admin",
  "view_case_network_admin",
  "view_network_network_admin",
  "view_networkentity_network_admin"
];
const ANALYST = [...INCIDENT_RESPONDER, "view_network", "view_networkentity"];

const prefixes = () => ({
  events: dashboardBasePath("events"),
  feeds: dashboardBasePath("feeds"),
  cases: dashboardBasePath("cases"),
  entities: dashboardBasePath("entities")
});

/**
 * The same rule as the `unscoped_permissions` of each dashboard view of the
 * api: a section is told without limits, with analyst links, to whoever is
 * staff, a superuser or holds every permission of that section.
 */
describe("dashboardBasePath", () => {
  it("sends a network admin to their views in every section", () => {
    as({ permissions: NETWORK_ADMIN });
    expect(prefixes()).toEqual({
      events: "/networkadmin",
      feeds: "/networkadmin",
      cases: "/networkadmin",
      entities: "/networkadmin"
    });
  });

  it("sends an incident responder to the analyst views of events and cases, not of the entities", () => {
    as({ permissions: INCIDENT_RESPONDER });
    expect(prefixes()).toEqual({ events: "", feeds: "", cases: "", entities: "/networkadmin" });
  });

  it("sends whoever holds the permissions of every section to the analyst views", () => {
    as({ permissions: ANALYST });
    expect(prefixes()).toEqual({ events: "", feeds: "", cases: "", entities: "" });
  });

  it("decides each section on its own", () => {
    as({ permissions: ["view_event", "view_case_network_admin"] });
    expect(prefixes()).toEqual({ events: "", feeds: "", cases: "/networkadmin", entities: "/networkadmin" });
    as({ permissions: ["view_case", "view_event_network_admin"] });
    expect(prefixes()).toEqual({ events: "/networkadmin", feeds: "/networkadmin", cases: "", entities: "/networkadmin" });
  });

  it("asks the entities for all of their permissions, not for one of them", () => {
    as({ permissions: ["view_networkentity", "view_network"] });
    expect(dashboardBasePath("entities")).toBe("/networkadmin");
    as({ permissions: ["view_networkentity", "view_event"] });
    expect(dashboardBasePath("entities")).toBe("/networkadmin");
    as({ permissions: ["view_networkentity", "view_network", "view_event"] });
    expect(dashboardBasePath("entities")).toBe("");
  });

  it("is empty in every section for a staff member, whatever they may list", () => {
    as({ is_staff: true, permissions: NETWORK_ADMIN });
    expect(prefixes()).toEqual({ events: "", feeds: "", cases: "", entities: "" });
  });

  it("is empty in every section for a superuser", () => {
    as({ is_superuser: true });
    expect(prefixes()).toEqual({ events: "", feeds: "", cases: "", entities: "" });
  });

  it("is the network admin prefix for a section that does not exist, whoever asks", () => {
    as({ permissions: ANALYST });
    expect(dashboardBasePath()).toBe("/networkadmin");
    expect(dashboardBasePath("case")).toBe("/networkadmin");
    as({ is_superuser: true });
    expect(dashboardBasePath("network_entities")).toBe("/networkadmin");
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
