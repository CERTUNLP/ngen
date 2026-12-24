import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ViewFiles from "./ViewFiles";

/**
 * A signed link to an evidence file expires: the card downloads the file with
 * a fresh link, asked for on the click, in the page itself: no tab is opened,
 * so a popup blocker has nothing to stop.
 */

const getEvidence = vi.fn();

vi.mock("../../api/services/evidences", () => ({
  deleteEvidence: vi.fn(),
  getEvidence: (...args) => getEvidence(...args)
}));
vi.mock("../Alert/Alert", () => ({ default: () => null }));
vi.mock("../Modal/ModalConfirm", () => ({ default: () => null }));
vi.mock("../Field/DateShowField", () => ({ default: () => null }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key) => key }) }));

const evidence = {
  url: "http://ngen.test/api/evidence/7/",
  file: "http://ngen.test/api/media/evidence/own.txt?s=old",
  original_filename: "own.txt",
  mime: "text/plain",
  size: 12
};

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("ViewFiles", () => {
  let followed;
  let open;

  beforeEach(() => {
    followed = [];
    getEvidence.mockReset();
    // the link the card follows to start the download, instead of navigating
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
      followed.push(this.href);
    });
    // a browser that blocks popups: nothing the card does may need one
    open = vi.spyOn(window, "open").mockReturnValue(null);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("downloads the file with a fresh link", async () => {
    getEvidence.mockResolvedValue({ data: { ...evidence, file: "http://ngen.test/api/media/evidence/own.txt?s=fresh" } });
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    fireEvent.click(screen.getByText(/own.txt/));
    await flush();
    expect(getEvidence).toHaveBeenCalledWith(evidence.url);
    expect(followed).toEqual(["http://ngen.test/api/media/evidence/own.txt?s=fresh"]);
  });

  it("downloads with popups blocked, without opening a tab", async () => {
    getEvidence.mockResolvedValue({ data: { ...evidence, file: "http://ngen.test/api/media/evidence/own.txt?s=fresh" } });
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    fireEvent.click(screen.getByText(/own.txt/));
    await flush();
    expect(open).not.toHaveBeenCalled();
    expect(followed).toHaveLength(1);
    // and the link it followed does not ask for a tab either
    expect(document.querySelectorAll("body > a")).toHaveLength(0);
  });

  it("does not let the click open the stale link in a tab", () => {
    getEvidence.mockReturnValue(new Promise(() => {}));
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    screen.getByText(/own.txt/).dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    expect(followed).toEqual([]);
  });

  it("falls back to the link it has when the api does not answer", async () => {
    getEvidence.mockRejectedValue(new Error("down"));
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    fireEvent.click(screen.getByText(/own.txt/));
    await flush();
    expect(followed).toEqual([evidence.file]);
  });

  it("falls back to the link it has when the answer carries no file", async () => {
    getEvidence.mockResolvedValue({ data: { ...evidence, file: null } });
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    fireEvent.click(screen.getByText(/own.txt/));
    await flush();
    expect(followed).toEqual([evidence.file]);
  });

  it("leaves a file that is not saved yet alone", async () => {
    render(<ViewFiles file={{ name: "new.txt", type: "text/plain", size: 1 }} index={0} disableDelete />);
    fireEvent.click(screen.getByText(/new.txt/));
    await flush();
    expect(open).not.toHaveBeenCalled();
    expect(getEvidence).not.toHaveBeenCalled();
  });
});
