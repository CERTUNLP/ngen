import React from "react";
import { describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";
import EvidenceCard from "./EvidenceCard";

/**
 * The forms of events and cases show this card to a network admin with both
 * switches on: they read the evidence, the api refuses any they add, so the
 * card must not offer to upload or to delete.
 */

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key) => key })
}));
vi.mock("../../api/services/evidences", () => ({
  deleteEvidence: vi.fn()
}));
vi.mock("../Modal/ModalConfirm", () => ({ default: () => null }));
vi.mock("../Alert/Alert", () => ({ default: () => null }));
vi.mock("../Field/DateShowField", () => ({ default: () => null }));

const evidences = [{ url: "http://testserver/api/networkadmin/evidence/1/", original_filename: "own.txt" }];

describe("EvidenceCard", () => {
  it("offers to upload and to delete by default", () => {
    const { container } = render(<EvidenceCard evidences={evidences} setEvidences={() => {}} />);

    expect(container.querySelector('input[type="file"]')).not.toBeNull();
    expect(container.querySelector(".delete-button")).not.toBeNull();
  });

  it("only shows the files when it is read only", () => {
    const { container } = render(
      <EvidenceCard evidences={evidences} setEvidences={() => {}} disableDragAndDrop={true} disableDelete={true} />
    );

    expect(container.querySelector('input[type="file"]')).toBeNull();
    expect(container.querySelector(".dropzone")).toBeNull();
    expect(container.querySelector(".delete-button")).toBeNull();
    expect(container.textContent).toContain("own.txt");
  });
});
