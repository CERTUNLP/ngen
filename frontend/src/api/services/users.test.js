import { describe, expect, it, vi } from "vitest";
import { getMinifiedUser } from "./users";

/**
 * The lists ask for the names of the users to show who reported or is
 * assigned; whoever may not list users gets nobody, not an error.
 */

const get = vi.fn();
const hasPermissions = vi.fn();

vi.mock("../api", () => ({
  default: {
    get: (...args) => get(...args)
  }
}));
vi.mock("../../utils/setAlert", () => ({
  default: vi.fn()
}));
vi.mock("../../utils/permissions", () => ({
  currentUserHasPermissions: (...args) => hasPermissions(...args)
}));

describe("getMinifiedUser", () => {
  it("asks the api for nothing when the user may not list users", async () => {
    hasPermissions.mockReturnValue(false);
    await expect(getMinifiedUser()).resolves.toEqual([]);
    expect(get).not.toHaveBeenCalled();
  });

  it("asks the api when the user may", async () => {
    hasPermissions.mockReturnValue(true);
    get.mockResolvedValue({ data: [] });
    await getMinifiedUser();
    expect(get).toHaveBeenCalledTimes(1);
  });
});
