import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import PermissionGuard from "./PermissionGuard";

/**
 * Who gets past a guarded route: only a superuser passes without the
 * permissions; a staff member is asked for them like everybody else.
 */

let account;

vi.mock("react-redux", () => ({
  useSelector: (selector) => selector({ account })
}));
vi.mock("react-router-dom", () => ({
  // eslint-disable-next-line react/prop-types
  Navigate: ({ to }) => <div>navigate:{to}</div>
}));

const guard = (permissions) =>
  render(
    <PermissionGuard permissions={permissions}>
      <div>page</div>
    </PermissionGuard>
  );

describe("PermissionGuard", () => {
  afterEach(cleanup);

  it("sends an anonymous visitor to the login", () => {
    account = { isLoggedIn: false };
    guard(["view_case"]);
    expect(screen.getByText("navigate:/login")).toBeTruthy();
  });

  it("lets a user with the permissions through", () => {
    account = { isLoggedIn: true, user: { permissions: ["view_case", "view_event"] } };
    guard(["view_case"]);
    expect(screen.getByText("page")).toBeTruthy();
  });

  it("sends a staff member without the permission away", () => {
    account = { isLoggedIn: true, user: { is_staff: true, permissions: ["view_event"] } };
    guard(["view_case"]);
    expect(screen.getByText("navigate:/unauthorized")).toBeTruthy();
  });

  it("lets a superuser through without the permission", () => {
    account = { isLoggedIn: true, user: { is_superuser: true, permissions: [] } };
    guard(["view_case"]);
    expect(screen.getByText("page")).toBeTruthy();
  });

  it("asks for nothing when the route asks for nothing", () => {
    account = { isLoggedIn: true, user: { permissions: [] } };
    guard([]);
    expect(screen.getByText("page")).toBeTruthy();
  });
});
