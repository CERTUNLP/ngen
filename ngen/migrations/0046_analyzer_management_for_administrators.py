from django.db import migrations

# The groups ngen ships with other than Administrator, by name: a group made
# by hand is not here
OTHER_SHIPPED_GROUPS = ("Analist", "Incident Responder", "Network Admin")
ANALYZER_MANAGEMENT = ("add_analyzer", "change_analyzer", "delete_analyzer")


def leave_analyzer_management_to_administrators(apps, schema_editor):
    """
    An analyzer holds the credentials it runs with and says where they are
    sent, so making, editing and deleting analyzers is for the administrators.
    The fixture no longer gives those permissions to the other groups ngen
    ships with; this takes them from those groups on the installations already
    running, where the fixture is not loaded again and syncgroups only grants.

    Using the analyzers stays as it was: reading them, launching a retest
    (can_retest_event) and reading its results ask for none of these. Testing
    the connection of an analyzer goes with add_analyzer, so it stays with
    the administrators too.

    Only the shipped groups, by name: a group an administrator made, and the
    permissions given to a user directly, are left as they are. Running it
    again changes nothing, and on a new installation the groups do not exist
    yet and there is nothing to do.
    """
    using = schema_editor.connection.alias
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")

    management = list(
        Permission.objects.using(using).filter(
            codename__in=ANALYZER_MANAGEMENT,
            content_type__app_label="ngen",
            content_type__model="analyzer",
        )
    )
    for group in Group.objects.using(using).filter(name__in=OTHER_SHIPPED_GROUPS):
        group.permissions.remove(*management)


class Migration(migrations.Migration):

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("ngen", "0045_user_management_for_administrators"),
    ]

    operations = [
        # Not reversed: which of those groups held what before is not known
        migrations.RunPython(
            leave_analyzer_management_to_administrators, migrations.RunPython.noop
        ),
    ]
