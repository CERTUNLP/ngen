import { describe, expect, it } from "vitest";
import { isContactUsernameUntouched, trimContactUsername, validateContactEmailAddress, validateContactMail } from "./contact";

/**
 * The form takes the address of an email contact with the rule the backend
 * applies when it saves it, which is django's email validator. The two lists
 * are to be kept equal to the ones in ngen/tests/api/test_contact_email.py,
 * where the backend walks the same addresses: an address that one side takes
 * and the other refuses is what these tests are for.
 */
const VALID_EMAILS = [
  "mesa@cert.unlp.edu.ar",
  "Soporte.Tecnico+abuse@Example.COM",
  "o'brien_x-1@sub-domain.example.org",
  "a@b.co",
  "user@123.com",
  "user@example.museum",
  "user@xn--and-6ma2c.com.ar",
  "user@ñandú.com.ar",
  "noc@localhost",
  "postmaster@[192.168.0.1]",
  "postmaster@[2001:db8::1]",
  "postmaster@[::ffff:192.168.0.1]",
  "postmaster@[1:2:3:4:5:6:7::]",
  "\u017foporte@example.com",
  "\u212a\u0130\u0131@example.com",
  '"john.doe"@example.com'
];

const INVALID_EMAILS = [
  "soporte",
  "cert.unlp.edu.ar",
  "@example.com",
  "soporte@",
  "soporte@intranet",
  "soporte@example.c",
  "soporte@cert unlp.edu.ar",
  "so porte@example.com",
  " soporte@example.com",
  "soporte@example.com ",
  "soporte@example.com\n",
  ".soporte@example.com",
  "soporte.@example.com",
  "so..porte@example.com",
  "soporte@.example.com",
  "soporte@example..com",
  "soporte@-example.com",
  "soporte@example-.com",
  "soporte@example.com-",
  "soporte@exam_ple.com",
  "ñandú@example.com",
  "a@b@example.com",
  '"john doe"@example.com',
  "Soporte <soporte@example.com>",
  "soporte@example.com,otro@example.com",
  "soporte@[999.1.1.1]",
  "soporte@[01.2.3.4]",
  "soporte@[2001:db8::zz]",
  "soporte@[::ffff:01.2.3.4]",
  "soporte@[12345::1]",
  "soporte@[1::2::3]",
  "soporte@[:1]",
  "soporte@[1:2:3:4:5:6:7:8:9]",
  "soporte@[0000:0000:0000:0000:0000:ffff:192.168.100.200]",
  "soporte@[1.2.3.4:5]",
  "\u00e9@example.com",
  "soporte@example.com\x00"
];

describe("the address of an email contact", () => {
  it.each(VALID_EMAILS)("takes %j", (email) => {
    expect(validateContactEmailAddress(email)).toBe(true);
    expect(validateContactMail(email)).toBe(true);
  });

  it.each(INVALID_EMAILS)("refuses %j", (email) => {
    expect(validateContactEmailAddress(email)).toBe(false);
  });

  it("refuses what is empty or is not a text", () => {
    for (const nothing of ["", "   ", null, undefined, 5]) {
      expect(validateContactEmailAddress(nothing)).toBe(false);
      expect(validateContactMail(nothing)).toBe(false);
    }
  });

  it("refuses an address longer than the username of a contact", () => {
    const domain = "@example.com";
    expect(validateContactEmailAddress("a".repeat(255 - domain.length) + domain)).toBe(true);
    expect(validateContactEmailAddress("a".repeat(256 - domain.length) + domain)).toBe(false);
  });

  it("looks at the address without the spaces around it, as the api does", () => {
    expect(validateContactMail("  mesa@example.com ")).toBe(true);
    expect(validateContactMail("mesa@example.com\n")).toBe(true);
    expect(validateContactMail("mesa @example.com")).toBe(false);
  });

  it("trims the address with what the api takes for a space", () => {
    // every character python strips, on both sides
    const spaces =
      "\t\n\x0b\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000";
    expect(spaces.length).toBe(29);
    expect(trimContactUsername(`${spaces}mesa@example.com${spaces}`)).toBe("mesa@example.com");
    expect(trimContactUsername("mesa de ayuda")).toBe("mesa de ayuda");
    expect(trimContactUsername(undefined)).toBe(undefined);
    // a separator the browser would keep: the api removes it, and so does the form
    expect("mesa@example.com\x1f".trim()).toBe("mesa@example.com\x1f");
    expect(validateContactMail("mesa@example.com\x1f")).toBe(true);
    // a byte order mark, which the browser would remove: the api keeps it and
    // refuses the address, so the form refuses it instead of sending it
    expect("\ufeffmesa@example.com".trim()).toBe("mesa@example.com");
    expect(trimContactUsername("\ufeffmesa@example.com")).toBe("\ufeffmesa@example.com");
    expect(validateContactMail("\ufeffmesa@example.com")).toBe(false);
    // neither is a zero width space a space
    expect(validateContactMail("\u200bmesa@example.com")).toBe(false);
  });

  it("refuses what only the former rule of the form took", () => {
    // letters of its own before the @, a domain that begins with a hyphen
    // and anything at all between quotes
    for (const email of ["ñandú@example.com", "soporte@-example.com", '"a"b"@example.com']) {
      expect(validateContactMail(email)).toBe(false);
    }
  });

  it("tells when the stored address and type of an email contact are untouched", () => {
    const stored = { username: "mesa de ayuda", type: "email" };
    expect(validateContactMail(stored.username)).toBe(false);
    expect(isContactUsernameUntouched("mesa de ayuda", "email", stored)).toBe(true);
    // spaces around it are not a change: the api compares what it trimmed
    expect(isContactUsernameUntouched(" mesa de ayuda\n", "email", stored)).toBe(true);
    // the address or the type changed: it is checked again
    expect(isContactUsernameUntouched("mesa", "email", stored)).toBe(false);
    expect(isContactUsernameUntouched("Mesa de ayuda", "email", stored)).toBe(false);
    expect(isContactUsernameUntouched("mesa de ayuda", "telegram", stored)).toBe(false);
    // a new contact has nothing stored, and neither has one still loading
    expect(isContactUsernameUntouched("mesa de ayuda", "email", undefined)).toBe(false);
    expect(isContactUsernameUntouched(undefined, undefined, {})).toBe(false);
    // only the address of an email contact is let through this way
    expect(isContactUsernameUntouched("cert unlp", "telegram", { username: "cert unlp", type: "telegram" })).toBe(false);
  });

  it("takes what the former rule of the form refused", () => {
    for (const email of ["noc@localhost", "user@123.com", "user@ñandú.com.ar", "postmaster@[2001:db8::1]"]) {
      expect(validateContactMail(email)).toBe(true);
    }
  });
});
