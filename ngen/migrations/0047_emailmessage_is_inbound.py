# Follows 0046, in the same chain as 0042: see the note on numbering there.

from django.db import migrations, models

BATCH = 1000


def own_address():
    """
    The address ngen sends from, as configured when the migration runs. Empty
    when it is not configured or cannot be read.
    """
    try:
        from constance import config

        return (config.EMAIL_SENDER or "").strip().lower()
    except Exception:  # the settings store is not there: nothing can be told
        return ""


def sent_by(senders, own):
    return any(
        isinstance(sender, dict)
        and str(sender.get("email") or "").strip().lower() == own
        for sender in senders or []
    )


def mark_received_messages(apps, schema_editor):
    """
    From now on a message is marked as received when it is fetched. The ones
    already stored were not, so they are told apart by their senders: every
    message ngen wrote went out from EMAIL_SENDER, and the copies made to
    resend or retry one kept its senders, so a message without that address
    among its senders was received.

    Two cases stay as sent, as they were until now: a reply somebody wrote by
    hand from that same address, and every message when the address is not
    configured, since nothing can be told apart then.
    """
    EmailMessage = apps.get_model("ngen", "EmailMessage")
    own = own_address()
    if not own:
        return
    received = []
    rows = EmailMessage.objects.values_list("id", "senders").iterator(chunk_size=BATCH)
    for pk, senders in rows:
        if not sent_by(senders, own):
            received.append(pk)
        if len(received) >= BATCH:
            EmailMessage.objects.filter(id__in=received).update(is_inbound=True)
            received = []
    if received:
        EmailMessage.objects.filter(id__in=received).update(is_inbound=True)


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0046_email_panel_administrator_only"),
    ]

    operations = [
        migrations.AddField(
            model_name="emailmessage",
            name="is_inbound",
            field=models.BooleanField(
                default=False,
                editable=False,
                help_text=(
                    "True for a message ngen received (a reply, a bounce) instead of "
                    "writing it. Set when it is fetched; such a message is never sent."
                ),
            ),
        ),
        migrations.RunPython(mark_received_messages, migrations.RunPython.noop),
    ]
