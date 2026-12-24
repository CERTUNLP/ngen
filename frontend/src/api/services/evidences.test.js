import { beforeEach, describe, expect, it, vi } from "vitest";
import { downloadEvidence } from "./evidences";

/**
 * The file of an evidence is fetched in two calls: the evidence, which is
 * what renews an expired session and brings a link signed just now, and
 * then the file itself, as a blob, through that link.
 */

const get = vi.fn();

vi.mock("../api", () => ({ default: { get: (...args) => get(...args) } }));
vi.mock("../../utils/setAlert", () => ({ default: vi.fn() }));

const url = "http://ngen.test/api/evidence/7/";
const fresh = "http://ngen.test/api/media/evidence/Event/1/abc.txt?sig=fresh";

describe("downloadEvidence", () => {
  beforeEach(() => {
    get.mockReset();
  });

  it("asks for the evidence, then for the file through its fresh link", async () => {
    const blob = new Blob(["content"]);
    get.mockResolvedValueOnce({ data: { url, file: fresh } }).mockResolvedValueOnce({ data: blob });
    const result = await downloadEvidence(url);
    expect(get.mock.calls).toEqual([
      [url, { avoidRaise: true }],
      [fresh, { responseType: "blob", avoidRaise: true }]
    ]);
    expect(result).toEqual({ evidence: { url, file: fresh }, blob });
  });

  it("does not ask for the file when the evidence is refused", async () => {
    get.mockRejectedValueOnce(new Error("404"));
    await expect(downloadEvidence(url)).rejects.toThrow("404");
    expect(get).toHaveBeenCalledTimes(1);
  });

  it("fails when the file is refused", async () => {
    get.mockResolvedValueOnce({ data: { url, file: fresh } }).mockRejectedValueOnce(new Error("410"));
    await expect(downloadEvidence(url)).rejects.toThrow("410");
  });
});
