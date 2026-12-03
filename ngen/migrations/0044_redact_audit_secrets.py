# Numbered 0044 on purpose: 0040 to 0043 are taken by branches open at the
# same time, and this one only needs 0039. Whichever lands last adds the merge
# migration.

import json

from django.db import migrations
from django.db.models import Q

# What the api hides of an entry, model by model (ngen.models.AUDIT_HIDDEN_FIELDS)
# and what it shows instead (ngen.serializers.tools.AUDIT_HIDDEN_VALUE)
HIDDEN_FIELDS = {"user": ["password", "api_key"], "analyzer": ["config"]}
HIDDEN_VALUE = "********"


def redact_logged_secrets(apps, schema_editor):
    """
    Password hashes, api keys and analyzer configs were logged in full before
    they were left out of the log. The api hides them when it reads an entry,
    but the rows still hold them, readable through the admin site or the
    database: they are rewritten to what the api shows.
    """
    LogEntry = apps.get_model("auditlog", "LogEntry")
    ContentType = apps.get_model("contenttypes", "ContentType")
    for model, fields in HIDDEN_FIELDS.items():
        content_type = ContentType.objects.filter(app_label="ngen", model=model).first()
        if content_type is None:
            continue
        holding = Q()
        for field in fields:
            holding |= Q(changes__contains=f'"{field}"')
        entries = LogEntry.objects.filter(holding, content_type=content_type)
        for entry in entries.iterator():
            try:
                changes = json.loads(entry.changes)
            except (TypeError, ValueError):
                continue
            if not isinstance(changes, dict):
                continue
            hidden = [HIDDEN_VALUE, HIDDEN_VALUE]
            redacted = {
                field: hidden if field in fields and value != hidden else value
                for field, value in changes.items()
            }
            if redacted != changes:
                entry.changes = json.dumps(redacted)
                entry.save(update_fields=["changes"])


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0039_widen_email_message_ids"),
        ("auditlog", "0012_add_logentry_action_access"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(redact_logged_secrets, migrations.RunPython.noop),
    ]
