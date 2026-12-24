from os import makedirs, path
import email
import hashlib
import logging
import re
from datetime import timedelta, timezone as dt_timezone
from django.conf import settings
from django.utils import timezone as dj_timezone
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import List
from imbox.messages import Messages
from ngen.mailer.email_protocol_strategy.email_protocol_strategy import (
    EmailProtocolStrategy,
)
from ngen.mailer.email_protocol_strategy.imap_strategy import IMAPStrategy
from ngen.models.email_message import EmailMessage

logger = logging.getLogger(__name__)


class EmailClient:
    """
    Email client class to fetch emails.
    Example usage:

    email_client = EmailClient(host="some.host", username="some_username", password="some_password")

    unread_emails = email_client.fetch_unread_emails()
    """

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        port: int = 993,
        ssl: bool = True,
        timeout: int = None,
        protocol: EmailProtocolStrategy = IMAPStrategy,
    ):

        self.protocol = protocol(
            host=host, username=username, password=password, port=port, ssl=ssl, timeout=timeout
        )

        self.login()

    def login(self):
        """
        Login to email server
        """
        if self.protocol:
            self.protocol.login()

    def logout(self):
        """
        Logout from email server
        """
        if self.protocol:
            self.protocol.logout()

    def fetch_emails(self, folder: str) -> list:
        """
        Fetch emails from a folder with a specific flag
        """
        return self.protocol.fetch_emails(folder)

    def fetch_all_emails(self) -> list:
        """
        Fetch all emails
        """
        return self.protocol.fetch_all_emails()

    def fetch_unread_emails(self) -> list:
        """
        Fetch unread emails
        """
        return self.protocol.fetch_unread_emails()

    def mark_emails_as_read(self, emails: list):
        """
        Mark emails as read
        """
        self.protocol.mark_emails_as_read(emails)

    # Helper methods

    def map_email(self, email: Messages) -> EmailMessage:
        """
        Map an imbox message (and its attachments) to an EmailMessage.

        Defensive by design: a malformed inbound message (missing Message-ID,
        Subject or Date header, or without a text/plain part) must never abort
        ingestion, and nothing is silently discarded. Plain text goes to
        ``body`` and HTML to ``body_html`` so no content is lost.
        """
        message_id = self.get_message_id(email)
        body, body_html = self._extract_body(email)
        subject = self._clean(getattr(email, "subject", "") or "")
        subject = subject.strip().replace("\r", "").replace("\n", "")

        email_message = EmailMessage(
            root_message_id=self._bound_id(self.get_root_message_id(email)) or message_id,
            parent_message_id=self._bound_id(self.get_parent_message_id(email)),
            references=self._clean(self.get_references_field(email)),
            message_id=message_id,
            senders=self._clean(getattr(email, "sent_from", None) or []),
            recipients=self._clean(getattr(email, "sent_to", None) or []),
            date=self.get_date(email),
            subject=subject[:255],
            body=body,
            body_html=body_html,
            status=EmailMessage.Status.SENT,
        )

        # A delivery status notification (bounce) carries no References to the
        # message it reports on, so on its own it would start a thread of its
        # own, detached from the case. Keep what identifies the original so
        # retrieve_emails can thread it under that message (see
        # ngen.tasks._thread_bounces). It is flagged so that it is never picked
        # as the message to reply to (CommunicationChannel.get_last_message).
        try:
            bounce = self.get_bounce_info(email)
        except Exception:  # noqa: BLE001 - never lose the message over its DSN details
            logger.exception("map_email: could not read bounce details of %s", message_id)
            bounce = None
        email_message.is_bounce = bool(bounce)
        email_message._bounced_message_id = bounce["message_id"] if bounce else None
        email_message._bounce_failures = bounce["failures"] if bounce else []

        # Defer attachment persistence until *after* de-duplication (see
        # persist_attachments / retrieve_emails): writing here, before the
        # duplicate check, let a discarded duplicate overwrite a retained
        # message's files (same Message-ID + filename), and touched the
        # filesystem for records we were about to throw away. We only carry the
        # raw imbox attachments forward on the instance for now.
        email_message._pending_attachments = getattr(email, "attachments", None) or []

        return email_message

    def persist_attachments(self, email_message: EmailMessage) -> EmailMessage:
        """
        Write the attachments deferred by :meth:`map_email` to MEDIA_ROOT and
        fill ``email_message.attachments`` with their metadata.

        Called only for the records we are actually going to store (after
        de-duplication). A single unwritable attachment is never fatal and never
        silently lost: the parsed message is kept and the failure is recorded in
        ``last_error`` so it stays visible and queryable for later recovery
        (the message is marked read, so it will not be re-fetched).
        """
        attachments = []
        errors = []
        used_names = set()

        for attachment in getattr(email_message, "_pending_attachments", None) or []:
            filename = attachment.get("filename")
            content = attachment.get("content")

            if not filename or not content:
                continue

            try:
                # The filename comes from the sender: keep only its last path
                # component so it is always stored inside this message's
                # attachment directory.
                safe_name = path.basename(str(filename).replace("\\", "/"))
                if safe_name in ("", ".", ".."):
                    raise ValueError("unusable attachment filename")
                # Two attachments of one message may share a (sanitized) name,
                # e.g. image001.png twice: give each its own file so none is
                # overwritten. The original name is kept for display.
                stem, ext = path.splitext(safe_name)
                n = 2
                while safe_name in used_names:
                    safe_name = "%s (%d)%s" % (stem, n, ext)
                    n += 1
                used_names.add(safe_name)

                attachment_path = email_message.attachment_path(safe_name)
                download_path = path.join(settings.MEDIA_ROOT, attachment_path)

                makedirs(path.dirname(download_path), exist_ok=True)
                with open(download_path, "wb") as file:
                    file.write(content.read())

                attachments.append({"name": filename, "file": attachment_path})
            except (OSError, ValueError) as e:
                # Drop only this attachment (ValueError covers e.g. a NUL in the
                # decoded filename), keep the parsed message, but leave a durable
                # trace so the loss is never silent. repr() escapes control
                # chars so the diagnostic itself is storable.
                logger.warning("Failed to save attachment %r: %s", filename, e)
                errors.append("%r: %s" % (filename, e))

        email_message.attachments = attachments
        if errors:
            note = self._clean("attachment storage failed -> %s" % "; ".join(errors))
            email_message.last_error = (
                "%s\n%s" % (email_message.last_error, note)
                if email_message.last_error
                else note
            )[:2000]

        return email_message

    @classmethod
    def _clean(cls, value):
        """
        Replace NUL characters, recursively through lists/dicts. PostgreSQL
        cannot store NUL in text or jsonb columns, so a single malformed part
        would otherwise make bulk_create fail and stall the whole batch.
        """
        if isinstance(value, str):
            return value.replace("\x00", "�")
        if isinstance(value, list):
            return [cls._clean(v) for v in value]
        if isinstance(value, dict):
            return {cls._clean(k): cls._clean(v) for k, v in value.items()}
        return value

    @staticmethod
    def _bound_id(value):
        """
        Keep a Message-ID-like value within the 998-char column. A folded header
        can exceed it (DataError on insert); fall back to a stable hash so the
        value stays deterministic for de-duplication.
        """
        if not value:
            return value
        value = EmailClient._clean(value)
        if len(value) <= 998:
            return value
        digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()
        return "<%s@long-message-id.ngen>" % digest

    @classmethod
    def _as_text(cls, value) -> str:
        """Coerce an imbox body part (str or bytes) to storable text."""
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
        return cls._clean(value or "")

    def _extract_body(self, email: Messages):
        """
        Return ``(plain_text, html)`` from an imbox message, tolerating a
        message that only has one of the two parts (or neither).
        """
        body = getattr(email, "body", None) or {}
        plain = body.get("plain") or []
        html = body.get("html") or []
        # Keep every part of each type (a multipart may carry several), joined in
        # order, so nothing is silently dropped.
        return (
            "\n".join(self._as_text(p) for p in plain),
            "\n".join(self._as_text(h) for h in html),
        )

    def build_error_message(self, email: Messages, error: Exception) -> EmailMessage:
        """
        Build a viewable placeholder EmailMessage for an inbound message that
        could not be parsed, so the conversation still shows that something
        arrived and the failure is recorded (``last_error``) instead of
        crashing the whole batch.
        """
        try:
            message_id = self.get_message_id(email)
        except Exception:  # pragma: no cover - last-resort safety net
            message_id = EmailMessage.generate_message_id(domain="no-message-id.ngen")

        # Recover threading headers best-effort so the placeholder still threads
        # into the case conversation (CommunicationChannel.get_messages filters
        # by root_message_id); fall back to its own id only if unrecoverable.
        try:
            references = self._clean(self.get_references_field(email))
        except Exception:
            references = []
        try:
            parent_message_id = self._bound_id(self.get_parent_message_id(email))
        except Exception:
            parent_message_id = None
        root_message_id = self._bound_id(references[0] if references else None) or message_id

        try:
            subject = self._clean(getattr(email, "subject", "") or "")[:255]
        except Exception:  # pragma: no cover - last-resort safety net
            subject = ""
        try:
            date = self.get_date(email)
        except Exception:  # pragma: no cover - last-resort safety net
            date = None

        return EmailMessage(
            root_message_id=root_message_id,
            parent_message_id=parent_message_id,
            references=references,
            message_id=message_id,
            senders=self._clean(getattr(email, "sent_from", None) or []),
            recipients=self._clean(getattr(email, "sent_to", None) or []),
            date=date,
            subject=subject or "[ngen] mensaje entrante no legible",
            body=self._clean(
                "[ngen] No se pudo procesar este mensaje entrante; se conserva "
                "este registro para no perder la traza.\n\n%s" % error
            ),
            status=EmailMessage.Status.SENT,
            last_error=self._clean(str(error))[:2000],
        )

    def map_emails(self, emails: list) -> List[EmailMessage]:
        """
        Map a list of imbox ``(uid, message)`` pairs to EmailMessage instances,
        preserving order (one output per input). A message that cannot be parsed
        becomes a placeholder error record (see :meth:`build_error_message`)
        instead of aborting the whole batch.
        """
        mapped = []
        for uid, email in emails:
            try:
                mapped.append(self.map_email(email))
            except Exception as exc:  # noqa: BLE001 - one bad mail must not stop ingestion
                logger.exception("map_emails: unparseable message uid=%s", uid)
                mapped.append(self.build_error_message(email, exc))
        return mapped

    def get_root_message_id(self, message: Messages):
        """
        Get first message ID from References field
        """
        reference_field = self.get_references_field(message)
        return reference_field[0] if reference_field else None

    def get_parent_message_id(self, message: Messages):
        """
        Get parent message ID from In-Reply-To field
        """
        return self.get_custom_email_field(message, "In-Reply-To") or None

    # Delivery status notifications: RFC 3464 and its internationalised form
    # (RFC 6533, sent for SMTPUTF8 mail).
    DSN_REPORT_TYPES = ("delivery-status", "global-delivery-status")
    DSN_STATUS_TYPES = ("message/delivery-status", "message/global-delivery-status")
    # Parts that carry the returned message, whole or only its headers.
    DSN_ORIGINAL_TYPES = (
        "message/rfc822",
        "text/rfc822-headers",
        "message/rfc822-headers",
        "message/global",
        "message/global-headers",
    )

    def get_bounce_info(self, message: Messages):
        """
        If the message is a delivery status notification (a
        ``multipart/report; report-type=delivery-status``), return the
        Message-ID of the returned (original) message and the recipients that
        failed, as ``{"message_id": str | None, "failures": [{"recipient": str,
        "original_recipient": str, "detail": str}, ...]}``. ``message_id`` is
        None when the original cannot be identified (the report is still a
        bounce). Return None for any other message.

        Only the report's own parts are read: the returned message may itself
        carry attached messages (or be a bounce), whose ids and failures are
        not this report's.

        Limitation: only the standard format (RFC 3464 / RFC 6533) is
        recognised. A bounce in a format of the server's own (qmail, some
        Exchange and list-server notices) or a report wrapped inside another
        message (e.g. by a gateway that adds a footer) is stored as a regular
        inbound message: not threaded under the original, not flagged.
        """
        parsed = self.map_raw_email(getattr(message, "raw_email", "") or "")
        if parsed.get_content_type() != "multipart/report":
            return None
        if (parsed.get_param("report-type") or "").lower() not in self.DSN_REPORT_TYPES:
            return None
        parts = parsed.get_payload()
        if not isinstance(parts, list):
            return None

        original_id, failures = None, []
        for part in parts:
            ctype = part.get_content_type()
            if ctype in self.DSN_ORIGINAL_TYPES:
                original_id = self._returned_message_id(part)
                break
        for part in parts:
            if part.get_content_type() in self.DSN_STATUS_TYPES:
                failures.extend(self._dsn_failures(part))

        return {"message_id": original_id, "failures": failures}

    def _returned_message_id(self, part: Message):
        """Message-ID of the original message carried by a DSN part."""
        payload = part.get_payload()
        if isinstance(payload, list):  # message/rfc822: parsed as a sub-message
            headers = payload[0] if payload else None
        else:  # headers only, as text
            raw = part.get_payload(decode=True)
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(payload or "")
            headers = email.message_from_string(text)
        message_id = headers.get("Message-ID") if headers is not None else None
        message_id = " ".join(str(message_id).split()) if message_id else ""
        return self._bound_id(message_id) or None

    @staticmethod
    def _one_line(value) -> str:
        """Header value unfolded and with whitespace collapsed to single spaces."""
        return " ".join(str(value or "").split())

    def _dsn_failures(self, part: Message):
        """
        Each recipient the DSN reports as failed, as ``{"recipient":
        "soporte@fac.unlp.edu.ar", "detail": "5.7.1 smtp; 554 5.7.1 clamav:
        virus found"}``.
        """
        blocks = part.get_payload()
        if part.get_content_type() != "message/delivery-status":
            # The email package only splits message/delivery-status into its
            # blocks; it reads the RFC 6533 (global) form as one embedded
            # message (first block as headers, the rest as its body), so
            # rebuild the text and split it here.
            if isinstance(blocks, list):
                text = "".join(b.as_string() for b in blocks)
            else:
                raw = part.get_payload(decode=True)
                text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(blocks or "")
            text = text.replace("\r\n", "\n")
            blocks = [email.message_from_string(b) for b in re.split(r"\n\s*\n", text) if b.strip()]
        if not isinstance(blocks, list):
            return []
        failures = []
        # Per-message fields (Reporting-MTA...) come in a block of their own,
        # without Action, so recipient blocks are told apart by their content.
        for block in blocks:
            if self._one_line(block.get("Action")).lower() != "failed":
                continue
            # Final-Recipient is where delivery failed; Original-Recipient,
            # when present, the address the sender used (e.g. before an alias
            # forwarded it elsewhere).
            final = self._one_line(block.get("Final-Recipient")).split(";", 1)[-1].strip()
            original = self._one_line(block.get("Original-Recipient")).split(";", 1)[-1].strip()
            detail = " ".join(
                self._one_line(block.get(h)) for h in ("Status", "Diagnostic-Code") if block.get(h)
            )
            failures.append(self._clean({
                "recipient": final or original,
                "original_recipient": original or final,
                "detail": detail,
            }))
        return failures

    # A message cannot have been sent after we received it; beyond this margin
    # (clock skew) a later Date header means a misconfigured sender clock/zone.
    DATE_FUTURE_TOLERANCE = timedelta(minutes=15)

    @staticmethod
    def _strip_comments(value: str) -> str:
        """
        Remove RFC 5322 comments "(...)", which may nest and contain
        backslash-escaped characters; quoted strings are kept as they are.
        parsedate_to_datetime does not understand comments: one before the zone
        ("12:37:05 (local time) -0300") hides the offset or breaks the parse.
        """
        out, depth, quoted, escaped = [], 0, False, False
        for ch in value:
            if escaped:
                escaped = False
                if depth == 0:
                    out.append(ch)
            elif ch == "\\":
                escaped = True
                if depth == 0:
                    out.append(ch)
            elif quoted:
                quoted = ch != '"'
                out.append(ch)
            elif ch == '"' and depth == 0:
                quoted = True
                out.append(ch)
            elif ch == "(":
                depth += 1
                if depth == 1:
                    out.append(" ")
            elif ch == ")" and depth:
                depth -= 1
            elif depth == 0:
                out.append(ch)
        return "".join(out)

    @classmethod
    def _parse_header_date(cls, value):
        """
        Parse an RFC 5322 date (comments allowed anywhere). Returns an aware
        datetime, a naive one when the header carries no usable offset
        (``-0000``, unknown zone name or none), or None when missing/invalid.
        """
        if not value:
            return None
        try:
            return parsedate_to_datetime(" ".join(cls._strip_comments(str(value)).split()))
        except (TypeError, ValueError, IndexError, OverflowError):
            return None

    @staticmethod
    def _received_timestamp(value: str) -> str:
        """
        Date part of a Received header: what follows the last ";" that is not
        inside a comment "(...)" (which may nest) or a quoted string, e.g.
        "...; Wed, 21 Oct 2026 12:37:09 +0000 (UTC; relay clock)".
        """
        depth, quoted, escaped, cut = 0, False, False, -1
        for i, ch in enumerate(value):
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif quoted:
                quoted = ch != '"'
            elif ch == '"' and depth == 0:
                quoted = True
            elif ch == "(":
                depth += 1
            elif ch == ")" and depth:
                depth -= 1
            elif ch == ";" and depth == 0:
                cut = i
        return value[cut + 1:] if cut >= 0 else ""

    def _received_date(self, parsed: Message):
        """
        Time at which our own mail server received the message: the date of the
        topmost ``Received`` header (the one prepended by the last hop, i.e. us).
        It survives IMAP re-uploads, unlike INTERNALDATE.

        Only that header is trusted: older hops are written by whoever sent the
        message and can be forged, so if ours is unusable there is no receipt
        time rather than an older hop's.
        """
        received = parsed.get_all("Received") or []
        if not received:
            return None
        stamp = self._parse_header_date(self._received_timestamp(str(received[0])))
        if stamp is None or stamp.tzinfo is None:
            return None
        return stamp

    def get_date(self, message: Messages):
        """
        Timezone-correct send date of an inbound message.

        imbox's ``parsed_date`` drops the Date header's offset and reads the
        wall-clock time in the container's local zone, so a mail sent at
        12:37 -0300 was stored as 12:37 UTC (3h early). Instead:

        - Date with an offset -> that instant, unless it is later than our own
          receipt (impossible; misconfigured sender), then the receipt time.
        - Date without a usable offset -> our receipt time, else assume UTC
          (what RFC 5322 says about ``-0000``).
        - Missing/invalid Date -> our receipt time, else None.

        The result is always aware (UTC), so it does not depend on the
        container's zone nor on settings.TIME_ZONE.
        """
        parsed = self.map_raw_email(getattr(message, "raw_email", "") or "")
        sent = self._parse_header_date(parsed.get("Date"))
        received = self._received_date(parsed)

        if sent is not None and sent.tzinfo is None:
            sent = None if received is not None else sent.replace(tzinfo=dt_timezone.utc)
        if sent is None:
            sent = received
        elif received is not None:
            try:
                if sent > received + self.DATE_FUTURE_TOLERANCE:
                    sent = received
            except OverflowError:
                pass  # receipt at the end of the datetime range: Date can't be later
        if sent is None:
            return None

        try:
            sent = sent.astimezone(dt_timezone.utc)
        except (OverflowError, ValueError):
            return None
        if not settings.USE_TZ:
            return dj_timezone.make_naive(sent)
        return sent

    def get_message_id(self, message: Messages):
        """
        Return the Message-ID of the message.

        Some malformed messages carry no Message-ID header (imbox then omits the
        attribute, which used to raise ``AttributeError`` and stall ingestion).
        In that case derive a deterministic id from the raw content, so the
        record is still unique and re-ingestion/backfill can de-duplicate it.
        """
        message_id = getattr(message, "message_id", None) if message else None
        if message_id:
            return self._bound_id(message_id)
        # Hash the raw payload faithfully (no lossy decode): two id-less messages
        # that differ only by an undecodable byte must not collide in dedup.
        raw = getattr(message, "raw_email", b"") if message else b""
        raw_bytes = raw.encode("utf-8", "surrogatepass") if isinstance(raw, str) else (raw or b"")
        digest = hashlib.sha256(raw_bytes).hexdigest()
        return "<%s@no-message-id.ngen>" % digest

    def get_references_field(self, message: Messages):
        """
        Get references field from email
        """
        return self.get_custom_email_field(message, "References").split()

    def get_custom_email_field(self, message: Messages, field: str):
        """
        Get custom field from email
        """
        raw = getattr(message, "raw_email", "") or ""
        return self.map_raw_email(raw).get(field, "")

    def map_raw_email(self, raw_email: str) -> Message:
        """
        Map raw email to Message model from python email library
        """
        return email.message_from_string(raw_email)
