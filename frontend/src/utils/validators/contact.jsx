import { isEmpty, validateAlphanumeric, validateLength, validateNumbers, validateSpace, validateURL } from "../validators";

// The address of an email contact is checked with the rule the backend applies
// when it saves the contact and when it is asked for one by email, which is
// django's EmailValidator. What follows is that validator, piece by piece, so
// that the form refuses what the api would refuse and nothing else. The same
// addresses are walked on both sides: src/utils/validators/contact.test.js here
// and ngen/tests/api/test_contact_email.py there
const EMAIL_MAX_LENGTH = 255; // the username of a contact
// Four letters ride along with A-Z wherever it is written below (ſ, the kelvin
// sign, İ and ı): python takes them for s, k and i when it ignores case, so the
// backend lets them through, and the form has to as well
/* eslint-disable no-control-regex */
const EMAIL_USER =
  /^[-!#$%&'*+/=?^_`{}|~0-9A-Z\u017f\u212a\u0130\u0131]+(\.[-!#$%&'*+/=?^_`{}|~0-9A-Z\u017f\u212a\u0130\u0131]+)*$|^"([\x01-\x08\x0b\x0c\x0e-\x1f!#-[\]-\x7f\u017f\u212a\u0130\u0131]|\\[\x01-\x09\x0b\x0c\x0e-\x7f\u017f\u212a\u0130\u0131])*"$/i;
// the last label is two to 63 characters that do not end in a hyphen, written
// without the lookbehind of the original, which an old Safari cannot read
const EMAIL_DOMAIN =
  /^((?:[A-Z0-9\u017f\u212a\u0130\u0131](?:[A-Z0-9\u017f\u212a\u0130\u0131-]{0,61}[A-Z0-9\u017f\u212a\u0130\u0131])?\.)+)(?:[A-Z0-9\u017f\u212a\u0130\u0131-]{1,62}[A-Z0-9\u017f\u212a\u0130\u0131])$/i;
const EMAIL_LITERAL = /^\[([A-F0-9:.]+)\]$/i;
const EMAIL_IPV4 = /^(?:(?:0|[1-9][0-9]{0,2})\.){3}(?:0|[1-9][0-9]{0,2})$/;
const EMAIL_DOMAIN_ALLOWLIST = ["localhost"];
const ASCII = /^[\x00-\x7f]*$/;

const validateEmailIPv4 = (address) => {
  return EMAIL_IPV4.test(address) && address.split(".").every((octet) => Number(octet) <= 255);
};

// An IPv6 address as python's ipaddress reads it, no longer than django lets
// it be: eight groups of up to four hexadecimal digits, a single "::" for one
// or more groups of zeros, and an IPv4 address allowed in place of the last two
const validateEmailIPv6 = (address) => {
  if (address.length > 39) {
    return false;
  }
  const parts = address.split(":");
  if (parts.length < 3) {
    return false;
  }
  if (parts[parts.length - 1].includes(".")) {
    if (!validateEmailIPv4(parts.pop())) {
      return false;
    }
    parts.push("0", "0");
  }
  if (parts.length > 9) {
    return false;
  }
  const gaps = parts.slice(1, -1).filter((part) => part === "").length;
  if (gaps > 1) {
    return false;
  }
  const first = parts[0] === "";
  const last = parts[parts.length - 1] === "";
  if (gaps === 1) {
    const gap = parts.indexOf("", 1);
    // an address may begin or end with a colon only as part of the "::"
    if ((first && gap !== 1) || (last && gap !== parts.length - 2)) {
      return false;
    }
    const written = parts.filter((part) => part !== "").length;
    if (written > 7) {
      return false;
    }
  } else if (parts.length !== 8 || first || last) {
    return false;
  }
  return parts.every((part) => part === "" || /^[0-9A-F]{1,4}$/i.test(part));
};

const validateEmailLiteral = (address) => {
  return validateEmailIPv4(address) || validateEmailIPv6(address);
};

const validateEmailDomain = (domain) => {
  if (EMAIL_DOMAIN.test(domain)) {
    return true;
  }
  const literal = EMAIL_LITERAL.exec(domain);
  return literal !== null && validateEmailLiteral(literal[1]);
};

// A domain written with its own letters (ñandú.com.ar) is taken in the form it
// travels in (xn--and-6ma2c.com.ar). The browser is stricter than python in two
// corners nobody types, and refuses here what the backend would take: a domain
// that mixes such letters with a label that looks encoded and is not
// (xn--a.éom), and one that mixes them with an ending made of digits (ñandú.123)
const toAsciiDomain = (domain) => {
  if (ASCII.test(domain) || /[\x00-\x20\x7f\s/\\?#@:[\]%]/.test(domain)) {
    return null;
  }
  try {
    return new URL(`http://${domain}`).hostname;
  } catch {
    return null;
  }
};

/* eslint-enable no-control-regex */

const validateContactEmailAddress = (email) => {
  if (typeof email !== "string" || !email.includes("@") || email.length > EMAIL_MAX_LENGTH) {
    return false;
  }
  const at = email.lastIndexOf("@");
  const user = email.slice(0, at);
  const domain = email.slice(at + 1);
  if (!EMAIL_USER.test(user)) {
    return false;
  }
  if (EMAIL_DOMAIN_ALLOWLIST.includes(domain) || validateEmailDomain(domain)) {
    return true;
  }
  const ascii = toAsciiDomain(domain);
  return ascii !== null && validateEmailDomain(ascii);
};

const validateName = (name) => {
  //return (validateAlphanumeric(name) && validateLength(name, 100) && validateSpace(name))// tengo que ver la funcion de este metodo validateSpace(name)
  if (name) {
    return validateAlphanumeric(name) && validateLength(name, 100);
  }
  return null;
};

const validateSelect = (option) => {
  if (option) {
    return !isEmpty(option);
  }
  return null;
};

const validateContact = (contact) => {
  if (contact) {
    return validateSpace(contact); // no entinedo porque un selec
  }
  return null;
};

// The api trims what it is sent before it checks it, with what python takes
// for a space. That is not what String.trim() takes: the browser also removes
// a byte order mark, which the api leaves in place and then refuses, and keeps
// five separators the api removes. The form checks, compares and sends the
// address trimmed the way the api will trim it
const PYTHON_SPACE = "\\t\\n\\x0b\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
const PYTHON_SPACE_AROUND = new RegExp(`^[${PYTHON_SPACE}]+|[${PYTHON_SPACE}]+$`, "g");

const trimContactUsername = (username) => {
  return typeof username === "string" ? username.replace(PYTHON_SPACE_AROUND, "") : username;
};

const validateContactMail = (contactMail) => {
  return typeof contactMail === "string" && validateContactEmailAddress(trimContactUsername(contactMail));
};

const validateContactPhone = (contactPhone) => {
  return validateSpace(contactPhone) && validateNumbers(contactPhone);
};

const validateContactURI = (contactURI) => {
  return validateSpace(contactURI) && validateURL(contactURI);
};

const validateContactTelegram = (contactTelegram) => {
  return validateSpace(contactTelegram) && validateAlphanumeric(contactTelegram);
};

// An email contact that was loaded before this rule may carry what is not an
// address. The backend still saves it when neither its address nor its type
// change, so that the rest of it can be edited, and the form does the same
const isContactUsernameUntouched = (contact, type, original) => {
  return (
    !!original &&
    type === "email" &&
    original.type === "email" &&
    original.username !== undefined &&
    trimContactUsername(contact) === original.username
  );
};

export {
  validateName,
  validateSelect,
  validateContact,
  validateContactMail,
  validateContactEmailAddress,
  isContactUsernameUntouched,
  trimContactUsername,
  validateContactPhone,
  validateContactURI,
  validateContactTelegram
};
