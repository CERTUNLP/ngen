# Follows 0045, in the same chain as 0042: see the note on numbering there.

from django.db import migrations
from django.db.models import Q

# The groups ngen ships with, other than Administrator, as named in
# ngen/fixtures/group.json. Groups made by hand are never in this list
SHIPPED_GROUPS = ("Analist", "Incident Responder", "Network Admin")

QUEUE_PERMISSIONS = ("send_emailmessage", "discard_emailmessage", "cancel_emailmessage")


def keep_the_email_panel_for_administrators(apps, schema_editor):
    """
    The email queue is a panel to debug ngen and how it works, for an
    administrator: the shipped groups other than Administrator lose what they
    held on email messages, the permissions of the model and the ones of the
    queue that 0042 and 0045 have just granted to the ones holding
    add_emailmessage. The mail ngen sends when cases and events are created
    or change does not ask the user for any of them.

    Groups made by hand and the permissions a user holds directly are left
    as they are: they keep what 0042 and 0045 granted.
    """
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")

    on_messages = Permission.objects.filter(
        Q(content_type__app_label="ngen", content_type__model="emailmessage")
        | Q(
            content_type__app_label="ngen",
            content_type__model="custompermissionsupport",
            codename__in=QUEUE_PERMISSIONS,
        )
    )
    for group in Group.objects.filter(name__in=SHIPPED_GROUPS):
        group.permissions.remove(*on_messages)


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0045_email_discard_cancel_permissions"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        # Not undone on rollback: which of the permissions each group held
        # before is not kept anywhere. An administrator grants them again by
        # hand if the release is rolled back
        migrations.RunPython(
            keep_the_email_panel_for_administrators, migrations.RunPython.noop
        ),
    ]
