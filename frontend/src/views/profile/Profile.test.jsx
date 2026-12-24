import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import Profile from "./Profile";

/**
 * Every user opens their profile, but the names of the priority, the groups
 * and the permissions come from catalogs not every user may list: they are
 * asked for, and shown, only to who may.
 */

let permissions;
const getMinifiedGroups = vi.fn();
const getMinifiedPermissions = vi.fn();
const getMinifiedPriority = vi.fn();

vi.mock("../../store", () => ({
  default: {
    getState: () => ({ account: { user: { permissions } } })
  }
}));
vi.mock("../../api/services/profile", () => ({
  getProfile: () =>
    Promise.resolve({
      data: [
        {
          username: "someone",
          priority: "http://ngen.test/api/administration/priority/1/",
          groups: ["http://ngen.test/api/groups/4/"],
          user_permissions: ["http://ngen.test/api/permission/9/"]
        }
      ]
    }),
  getApiKey: vi.fn()
}));
vi.mock("api/services/groups", () => ({ getMinifiedGroups: (...args) => getMinifiedGroups(...args) }));
vi.mock("../../api/services/permissions", () => ({ getMinifiedPermissions: (...args) => getMinifiedPermissions(...args) }));
vi.mock("api/services/priorities", () => ({ getMinifiedPriority: (...args) => getMinifiedPriority(...args) }));
vi.mock("./components/ModalChangePassword", () => ({ default: () => null }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key) => key })
}));

describe("Profile", () => {
  beforeEach(() => {
    getMinifiedGroups.mockResolvedValue([{ url: "http://ngen.test/api/groups/4/", name: "Network Admin" }]);
    getMinifiedPermissions.mockResolvedValue([{ url: "http://ngen.test/api/permission/9/", name: "Some permission" }]);
    getMinifiedPriority.mockResolvedValue([{ url: "http://ngen.test/api/administration/priority/1/", name: "High" }]);
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("asks for no catalog the user may not list, and shows the rest", async () => {
    permissions = ["view_userprofile", "change_userprofile"];
    render(<Profile />);
    expect(await screen.findByDisplayValue("someone")).toBeTruthy();
    expect(getMinifiedGroups).not.toHaveBeenCalled();
    expect(getMinifiedPermissions).not.toHaveBeenCalled();
    expect(getMinifiedPriority).not.toHaveBeenCalled();
    expect(screen.queryByText("w.groups")).toBeNull();
    expect(screen.queryByText("w.permissions")).toBeNull();
    expect(screen.queryByText("ngen.priority_one")).toBeNull();
    expect(screen.getByText("ngen.password")).toBeTruthy();
  });

  it("names the priority, the groups and the permissions to who may list them", async () => {
    permissions = ["view_userprofile", "view_minified_group", "view_minified_permission", "view_minified_priority"];
    render(<Profile />);
    expect(await screen.findByDisplayValue("Network Admin")).toBeTruthy();
    expect(await screen.findByDisplayValue("Some permission")).toBeTruthy();
    expect(await screen.findByDisplayValue("High")).toBeTruthy();
  });

  it("asks only for the catalogs the user may list", async () => {
    permissions = ["view_userprofile", "view_minified_priority"];
    render(<Profile />);
    expect(await screen.findByDisplayValue("High")).toBeTruthy();
    expect(getMinifiedGroups).not.toHaveBeenCalled();
    expect(screen.queryByText("w.groups")).toBeNull();
  });
});
