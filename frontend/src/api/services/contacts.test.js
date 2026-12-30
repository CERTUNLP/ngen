import { beforeEach, describe, expect, it, vi } from "vitest";
import { patchContact, postContact, putContact } from "./contacts";

/**
 * The form checks the address of a contact trimmed the way the api trims it.
 * What it sends has to be that same text, or what was checked and what is
 * saved are two different things.
 */

const post = vi.fn();
const put = vi.fn();
const patch = vi.fn();

vi.mock("../api", () => ({
  default: {
    post: (...args) => post(...args),
    put: (...args) => put(...args),
    patch: (...args) => patch(...args)
  }
}));
vi.mock("../../utils/setAlert", () => ({
  default: vi.fn()
}));

const CONTACT_URL = "http://localhost/api/contact/1/";

describe("the username of a contact as it is sent", () => {
  beforeEach(() => {
    for (const call of [post, put, patch]) {
      call.mockReset();
      call.mockResolvedValue({ data: {} });
    }
  });

  it("is trimmed when the contact is created", async () => {
    await postContact("Mesa", "  mesa@example.com\x1f\n", "", "email", "noc", "priority/1/");
    expect(post.mock.calls[0][1].username).toBe("mesa@example.com");
  });

  it("is trimmed when the contact is edited", async () => {
    await patchContact(CONTACT_URL, "Mesa", "\x1cmesa@example.com\x1f", "", "email", "noc", "priority/1/");
    expect(patch.mock.calls[0][1].username).toBe("mesa@example.com");
    await putContact(CONTACT_URL, "Mesa", " mesa@example.com\x85", "", "email", "noc", "priority/1/");
    expect(put.mock.calls[0][1].username).toBe("mesa@example.com");
  });

  it("keeps what the api would keep", async () => {
    await postContact("Mesa", "\ufeffmesa@example.com", "", "email", "noc", "priority/1/");
    expect(post.mock.calls[0][1].username).toBe("\ufeffmesa@example.com");
    await postContact("Mesa", "mesa de ayuda", "", "telegram", "noc", "priority/1/");
    expect(post.mock.calls[1][1].username).toBe("mesa de ayuda");
  });
});
