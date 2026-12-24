import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ViewFiles from "./ViewFiles";

/**
 * The card fetches an evidence file and saves it from the page itself: no
 * tab is opened, so a popup blocker has nothing to stop, and a refusal of
 * the api does not replace the page.
 */

const downloadEvidence = vi.fn();
const setAlert = vi.fn();

vi.mock("../../api/services/evidences", () => ({
  deleteEvidence: vi.fn(),
  downloadEvidence: (...args) => downloadEvidence(...args)
}));
vi.mock("../../utils/setAlert", () => ({ default: (...args) => setAlert(...args) }));
vi.mock("../Alert/Alert", () => ({ default: () => null }));
vi.mock("../Modal/ModalConfirm", () => ({ default: () => null }));
vi.mock("../Field/DateShowField", () => ({ default: () => null }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key) => key }) }));

const evidence = {
  url: "http://ngen.test/api/evidence/7/",
  file: "http://ngen.test/api/media/evidence/Event/1/abc.txt?sig=old",
  original_filename: "own.txt",
  mime: "text/plain",
  size: 12
};

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("ViewFiles", () => {
  let saved;
  let open;
  let objectUrls;

  beforeEach(() => {
    saved = [];
    downloadEvidence.mockReset();
    setAlert.mockReset();
    // jsdom has no object urls
    objectUrls = { create: URL.createObjectURL, revoke: URL.revokeObjectURL };
    URL.createObjectURL = vi.fn(() => "blob:ngen/1");
    URL.revokeObjectURL = vi.fn();
    // the link the card follows to hand the file to the browser
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
      saved.push({ href: this.href, download: this.download, target: this.target });
    });
    // a browser that blocks popups: nothing the card does may need one
    open = vi.spyOn(window, "open").mockReturnValue(null);
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
    URL.createObjectURL = objectUrls.create;
    URL.revokeObjectURL = objectUrls.revoke;
  });

  const click = (text) => {
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    fireEvent(screen.getByText(text), event);
    return event;
  };

  it("fetches the file and saves it under its own name", async () => {
    const blob = new Blob(["content"]);
    downloadEvidence.mockResolvedValue({ evidence, blob });
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    const event = click(/own.txt/);
    await flush();
    expect(event.defaultPrevented).toBe(true);
    expect(downloadEvidence).toHaveBeenCalledWith(evidence);
    expect(URL.createObjectURL).toHaveBeenCalledWith(blob);
    expect(saved).toEqual([{ href: "blob:ngen/1", download: "own.txt", target: "" }]);
    expect(setAlert).not.toHaveBeenCalled();
  });

  it("downloads with popups blocked: no tab is opened, the page goes nowhere", async () => {
    downloadEvidence.mockResolvedValue({ evidence, blob: new Blob(["content"]) });
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    click(/own.txt/);
    await flush();
    expect(open).not.toHaveBeenCalled();
    expect(saved).toHaveLength(1);
    // the visible link asks for no tab either, and the one used is gone
    expect(
      screen
        .getByText(/own.txt/)
        .closest("a")
        .getAttribute("target")
    ).toBeNull();
    expect(document.querySelectorAll("body > a")).toHaveLength(0);
  });

  it("saves under a plain name, whatever the api knows the file by", async () => {
    const cases = [
      [{ original_filename: "evidence/Event/1/abc.txt" }, "abc.txt"],
      [{ original_filename: "..\\..\\own.txt" }, "own.txt"],
      [{ original_filename: "" }, "abc.txt"],
      [{ original_filename: ".." }, "abc.txt"],
      [{ original_filename: "  " }, "abc.txt"],
      [{ original_filename: "folder/" }, "abc.txt"],
      [{ original_filename: null, file: "http://ngen.test/api/media/evidence/a%2Fb.txt?sig=x" }, "b.txt"],
      [{ original_filename: null, file: "http://ngen.test/api/media/evidence/100%.txt?sig=x" }, "100%.txt"],
      [{ original_filename: null, file: "http://ngen.test/api/media/evidence/Event/1/informe%20final.pdf?sig=x" }, "informe final.pdf"],
      [{ original_filename: null, file: null }, "evidence"]
    ];
    for (const [fields, expected] of cases) {
      saved.length = 0;
      downloadEvidence.mockResolvedValue({ evidence: { ...evidence, ...fields }, blob: new Blob(["content"]) });
      render(<ViewFiles file={evidence} index={0} disableDelete />);
      click(/own.txt/);
      await flush();
      expect(saved.map((link) => link.download)).toEqual([expected]);
      cleanup();
    }
  });

  it("lets go of the file it handed over, after a while", async () => {
    vi.useFakeTimers();
    downloadEvidence.mockResolvedValue({ evidence, blob: new Blob(["content"]) });
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    click(/own.txt/);
    await vi.advanceTimersByTimeAsync(1000);
    expect(saved).toHaveLength(1);
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(60000);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:ngen/1");
  });

  it("says so when the api refuses, and saves nothing", async () => {
    downloadEvidence.mockRejectedValue(new Error("410"));
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    click(/own.txt/);
    await flush();
    expect(saved).toEqual([]);
    expect(setAlert).toHaveBeenCalledWith("ngen.evidences.download.error", "error", "evidence");
    // and the card can be used again
    downloadEvidence.mockResolvedValue({ evidence, blob: new Blob(["content"]) });
    click(/own.txt/);
    await flush();
    expect(saved).toHaveLength(1);
  });

  it("shows that a download is on its way", async () => {
    let answer;
    downloadEvidence.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      })
    );
    const { container } = render(<ViewFiles file={evidence} index={0} disableDelete />);
    const link = screen.getByText(/own.txt/).closest("a");
    expect(container.querySelector(".fa-spinner")).toBeNull();
    click(/own.txt/);
    await flush();
    expect(container.querySelector(".fa-spinner")).not.toBeNull();
    expect(link.getAttribute("aria-busy")).toBe("true");
    answer({ evidence, blob: new Blob(["content"]) });
    await flush();
    expect(container.querySelector(".fa-spinner")).toBeNull();
    expect(link.getAttribute("aria-busy")).toBe("false");
  });

  it("asks once while a download is on its way", async () => {
    let answer;
    downloadEvidence.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      })
    );
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    click(/own.txt/);
    await flush();
    click(/own.txt/);
    expect(downloadEvidence).toHaveBeenCalledTimes(1);
    answer({ evidence, blob: new Blob(["content"]) });
    await flush();
    expect(saved).toHaveLength(1);
  });

  it("leaves a file that is not saved yet alone, without following its link", async () => {
    render(<ViewFiles file={{ name: "new.txt", type: "text/plain", size: 1 }} index={0} disableDelete />);
    const event = click(/new.txt/);
    await flush();
    expect(event.defaultPrevented).toBe(true);
    expect(open).not.toHaveBeenCalled();
    expect(downloadEvidence).not.toHaveBeenCalled();
    expect(saved).toEqual([]);
  });
});
