import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import Profile from "./Profile";

/**
 * Every user opens their profile and reads their own groups and permissions
 * in it: the profile tells them by url and the two lists name them. The name
 * of the priority comes from a catalog not every user may list.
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

  it("names the groups and the permissions of the user, whatever they hold", async () => {
    permissions = ["view_userprofile", "change_userprofile"];
    render(<Profile />);
    expect(await screen.findByDisplayValue("someone")).toBeTruthy();
    expect(await screen.findByDisplayValue("Network Admin")).toBeTruthy();
    expect(await screen.findByDisplayValue("Some permission")).toBeTruthy();
    expect(screen.getByText("w.groups")).toBeTruthy();
    expect(screen.getByText("w.permissions")).toBeTruthy();
    expect(screen.getByText("ngen.password")).toBeTruthy();
  });

  it("does not ask for the priorities the user may not list, nor shows the row", async () => {
    permissions = ["view_userprofile", "change_userprofile"];
    render(<Profile />);
    expect(await screen.findByDisplayValue("Network Admin")).toBeTruthy();
    expect(getMinifiedPriority).not.toHaveBeenCalled();
    expect(screen.queryByText("ngen.priority_one")).toBeNull();
  });

  it("names the priority to who may list them", async () => {
    permissions = ["view_userprofile", "view_minified_priority"];
    render(<Profile />);
    expect(await screen.findByDisplayValue("High")).toBeTruthy();
    expect(screen.getByText("ngen.priority_one")).toBeTruthy();
  });
});
