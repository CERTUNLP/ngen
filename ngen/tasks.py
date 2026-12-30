# pylint: disable=broad-exception-caught

import logging
import traceback
from os import path
from celery import shared_task
from django_celery_beat.models import PeriodicTask
from django.db import DatabaseError, connection, transaction
from django.db.models import F, Min, DateTimeField, ExpressionWrapper, DurationField
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext_lazy
from django.core.mail import EmailMultiAlternatives
from django.core.mail.backends.smtp import EmailBackend
from constance import config

from ngen.mailer.email_client import EmailClient
import ngen.models
from ngen import cortex
from ngen import kintun
from ngen.models.announcement import Communication
from ngen.services.contact_lookup import ContactLookupService

logger = logging.getLogger(__name__)

# Postgres advisory-lock key that serialises retrieve_emails against itself.
# The task is beat-scheduled every 60s; without this, a run that outlasts its
# interval (or a second worker) could fetch the same still-UNSEEN messages and
# both insert them (message_id has no DB uniqueness constraint).
RETRIEVE_EMAILS_LOCK_KEY = 0x6E67656E01  # "ngen" + 01


def _try_advisory_lock(key: int) -> bool:
    """Acquire a session-level Postgres advisory lock without blocking."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [key])
        return bool(cursor.fetchone()[0])


def _advisory_unlock(key: int) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(%s)", [key])


# Longest note recorded per bounce on the returned message (see
# _prepare_bounce_notes), how many bounce notes one message keeps and how many
# pending notes one run writes (see _record_bounce_errors).
BOUNCE_NOTE_MAX = 1000
BOUNCE_NOTES_PER_MESSAGE = 20
BOUNCE_NOTES_PER_RUN = 200
BOUNCE_NOTE_PREFIX = "Bounce "


def _error_summary(exc):
    """
    Kind and message of an error on one bounded line, for a log record. Only
    the first line of the message: a database error goes on with DETAIL and
    CONTEXT lines, which may quote the row (the mail) it failed on.
    """
    try:
        lines = str(exc).strip().splitlines()
        message = " ".join(lines[0].split())[:300] if lines else ""
    except Exception:
        message = ""
    return "%s: %s" % (type(exc).__name__, message) if message else type(exc).__name__


def _addresses(people):
    return {(p.get("email") or "").strip().lower() for p in people or [] if isinstance(p, dict)}


def _bounced_originals(message_ids):
    """
    The stored message each of these Message-IDs names, as ``{message_id:
    EmailMessage}``. message_id is not unique (before inbound de-duplication, a
    message ngen sent could be stored again when it came back through the
    alias): prefer the copy ngen sent, else the first one stored.
    """
    sender = (config.EMAIL_SENDER or "").strip().lower()
    originals = {}
    message_ids = set(message_ids)
    if not message_ids:
        return {}
    for o in (
        ngen.models.EmailMessage.objects.filter(message_id__in=message_ids)
        .defer("body", "body_html")
        .order_by("created", "id")
    ):
        kept = originals.get(o.message_id)
        if kept is None or (sender not in _addresses(kept.senders) and sender in _addresses(o.senders)):
            originals[o.message_id] = o
    return originals


def _thread_bounces(messages):
    """
    Put each delivery status notification (bounce) in the thread of the message
    it reports on, so it shows up in that case's conversation instead of as a
    detached thread. ``EmailClient.map_email`` leaves the returned message's id
    in ``_bounced_message_id``; a bounce whose original is not stored is left
    as it is (the original must already be stored: it is one we sent).

    Returns ``[(original, bounce), ...]`` for the bounces that were threaded.
    """
    bounces = [m for m in messages if getattr(m, "_bounced_message_id", None)]
    if not bounces:
        return []
    originals = _bounced_originals(m._bounced_message_id for m in bounces)
    threaded = []
    for bounce in bounces:
        original = originals.get(bounce._bounced_message_id)
        if original is None:
            logger.info(
                "retrieve_emails: bounce %s reports on unknown message %s, left unthreaded",
                bounce.message_id,
                bounce._bounced_message_id,
            )
            continue
        # Same shape as a reply built by EmailHandler.send_email: References[0]
        # stays the case root, so answers to the bounce remain in the case too.
        references = list(original.references or [])
        if not references or references[0] != original.root_message_id:
            references.insert(0, original.root_message_id)
        if original.message_id not in references:
            references.append(original.message_id)
        bounce.root_message_id = original.root_message_id
        bounce.parent_message_id = original.message_id
        bounce.references = references
        threaded.append((original, bounce))
        logger.info(
            "retrieve_emails: bounce %s threaded under message id=%s (root %s)",
            bounce.message_id,
            original.id,
            original.root_message_id,
        )
    return threaded


def _prepare_bounce_notes(threaded):
    """
    Work out, for each threaded bounce, the line to note on the message it
    reports on: which recipients failed and why. The line is left on the bounce
    (``pending_bounce_note``) so that it is stored with it, and
    ``_record_bounce_errors`` moves it to the original afterwards.

    Anyone can send a message that looks like a bounce, so only failures that
    make sense are noted: the returned message must be one ngen sent
    (EMAIL_SENDER) and each failed recipient one it was sent to (To or Bcc).
    The bounce itself stays in the thread either way, like any other inbound
    reply. Each line is bounded.
    """
    sender = (config.EMAIL_SENDER or "").strip().lower()
    if not sender:
        return
    for original, bounce in threaded:
        if sender not in _addresses(original.senders):
            continue
        sent_to = _addresses(original.recipients) | _addresses(original.bcc_recipients)
        failures = []
        for f in getattr(bounce, "_bounce_failures", None) or []:
            final, used = f["recipient"], f.get("original_recipient") or f["recipient"]
            if used.lower() in sent_to:
                who = used if final.lower() == used.lower() else "%s (-> %s)" % (used, final)
            elif final.lower() in sent_to:
                who = final
            else:
                continue
            failures.append("%s: %s" % (who, f["detail"]) if f["detail"] else who)
        if failures:
            bounce.pending_bounce_note = (
                BOUNCE_NOTE_PREFIX + "%s: %s" % (bounce.message_id, "; ".join(failures))
            )[:BOUNCE_NOTE_MAX]


def _record_bounce_errors():
    """
    Note on each bounced message which recipients failed and why (shown in the
    email queue), without changing its status: the message did leave ngen, and
    resending it unchanged would most likely bounce again.

    The notes are read from the stored bounces (``pending_bounce_note``, see
    ``_prepare_bounce_notes``), not from the messages just fetched: the bounce
    is marked read and never fetched again, so a note that could not be written
    (e.g. a database error) stays on its bounce and is written by a later run.
    The note is appended and the bounce cleared in one transaction, and a note
    the original already carries is not appended again, so it is written once.

    One line per bounce, appended: a message to several recipients may come
    back in several bounces (one per remote server), and none of them must
    hide the others. The number of lines per message is bounded.
    The append is done under a row lock on a fresh copy, so a value written
    meanwhile is kept. (async_send_email does not take that lock: a send that
    is retried after its bounce arrived may still clear the note.)

    Never raises, whatever fails (it runs when the task is already ending): a
    note left pending is retried by the next run, and by every run after it
    for as long as it fails (there is no limit). Each failed attempt is logged
    as a warning.
    """
    EmailMessage = ngen.models.EmailMessage
    try:
        pending = list(
            EmailMessage.objects.filter(pending_bounce_note__isnull=False)
            .only("id", "message_id", "parent_message_id", "pending_bounce_note")
            .order_by("id")[:BOUNCE_NOTES_PER_RUN]
        )
        originals = _bounced_originals(b.parent_message_id for b in pending)
    except Exception as exc:
        logger.warning(
            "retrieve_emails: could not read the pending bounce notes, will retry on the next run: %s",
            _error_summary(exc),
        )
        return
    for bounce in pending:
        original = originals.get(bounce.parent_message_id)
        try:
            with transaction.atomic():
                # Clearing the bounce and appending its note commit together.
                # (The filter also keeps a note from being written twice, were
                # two runs ever to work on the same bounce.)
                if not EmailMessage.objects.filter(
                    pk=bounce.pk, pending_bounce_note__isnull=False
                ).update(pending_bounce_note=None):
                    continue
                current = (
                    EmailMessage.objects.select_for_update().filter(pk=original.pk).first()
                    if original is not None
                    else None
                )
                if current is None:
                    logger.warning(
                        "retrieve_emails: the message bounce %s reports on is gone, note dropped",
                        bounce.message_id,
                    )
                    continue
                lines = (current.last_error or "").split("\n")
                if bounce.pending_bounce_note in lines:
                    # Already there: the pending note was written back by a
                    # save of a stale copy of the bounce.
                    continue
                if sum(1 for line in lines if line.startswith(BOUNCE_NOTE_PREFIX)) >= BOUNCE_NOTES_PER_MESSAGE:
                    logger.info(
                        "retrieve_emails: message id=%s already has %s bounce notes, skipping %s",
                        current.id,
                        BOUNCE_NOTES_PER_MESSAGE,
                        bounce.message_id,
                    )
                    continue
                current.last_error = "\n".join(
                    filter(None, [current.last_error, bounce.pending_bounce_note])
                )
                current.save(update_fields=["last_error"])
        except Exception as exc:
            # A warning on every failed attempt: the note is retried on every
            # run, with no limit, and this is what tells that it is not
            # getting written. Ids and cause only, nothing of the mail itself.
            logger.warning(
                "retrieve_emails: could not record bounce id=%s (%r) on message id=%s, "
                "will retry on the next run: %s",
                bounce.pk,
                bounce.message_id,
                original.id if original is not None else None,
                _error_summary(exc),
            )


def _store_inbound_emails(messages):
    """
    Insert mapped inbound messages. Normally a single bulk_create; if the
    database rejects the batch, fall back to one insert per message so a single
    bad row cannot block the rest (the batch is marked read afterwards). A row
    that still fails is replaced by a minimal, viewable error record. If even
    that record cannot be stored (e.g. the database is down) the error is
    re-raised, so the batch is NOT marked read and is retried next run (rows
    stored so far are skipped then by de-duplication).
    """
    EmailMessage = ngen.models.EmailMessage
    try:
        with transaction.atomic():
            return EmailMessage.objects.bulk_create(messages)
    except DatabaseError:
        logger.exception("retrieve_emails: bulk insert failed, storing one by one")

    created = []
    for message in messages:
        try:
            with transaction.atomic():
                message.save(force_insert=True)
            created.append(message)
            continue
        except DatabaseError as exc:
            logger.exception(
                "retrieve_emails: could not store message_id=%r", message.message_id
            )
            error = exc
        # Keep the thread anchors: replies to this record build their References
        # from it (EmailHandler.send_email), so References[0] must stay the case
        # root or later answers would fall out of the case conversation.
        references = [message.root_message_id]
        if message.parent_message_id and message.parent_message_id not in references:
            references.append(message.parent_message_id)
        placeholder = EmailMessage(
            root_message_id=message.root_message_id,
            parent_message_id=message.parent_message_id,
            references=references,
            message_id=message.message_id,
            senders=[],
            recipients=[],
            date=message.date,
            subject="[ngen] mensaje entrante no legible",
            body=(
                "[ngen] No se pudo guardar este mensaje entrante; se conserva "
                "este registro para no perder la traza."
            ),
            status=EmailMessage.Status.SENT,
            is_bounce=getattr(message, "is_bounce", False),
            pending_bounce_note=getattr(message, "pending_bounce_note", None),
            last_error=str(error).replace("\x00", "�")[:2000],
        )
        try:
            with transaction.atomic():
                placeholder.save(force_insert=True)
        except DatabaseError:
            logger.exception(
                "retrieve_emails: could not store error record for message_id=%r; "
                "leaving the batch unread for retry",
                message.message_id,
            )
            raise
        created.append(placeholder)
    return created


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def attend_cases():
    cases = ngen.models.Case.objects.annotate(
        deadline=ExpressionWrapper(
            F("created") + F("priority__attend_time"), output_field=DateTimeField()
        )
    ).filter(
        attend_date__isnull=True,
        solve_date__isnull=True,
        deadline__lte=timezone.now(),
        lifecycle__in=["auto", "auto_open"],
    )
    cases.update(attend_date=timezone.now())
    for case in cases:
        case.communicate_open()


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def solve_cases():
    cases = ngen.models.Case.objects.annotate(
        deadline=ExpressionWrapper(
            F("attend_date") + F("priority__solve_time"), output_field=DateTimeField()
        )
    ).filter(
        attend_date__isnull=False,
        solve_date__isnull=True,
        deadline__lte=timezone.now(),
        lifecycle__in=["auto", "auto_close"],
    )
    cases.update(solve_date=timezone.now())
    for case in cases:
        case.communicate_close()


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def case_renotification():
    cases = (
        ngen.models.Case.objects.annotate(
            deadline=ExpressionWrapper(
                F("priority__solve_time")
                * (F("notification_count") / F("priority__notification_amount")),
                output_field=DurationField(),
            )
        )
        .annotate(
            renotification=ExpressionWrapper(
                F("attend_date") + F("deadline"), output_field=DateTimeField()
            )
        )
        .filter(
            attend_date__isnull=False,
            solve_date__isnull=True,
            renotification__lte=timezone.now(),
            notification_count__gte=1,
        )
    )
    cases.update(notification_count=F("notification_count") + 1)
    for case in cases:
        case.communicate(
            gettext_lazy("Renotification: New Case"), "reports/case_report.html"
        )


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def contact_summary(
    contact_ids=[], contact_usernames=[], tlp=None, days=None, contact_type="email",
    priorities=None,
):
    """
    Send summary of open cases to all network admins or specific contacts.

    :param list contact_ids: List of contact IDs to send the summary to. If empty, send to all contacts.
    :param list contact_usernames: List of contact usernames to send the summary to. If empty, send to all contacts.
    :param str tlp: TLP (Traffic Light Protocol) level for the summary, defaults to config.SUMMARY_TLP.
    :param int days: Number of days to look back for closed cases, default is the period of the periodic task if exists or 14 days if not exists.
    :param str contact_type: Type of contact to filter by, defaults to "email".
    :param list priorities: List of priority slugs to filter cases by. If empty or None, all priorities are included.
    """
    if contact_ids or contact_usernames:
        contacts = ngen.models.Contact.objects.filter(
            id__in=contact_ids, type=contact_type
        ) | ngen.models.Contact.objects.filter(
            username__in=contact_usernames, type=contact_type
        )
    else:
        contacts = ngen.models.Contact.objects.filter(type=contact_type)

    tlp = tlp.lower() if tlp else config.SUMMARY_TLP.lower()
    tlp_obj = ngen.models.Tlp.objects.get(slug=tlp) if tlp and tlp != "none" else None

    # Get the interval for the periodic task
    if days is not None:
        timedeltavalue = timezone.timedelta(days=days)
    else:
        task = PeriodicTask.objects.filter(task="ngen.tasks.contact_summary").first()
        if task and task.interval:
            interval = task.interval
            period = interval.period  # 'seconds', 'minutes', 'hours', 'days', 'weeks'
            every = interval.every

            # Create a timedelta object based on the interval
            timedelta_kwargs = {period: every}
            timedeltavalue = timezone.timedelta(**timedelta_kwargs)
        else:
            default_value = 14
            timedeltavalue = timezone.timedelta(days=default_value)
            logger.warning(
                f"No interval found for the periodic task 'ngen.tasks.contact_summary'. Using default value: {default_value} days."
            )

    total_contacts = contacts.count()
    sent_count = 0
    skipped_count = 0
    error_count = 0
    logger.info(
        "contact_summary: processing %s contacts, days=%s, tlp=%s",
        total_contacts,
        int(timedeltavalue.total_seconds() / 86400),
        tlp_obj.name.upper() if tlp_obj else "none",
    )

    for contact in contacts:
        try:
            # Get all open cases for the contact
            open_cases = (
                ngen.models.Case.objects.filter(
                    state__attended=True, events__network__contacts=contact
                )
                .prefetch_related("events")
                .annotate(
                    min_domain=Min("events__domain"),
                    min_cidr=Min("events__cidr"),
                )
                .order_by(
                    "priority__severity",
                    F("min_domain").asc(nulls_last=True),
                    F("min_cidr").asc(nulls_last=True),
                )
                .distinct()
            )
            if priorities:
                open_cases = open_cases.filter(priority__slug__in=priorities)
            list_open_cases = [
                {"case": case, "events": case.events.filter(network__contacts=contact)}
                for case in open_cases
            ]

            # Get all closed cases for the contact of last week
            closed_cases = (
                ngen.models.Case.objects.filter(
                    state__solved=True,
                    events__network__contacts=contact,
                    solve_date__gte=timezone.now() - timedeltavalue,
                )
                .prefetch_related("events")
                .annotate(
                    min_domain=Min("events__domain"),
                    min_cidr=Min("events__cidr"),
                )
                .order_by(
                    "priority__severity",
                    F("min_domain").asc(nulls_last=True),
                    F("min_cidr").asc(nulls_last=True),
                )
                .distinct()
            )
            if priorities:
                closed_cases = closed_cases.filter(priority__slug__in=priorities)

            list_closed_cases = [
                {"case": case, "events": case.events.filter(network__contacts=contact)}
                for case in closed_cases
            ]

            if open_cases or closed_cases:
                logger.info(
                    "contact_summary: sending to %s open=%s closed=%s",
                    contact.username,
                    len(list_open_cases),
                    len(list_closed_cases),
                )
                Communication.communicate_contact_summary(
                    contact,
                    list_open_cases,
                    list_closed_cases,
                    tlp_obj,
                    days=int(timedeltavalue.total_seconds() / 86400),
                    priorities=priorities,
                )
                sent_count += 1
            else:
                skipped_count += 1
        except Exception:
            logger.exception("contact_summary: failed for %s", contact.username)
            error_count += 1

    logger.info(
        "contact_summary: done. sent=%s skipped=%s errors=%s total=%s",
        sent_count,
        skipped_count,
        error_count,
        total_contacts,
    )


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def create_cases_for_matching_events(template_id):
    template = ngen.models.CaseTemplate.objects.get(pk=template_id)
    template.create_cases_for_matching_events()


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def enrich_artifact(artifact_id):
    api = cortex.api_user
    if not api:
        return "Cortex down"
    artifact = ngen.models.Artifact.objects.get(pk=artifact_id)
    logger.warning("Enrichment for {}".format(artifact))
    if artifact.type in config.ALLOWED_ARTIFACTS_TYPES.split(","):
        jobs = []
        artifact.enrichments.all().delete()
        analyzers = api.analyzers.get_by_type(artifact.type)
        for analyzer in analyzers:
            jobs.append(
                api.analyzers.run_by_id(
                    analyzer.id, {"data": artifact.value, "dataType": artifact.type}
                )
            )

        while jobs:
            for job in jobs:
                report = api.jobs.get_report(job.id)
                save_if_fail = (
                    report.status == "Failure"
                    and config.ARTIFACT_SAVE_ENRICHMENT_FAILURE
                )
                if report.status == "Success" or save_if_fail:
                    ngen.models.ArtifactEnrichment.objects.create(
                        artifact=artifact,
                        name=report.workerName,
                        raw=report.report,
                        success=report.report.get("success"),
                    )
                    if config.ARTIFACT_RECURSIVE_ENRICHMENT:
                        allowed_types = config.ALLOWED_ARTIFACTS_TYPES or ""
                        for job_artifact in api.jobs.get_artifacts(job.id):
                            if job_artifact.dataType in allowed_types.split(","):
                                new_artifact, created = (
                                    ngen.models.Artifact.objects.get_or_create(
                                        value=job_artifact.data,
                                        defaults={"type": job_artifact.dataType},
                                    )
                                )
                                for relation in artifact.artifact_relation.all():
                                    ngen.models.ArtifactRelation.objects.get_or_create(
                                        artifact=new_artifact,
                                        content_type=relation.content_type,
                                        object_id=relation.object_id,
                                    )
                                if not created:
                                    new_artifact.enrich()
                    jobs.remove(job)


@shared_task(bind=True)
def whois_lookup(self, ip_or_domain, scope=None):
    """
    Tarea de Celery para hacer una búsqueda WHOIS.
    """
    whois_data = ContactLookupService.get_contact_info_external(
        ip_or_domain, scope=scope
    )
    try:
        return whois_data
    except Exception as e:
        logger.error(f"Error in whois_lookup task: {e}")
        return {"error": "An error occurred while processing the WHOIS data."}


@shared_task(bind=True)
def internal_address_info(
    self,
    ip_or_domain,
    with_contacts=False,
    with_events=False,
    with_networks=False,
    with_entity=False,
):
    """
    Tarea para obtener información de una dirección desde Ngen.
    """
    try:
        internal_address_info = ContactLookupService.get_address_info(
            ip_or_domain,
            with_contacts=with_contacts,
            with_events=with_events,
            with_networks=with_networks,
            with_entity=with_entity,
        )
        return internal_address_info
    except Exception as e:
        logger.error(f"Error in internal_address_info task: {e}")
        return {
            "error": "An error occurred while processing the internal address information."
        }


@shared_task(store_errors_even_if_ignored=True)
def export_events_for_email_task(email, days=14):
    """
    Tarea de Celery para exportar eventos en un zip y enviarlos a correo electrónico.
    """
    try:
        contact = ngen.models.Contact.objects.filter(username=email).first()
        if not contact:
            raise ValueError(f"Contact with email {email} not found")

        cases = ngen.models.Case.objects.filter(
            events__network__contacts=contact, state__solved=False
        ).distinct()

        timedeltavalue = timezone.timedelta(days=days)

        # Open cases
        open_cases = (
            ngen.models.Case.objects.filter(
                state__attended=True, events__network__contacts=contact
            )
            .annotate(
                min_domain=Min("events__domain"),
                min_cidr=Min("events__cidr"),
            )
            .order_by(
                "priority__severity",
                F("min_domain").asc(nulls_last=True),
                F("min_cidr").asc(nulls_last=True),
            )
            .distinct()
        )

        list_open_cases = [
            {"case": case, "events": case.events.filter(network__contacts=contact)}
            for case in open_cases
        ]

        # Events export
        events_to_export = ngen.models.Event.objects.filter(
            network__contacts=contact, case__in=cases
        ).distinct()
        exported_data = ngen.models.Event.export_events_to_zip(events_to_export)

        # Closed cases
        closed_cases = (
            ngen.models.Case.objects.filter(
                state__solved=True,
                events__network__contacts=contact,
                solve_date__gte=timezone.now() - timedeltavalue,
            )
            .annotate(
                min_domain=Min("events__domain"),
                min_cidr=Min("events__cidr"),
            )
            .order_by(
                "priority__severity",
                F("min_domain").asc(nulls_last=True),
                F("min_cidr").asc(nulls_last=True),
            )
            .distinct()
        )

        list_closed_cases = [
            {"case": case, "events": case.events.filter(network__contacts=contact)}
            for case in closed_cases
        ]

        # TLP
        tlp = config.SUMMARY_TLP.lower()
        tlp_obj = (
            ngen.models.Tlp.objects.get(slug=tlp) if tlp and tlp != "none" else None
        )

        logger.info(f"Task - Sending email to {email}, file: {exported_data}")
        with open(exported_data, "rb") as f:
            Communication.communicate_contact_summary_export(
                contact,
                list_open_cases,
                list_closed_cases,
                tlp_obj,
                days=int(timedeltavalue.total_seconds() / 86400),
                attachments=[{"name": exported_data.name, "file": f}],
            )

        return {"status": "success", "message": f"Cases exported and sent to {email}"}

    except Exception:
        logger.exception("export_events_for_email_task: failed for %s", email)
        return {"status": "error", "message": f"Task failed for {email}"}


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def retest_event_kintun(event_id, analyzer_mapping_id=None):
    """
    Tarea de Celery para retestear un evento usando el adaptador del analizador configurado.
    """
    event_analysis = None
    try:
        event = ngen.models.Event.objects.get(pk=event_id)
        if analyzer_mapping_id:
            analyzer_mapping = (
                ngen.models.AnalyzerMapping.objects.filter(
                    pk=analyzer_mapping_id,
                    mapping_from=event.taxonomy,
                )
                .select_related("analyzer")
                .first()
            )
        else:
            analyzer_mapping = (
                ngen.models.AnalyzerMapping.objects.filter(mapping_from=event.taxonomy)
                .select_related("analyzer")
                .first()
            )

        if not analyzer_mapping:
            return {"error": "No analyzer mapping found for this taxonomy"}

        if not analyzer_mapping.analyzer:
            return {"error": "AnalyzerMapping has no analyzer assigned"}

        analyzer = analyzer_mapping.analyzer
        if not analyzer.enabled:
            return {"error": f"Analyzer '{analyzer.name}' is disabled"}

        event_analysis = ngen.models.EventAnalysis.objects.create(
            date=timezone.now(),
            analyzer_type=analyzer.name,
            vulnerable=False,
            result="in_progress",
            target=event.address_value,
            scan_type="in_progress",
            analyzer_url="in_progress",
            event=event,
        )

        adapter = analyzer.get_adapter()
        result = adapter.run_on_event(event, analyzer_mapping.mapping_to)

        if "error" in result:
            event_analysis.result = result["error"]
            event_analysis.save()
            return result

        event_analysis.vulnerable = result.get("vulnerable", False)
        event_analysis.result = result.get("evidence", "")
        event_analysis.scan_type = result.get("vuln_type", "")
        event_analysis.analyzer_url = result.get("url", "")

        event_analysis.save()

        return result
    except Exception as e:
        logger.exception(f"Error in retest_event_kintun: {str(e)}")
        if event_analysis:
            try:
                event_analysis.delete()
            except Exception as delete_error:
                logger.exception(f"Deletion error: {str(delete_error)}")
        return {"error": "An error occurred while processing the event."}


@shared_task(bind=True, max_retries=5)
def async_send_email(self, email_message_id: int):
    """
    Task to send an email asynchronously.

    :param int email_message_id: Email message id to send
    """
    if not email_message_id:
        logger.error("async_send_email: no email_message_id provided")
        return {"status": "error", "message": "Email message id not provided"}

    logger.info(
        "async_send_email: task started for id=%s (retry %s/%s)",
        email_message_id,
        self.request.retries,
        self.max_retries,
    )

    email_message = None
    try:
        email_message = ngen.models.EmailMessage.objects.get(id=email_message_id)
    except ngen.models.EmailMessage.DoesNotExist as e:
        if self.request.retries >= self.max_retries:
            logger.exception(
                "async_send_email: id=%s not found after %s retries",
                email_message_id,
                self.max_retries,
            )
            return {"status": "error", "message": f"Email {email_message_id} not found"}

        exponential_backoff = (self.request.retries + 1) ** 2
        logger.warning(
            "async_send_email: id=%s not found (DB not yet committed?), retrying in %ss (attempt %s/%s)",
            email_message_id,
            exponential_backoff,
            self.request.retries + 1,
            self.max_retries,
        )
        self.retry(exc=e, countdown=exponential_backoff)

    logger.info(
        "async_send_email: id=%s subject='%s' to=%s bcc=%s attachments=%s",
        email_message.id,
        email_message.subject,
        [r["email"] for r in email_message.recipients],
        [r["email"] for r in email_message.bcc_recipients],
        len(email_message.attachments),
    )

    if email_message.status in (
        ngen.models.EmailMessage.Status.CANCELLED,
        ngen.models.EmailMessage.Status.SENT,
    ):
        logger.info(
            "async_send_email: id=%s skipped (status=%s)",
            email_message_id,
            email_message.status,
        )
        return {"status": "skipped", "message": f"Email {email_message_id} was {email_message.status}"}

    mail_conf = {
        "host": config.EMAIL_HOST,
        "port": config.EMAIL_PORT or 587,
        "use_tls": config.EMAIL_USE_TLS,
        "use_ssl": config.EMAIL_USE_SSL,
        "timeout": config.EMAIL_TIMEOUT or 120,
        "fail_silently": False,
    }

    if config.EMAIL_USERNAME and config.EMAIL_PASSWORD:
        mail_conf["username"] = config.EMAIL_USERNAME
        mail_conf["password"] = config.EMAIL_PASSWORD
        logger.debug(
            "async_send_email: id=%s using SMTP auth with username='%s'",
            email_message_id,
            config.EMAIL_USERNAME,
        )
    else:
        logger.debug(
            "async_send_email: id=%s no SMTP auth configured", email_message_id
        )

    logger.debug(
        "async_send_email: id=%s connecting to %s:%s (tls=%s, ssl=%s, timeout=%s)",
        email_message_id,
        mail_conf["host"],
        mail_conf["port"],
        mail_conf["use_tls"],
        mail_conf["use_ssl"],
        mail_conf["timeout"],
    )

    try:
        email_connection = EmailBackend(**mail_conf)

        headers = {
            "Message-ID": email_message.message_id,
        }

        if email_message.parent_message_id:
            headers["References"] = " ".join(email_message.references)
            headers["In-Reply-To"] = email_message.parent_message_id

        email = EmailMultiAlternatives(
            subject=email_message.subject,
            body=email_message.body,
            from_email=email_message.senders[0]["email"],
            to=[recipient["email"] for recipient in email_message.recipients],
            bcc=[recipient["email"] for recipient in email_message.bcc_recipients],
            connection=email_connection,
        )

        if email_message.body_html:
            email.attach_alternative(email_message.body_html, "text/html")

        email.extra_headers = headers

        for attachment in email_message.attachments:
            with open(path.join(settings.MEDIA_ROOT, attachment["file"]), "rb") as file:
                email.attach(attachment["name"], file.read())

        message_bytes = email.message().as_bytes()
        email_size = len(message_bytes)
        email_message.size = email_size

        logger.info(
            "async_send_email: id=%s sending via SMTP... (size=%s bytes, %.1f KB, timeout=%ss)",
            email_message_id,
            email_size,
            email_size / 1024,
            mail_conf["timeout"],
        )
        email.send(fail_silently=False)

        email_message.status = ngen.models.EmailMessage.Status.SENT
        email_message.last_error = None
        email_message.date = timezone.now()
        logger.info(
            "async_send_email: id=%s SENT successfully subject='%s' to=%s (size=%s bytes, retries=%s)",
            email_message_id,
            email_message.subject,
            [r["email"] for r in email_message.recipients],
            email_size,
            email_message.retry_count,
        )
        return {"status": "success", "message": f"Email {email_message_id} sent"}
    except Exception as e:
        email_message.last_error = traceback.format_exc()[:2000]
        email_message.retry_count = self.request.retries + 1
        email_message.save(update_fields=["last_error", "retry_count"])
        email_message.refresh_from_db()

        if email_message.status == ngen.models.EmailMessage.Status.CANCELLED:
            logger.info(
                "async_send_email: id=%s cancelled by user, skipping", email_message_id
            )
            return {"status": "skipped", "message": f"Email {email_message_id} was cancelled"}

        logger.exception(
            "async_send_email: id=%s FAILED subject='%s' to=%s size=%s bytes timeout=%ss retries=%s/%s error=%s",
            email_message_id,
            email_message.subject,
            (
                [r["email"] for r in email_message.recipients]
                if email_message.recipients
                else []
            ),
            getattr(email_message, 'size', '?'),
            mail_conf["timeout"],
            email_message.retry_count,
            self.max_retries,
            e,
        )
        if self.request.retries >= self.max_retries:
            email_message.status = ngen.models.EmailMessage.Status.FAILED
            return {
                "status": "error",
                "message": f"Email {email_message_id} failed after {self.max_retries} retries",
            }
        email_message.status = ngen.models.EmailMessage.Status.RETRYING
        exponential_backoff = (self.request.retries + 1) ** 2
        self.retry(exc=e, countdown=exponential_backoff)
    finally:
        if email_message is not None:
            email_message.save()
            logger.debug(
                "async_send_email: id=%s saved status=%s retry_count=%s",
                email_message_id,
                email_message.status,
                email_message.retry_count,
            )


@shared_task
def retrieve_emails():
    """
    Task to retrieve unread imbox emails.
    Unread emails are stored and marked as read.
    """
    host = config.EMAIL_HOST
    username = config.EMAIL_USERNAME
    password = config.EMAIL_PASSWORD
    imap_port = config.EMAIL_IMAP_PORT
    imap_ssl = config.EMAIL_IMAP_USE_SSL

    if not host or not username or not password:
        deactivated = ""
        task = PeriodicTask.objects.filter(name="retrieve_emails").first()
        if task:
            task.enabled = False
            task.save()
            deactivated = "Task deactivated. "
        msg = f"{deactivated}Email configuration not set."
        logger.error(msg)
        return {
            "status": "error",
            "message": msg,
        }

    # Serialise against overlapping runs so the same still-UNSEEN batch is not
    # fetched and inserted twice. If another run holds the lock, skip quietly;
    # the next beat tick will pick the mailbox up.
    if not _try_advisory_lock(RETRIEVE_EMAILS_LOCK_KEY):
        logger.info("retrieve_emails: another run is in progress, skipping")
        return {
            "status": "skipped",
            "message": "retrieve_emails already running",
        }

    logger.info(
        "retrieve_emails: connecting to %s:%s (ssl=%s, timeout=%ss, username=%s)",
        host,
        imap_port,
        imap_ssl,
        config.EMAIL_IMAP_TIMEOUT,
        username,
    )

    email_client = None
    try:
        email_client = EmailClient(
            host=host,
            username=username,
            password=password,
            port=imap_port,
            ssl=imap_ssl,
            timeout=config.EMAIL_IMAP_TIMEOUT,
        )
        unread_emails = email_client.fetch_unread_emails()
        logger.info("retrieve_emails: fetched %s unread emails", len(unread_emails))

        if unread_emails:
            mapped = email_client.map_emails(unread_emails)

            # De-duplicate by Message-ID against what is already stored (and
            # within this same batch). Messages the app itself sent are recorded
            # at send time, so their notifications coming back through the
            # incidentes@ alias are recognised here and not duplicated — without
            # filtering by sender, so team (@cert) replies and external replies
            # are both ingested and shown in the case conversation.
            incoming_ids = [m.message_id for m in mapped if m.message_id]
            existing_ids = set(
                ngen.models.EmailMessage.objects.filter(
                    message_id__in=incoming_ids
                ).values_list("message_id", flat=True)
            )

            to_create = []
            seen_ids = set()
            duplicates = 0
            for message in mapped:
                mid = message.message_id
                if mid and (mid in existing_ids or mid in seen_ids):
                    duplicates += 1
                    continue
                if mid:
                    seen_ids.add(mid)
                # Write attachments only now, for a record we are actually going
                # to keep, so a discarded duplicate can never overwrite a
                # retained message's files.
                email_client.persist_attachments(message)
                to_create.append(message)

            threaded_bounces = _thread_bounces(to_create)
            _prepare_bounce_notes(threaded_bounces)
            created_messages = _store_inbound_emails(to_create)
            logger.info(
                "retrieve_emails: fetched=%s stored=%s duplicates=%s bounces_threaded=%s subjects=%s",
                len(unread_emails),
                len(created_messages),
                duplicates,
                len(threaded_bounces),
                [m.subject for m in created_messages],
            )

            # Every fetched message has now been handled (stored, de-duplicated
            # or kept as an error record), so mark them all read. This is what
            # prevents a single unparseable message from being re-fetched every
            # run and stalling ingestion.
            email_client.mark_emails_as_read(unread_emails)
            logger.debug(
                "retrieve_emails: marked %s emails as read", len(unread_emails)
            )

        return {
            "status": "success",
            "message": f"{len(unread_emails)} new email/s stored",
        }

    except ConnectionRefusedError:
        msg = f"Connection refused to {host}:{imap_port}"
        logger.error(msg)
        return {
            "status": "error",
            "message": msg,
        }

    except TimeoutError:
        msg = f"Connection timed out to {host}:{imap_port}"
        logger.error(msg)
        return {
            "status": "error",
            "message": msg,
        }

    finally:
        # On every run, also with no new mail or with the mail server down: a
        # note that an earlier run could not write is still waiting on its
        # bounce, and writing it needs the database only.
        _record_bounce_errors()
        try:
            if email_client:
                email_client.logout()
                logger.debug("retrieve_emails: logged out")
        except Exception:
            # A mail-server cleanup failure (e.g. after a timeout) must not
            # fail the run nor keep the advisory lock held.
            logger.warning("retrieve_emails: IMAP logout failed", exc_info=True)
        finally:
            _advisory_unlock(RETRIEVE_EMAILS_LOCK_KEY)


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def send_contact_checks(contact_ids=None):
    """
    Sends contact checks to all contacts or a specific list of contact IDs.
    """

    if not config.FRONTEND_PUBLIC_URL:
        logger.exception(
            "send_contact_checks: Frontend public URL must be configured to send contact checks."
        )
        return {
            "status": "error",
            "message": "Frontend public URL must be configured to send contact checks.",
        }

    # Obtener contactos
    contacts = (
        ngen.models.Contact.objects.filter(type="email", id__in=contact_ids)
        if contact_ids
        else ngen.models.Contact.objects.filter(type="email")
    )

    for contact in contacts:
        # Crear el check
        ngen.models.ContactCheck.objects.create(contact=contact)


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def send_contact_check_reminder(check_id):
    """
    Sends a reminder email to the contact to complete the verification form.
    """
    check = ngen.models.ContactCheck.objects.get(pk=check_id)
    Communication.send_contact_check_email(
        contact=check.contact,
        networks=check.contact.networks.all(),
        check=check,
    )


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def send_contact_check_submitted(check_id):
    """
    Sends an email to the team when a contact completes the verification form.
    """
    check = ngen.models.ContactCheck.objects.get(pk=check_id)
    Communication.send_contact_check_submitted(
        contact=check.contact,
        networks=check.contact.networks.all(),
        check=check,
    )


@shared_task(ignore_result=True, store_errors_even_if_ignored=True)
def get_affected_contacts_and_communicate_event(
    event_id, template, template_params, send_attachments
):
    """
    Get affected contacts for an event and communicate the event to them.
    """
    event = ngen.models.Event.objects.get(pk=event_id)
    emails = whois_lookup(event.address_value, scope="external").get("abuse_emails", [])
    event.case.communicate_to_contacts(
        event=event,
        template=template,
        template_params=template_params,
        send_attachments=send_attachments,
        channel_name="Affected Communication Channel with External Contacts",
        additional_contacts=emails,
    )
