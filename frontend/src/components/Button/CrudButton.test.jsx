import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import CrudButton from "./CrudButton";

/**
 * The cancel button is the only one that has an action of its own (go back).
 * A form that lives inside a modal passes its own onClick to close the modal,
 * and that one has to win: going back from a modal throws away the page that
 * opened it.
 */

const { navigate } = vi.hoisted(() => ({ navigate: vi.fn() }));

vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal()),
  useNavigate: () => navigate
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key) => key })
}));
vi.mock("components/Auth/PermissionCheck", () => ({
  default: ({ children }) => <>{children}</>
}));
vi.mock("utils/permissions", () => ({
  routePermissions: () => []
}));

const renderButton = (props) =>
  render(
    <MemoryRouter>
      <CrudButton {...props} />
    </MemoryRouter>
  );

describe("CrudButton", () => {
  beforeEach(() => {
    navigate.mockClear();
  });
  afterEach(cleanup);

  it("goes back when cancel gets no onClick", () => {
    renderButton({ type: "cancel" });

    fireEvent.click(screen.getByRole("button"));

    expect(navigate).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith(-1);
  });

  it("goes back when the form that holds cancel was given no handler", () => {
    // What a page form does: it passes its own optional prop straight through
    renderButton({ type: "cancel", onClick: undefined });

    fireEvent.click(screen.getByRole("button"));

    expect(navigate).toHaveBeenCalledWith(-1);
  });

  it("runs the given onClick instead of going back when cancel gets one", () => {
    const onClick = vi.fn();
    renderButton({ type: "cancel", onClick });

    fireEvent.click(screen.getByRole("button"));

    expect(onClick).toHaveBeenCalledTimes(1);
    expect(navigate).not.toHaveBeenCalled();
  });

  it("runs the given onClick on a button without an action of its own", () => {
    const onClick = vi.fn();
    renderButton({ type: "delete", onClick });

    fireEvent.click(screen.getByRole("button"));

    expect(onClick).toHaveBeenCalledTimes(1);
    expect(navigate).not.toHaveBeenCalled();
  });
});
