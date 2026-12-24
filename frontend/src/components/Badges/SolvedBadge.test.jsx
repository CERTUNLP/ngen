import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { SolvedBadge, SolvedEventsBadge } from "./SolvedBadge";

/**
 * What a table tells about the solved mark: when the event was marked, by whom
 * when the API says so, how many detections arrived afterwards, and how many
 * of the events of a case are marked.
 */

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key, values) => (values ? `${key} ${JSON.stringify(values)}` : key) })
}));

const solvedDate = "2026-12-18T12:00:00Z";
const date = new Date(solvedDate).toLocaleString();
// The badge of the mark, told from the one of the recurrences by its title
const solvedBadge = () => screen.getByTitle(/^ngen\.event\.solved\.(since|by) /);

afterEach(cleanup);

describe("SolvedBadge", () => {
  it("shows nothing on an event that is not marked", () => {
    const { container } = render(<SolvedBadge solvedDate={null} recurrences={3} />);

    expect(container.innerHTML).toBe("");
  });

  it("tells when the event was marked, and no recurrences while there are none", () => {
    render(<SolvedBadge solvedDate={solvedDate} recurrences={0} />);

    expect(solvedBadge().textContent.trim()).toBe(`ngen.event.solved ${date}`);
    expect(solvedBadge().getAttribute("title")).toBe(`ngen.event.solved.since ${JSON.stringify({ date })}`);
    expect(screen.queryByText("ngen.event.solved.recurrences", { exact: false })).toBeNull();
  });

  it("tells who marked it when the API says so", () => {
    render(<SolvedBadge solvedDate={solvedDate} solvedBy="netadmin" />);

    expect(solvedBadge().getAttribute("title")).toBe(`ngen.event.solved.by ${JSON.stringify({ date, user: "netadmin" })}`);
  });

  it("tells how many detections arrived after the mark", () => {
    render(<SolvedBadge solvedDate={solvedDate} recurrences={3} />);

    const recurrences = screen.getByText(`ngen.event.solved.recurrences ${JSON.stringify({ count: 3 })}`, { exact: false });
    expect(recurrences.getAttribute("title")).toBe("ngen.event.solved.recurrences.help");
  });

  it("shows the mark without a date when the date cannot be read", () => {
    render(<SolvedBadge solvedDate="not a date" />);

    expect(solvedBadge().textContent.trim()).toBe("ngen.event.solved");
  });
});

describe("SolvedEventsBadge", () => {
  const text = (solved, total) => `ngen.case.events_solved ${JSON.stringify({ solved, total })}`;

  it("shows nothing on a case without events or without the counters", () => {
    expect(render(<SolvedEventsBadge solved={0} total={0} />).container.innerHTML).toBe("");
    expect(render(<SolvedEventsBadge />).container.innerHTML).toBe("");
  });

  it("tells how many of the events are solved, in a colour of its own for none, some and all", () => {
    const { rerender } = render(<SolvedEventsBadge solved={0} total={2} />);
    expect(screen.getByText(text(0, 2)).className).toContain("bg-secondary");

    rerender(<SolvedEventsBadge solved={1} total={2} />);
    expect(screen.getByText(text(1, 2)).className).toContain("bg-info");

    rerender(<SolvedEventsBadge solved={2} total={2} />);
    expect(screen.getByText(text(2, 2)).className).toContain("bg-success");
  });
});
