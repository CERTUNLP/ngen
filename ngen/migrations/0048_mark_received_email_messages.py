# Follows 0047. Apart from it so that the table is not locked by the new
# column for as long as the rows take to be read, and not in one transaction:
# marking is safe to run again from where it stopped.

from django.db import migrations

BATCH = 1000


def own_address():
    """
    The address ngen sends from, as configured when the migration runs. Empty
    when it is not configured. If the settings store does not answer the
    migration fails, to be run again, instead of leaving everything unmarked.
    """
    from constance import config

    return (config.EMAIL_SENDER or "").strip().lower()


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

    What this cannot tell: a reply somebody wrote by hand from that same
    address stays as sent, and so does every message when the address is not
    configured; a message ngen sent from an address it no longer uses is
    marked as received.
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

    atomic = False

    dependencies = [
        ("ngen", "0047_emailmessage_is_inbound"),
    ]

    operations = [
        migrations.RunPython(mark_received_messages, migrations.RunPython.noop),
    ]
