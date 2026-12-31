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


def addresses(senders):
    """
    The addresses a message was sent from, or None when its senders are not
    in the shape ngen stores them in, a list of {name, email}, and nothing
    can be told from them.
    """
    if not isinstance(senders, list):
        return None
    found = set()
    for sender in senders:
        if not isinstance(sender, dict) or not isinstance(sender.get("email"), str):
            return None
        found.add(sender["email"].strip().lower())
    return found


def mark_received_messages(apps, schema_editor):
    """
    From now on a message is marked as received when it is fetched. The ones
    already stored were not, so they are told apart by their senders: every
    message ngen wrote went out from EMAIL_SENDER, and the copies made to
    resend or retry one kept its senders, so a message without that address
    among its senders was received.

    A message is marked only when that can be told for sure. It is left as
    it was, sent by ngen, when:

    - it is not in the sent status: a received message was always stored as
      sent, so a pending, cancelled or failed one is ngen's own, whatever
      address it went out from;
    - its senders are not a list of {name, email};
    - no stored message has the configured address among its senders: the
      address is then not the one this installation has been sending from
      (not configured, changed, or written in another form), and marking by
      it would mark everything.

    What this cannot tell, and leaves as sent: a reply somebody wrote by hand
    from the address of ngen. And what it gets wrong: a message ngen sent
    from an address it no longer uses, already delivered, is marked as
    received when the current address is also among the stored messages.
    """
    EmailMessage = apps.get_model("ngen", "EmailMessage")
    # no ordering: the default one would sort the whole table for nothing
    stored = EmailMessage.objects.filter(status="sent").order_by()
    if not stored.exists():
        return
    own = own_address()
    if not own:
        return

    received, own_seen = [], False
    rows = stored.values_list("id", "senders").iterator(chunk_size=BATCH)
    for pk, senders in rows:
        found = addresses(senders)
        if found is None:
            continue
        if own in found:
            own_seen = True
        else:
            received.append(pk)
    if not own_seen:
        return
    for start in range(0, len(received), BATCH):
        EmailMessage.objects.filter(id__in=received[start : start + BATCH]).update(
            is_inbound=True
        )


class Migration(migrations.Migration):

    atomic = False

    dependencies = [
        ("ngen", "0047_emailmessage_is_inbound"),
    ]

    operations = [
        migrations.RunPython(mark_received_messages, migrations.RunPython.noop),
    ]
