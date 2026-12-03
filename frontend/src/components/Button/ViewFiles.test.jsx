import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ViewFiles from "./ViewFiles";

/**
 * A signed link to an evidence file expires: the card opens the file with a
 * fresh link, asked for on the click.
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
  afterEach(cleanup);

  it("opens the file with a fresh link", async () => {
    const tab = {};
    vi.spyOn(window, "open").mockReturnValue(tab);
    getEvidence.mockResolvedValue({ data: { ...evidence, file: "http://ngen.test/api/media/evidence/own.txt?s=fresh" } });
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    fireEvent.click(screen.getByText(/own.txt/));
    await flush();
    expect(getEvidence).toHaveBeenCalledWith(evidence.url);
    expect(tab.location).toBe("http://ngen.test/api/media/evidence/own.txt?s=fresh");
  });

  it("falls back to the link it has when the api does not answer", async () => {
    const tab = {};
    vi.spyOn(window, "open").mockReturnValue(tab);
    getEvidence.mockRejectedValue(new Error("down"));
    render(<ViewFiles file={evidence} index={0} disableDelete />);
    fireEvent.click(screen.getByText(/own.txt/));
    await flush();
    expect(tab.location).toBe(evidence.file);
  });

  it("leaves a file that is not saved yet alone", () => {
    const open = vi.spyOn(window, "open");
    render(<ViewFiles file={{ name: "new.txt", type: "text/plain", size: 1 }} index={0} disableDelete />);
    fireEvent.click(screen.getByText(/new.txt/));
    expect(open).not.toHaveBeenCalled();
    expect(getEvidence).not.toHaveBeenCalled();
  });
});
