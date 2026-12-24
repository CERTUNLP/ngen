import { beforeEach, describe, expect, it, vi } from "vitest";
import { downloadEvidence } from "./evidences";

/**
 * The file of an evidence is fetched in two calls: the evidence, which is
 * what renews an expired session and brings a link signed just now, and
 * then the file itself, as a blob, through that link. When the evidence is
 * refused the link already known is used.
 */

const get = vi.fn();

vi.mock("../api", () => ({ default: { get: (...args) => get(...args) } }));
vi.mock("../../utils/setAlert", () => ({ default: vi.fn() }));

const url = "http://ngen.test/api/evidence/7/";
const old = "http://ngen.test/api/media/evidence/Event/1/abc.txt?sig=old";
const fresh = "http://ngen.test/api/media/evidence/Event/1/abc.txt?sig=fresh";
const known = { url, file: old, original_filename: "own.txt" };

describe("downloadEvidence", () => {
  beforeEach(() => {
    get.mockReset();
  });

  it("asks for the evidence, then for the file through its fresh link", async () => {
    const blob = new Blob(["content"]);
    get.mockResolvedValueOnce({ data: { ...known, file: fresh } }).mockResolvedValueOnce({ data: blob });
    const result = await downloadEvidence(known);
    expect(get.mock.calls).toEqual([
      [url, { avoidRaise: true }],
      [fresh, { responseType: "blob", avoidRaise: true }]
    ]);
    expect(result).toEqual({ evidence: { ...known, file: fresh }, blob });
  });

  it("uses the link it knows when the evidence is refused, as for a network admin", async () => {
    const blob = new Blob(["content"]);
    get.mockRejectedValueOnce(new Error("403")).mockResolvedValueOnce({ data: blob });
    const result = await downloadEvidence(known);
    expect(get.mock.calls[1]).toEqual([old, { responseType: "blob", avoidRaise: true }]);
    expect(result).toEqual({ evidence: known, blob });
  });

  it("uses the link it knows when the answer carries none", async () => {
    get.mockResolvedValueOnce({ data: { ...known, file: null } }).mockResolvedValueOnce({ data: new Blob(["content"]) });
    const result = await downloadEvidence(known);
    expect(get.mock.calls[1][0]).toBe(old);
    expect(result.evidence.file).toBe(old);
  });

  it("fails without asking for a file when there is no link at all", async () => {
    get.mockResolvedValueOnce({ data: { url, file: null } });
    await expect(downloadEvidence({ url })).rejects.toThrow("no file");
    expect(get).toHaveBeenCalledTimes(1);
  });

  it("fails when the file is refused", async () => {
    get.mockResolvedValueOnce({ data: { ...known, file: fresh } }).mockRejectedValueOnce(new Error("410"));
    await expect(downloadEvidence(known)).rejects.toThrow("410");
  });
});
