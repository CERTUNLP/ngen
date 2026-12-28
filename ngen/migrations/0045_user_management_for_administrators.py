# Numbered after 0044, the other migration of this branch, which it follows.

from django.db import migrations

ADMINISTRATORS = "Administrator"
# The other groups ngen ships with, by name: a group made by hand is not here
OTHER_SHIPPED_GROUPS = ("Analist", "Incident Responder", "Network Admin")

# (codename, app_label, model)
USER_MANAGEMENT = (
    ("add_user", "ngen", "user"),
    ("change_user", "ngen", "user"),
    ("delete_user", "ngen", "user"),
    ("add_group", "auth", "group"),
    ("change_group", "auth", "group"),
    ("delete_group", "auth", "group"),
)
OWN_PROFILE = (
    ("view_userprofile", "ngen", "custompermissionsupport"),
    ("change_userprofile", "ngen", "custompermissionsupport"),
)


def permissions_named(Permission, using, names):
    found = []
    for codename, app_label, model in names:
        found += Permission.objects.using(using).filter(
            codename=codename,
            content_type__app_label=app_label,
            content_type__model=model,
        )
    return found


def leave_user_management_to_administrators(apps, schema_editor):
    """
    Managing users and groups (making, editing and deleting them, which
    includes setting the password of somebody else) is for the administrators.
    The fixture no longer gives those permissions to the other groups ngen
    ships with; this takes them from those groups on the installations already
    running, where the fixture is not loaded again and syncgroups only grants.

    What is the user's own stays with every user: the shipped groups, the
    administrators included, get the two permissions of the profile endpoint,
    which only answers with the user who asks and is where the own name and
    the own password are changed.

    Only the shipped groups, by name: a group an administrator made, and the
    permissions given to a user directly, are left as they are. Running it
    again changes nothing, and on a new installation the groups do not exist
    yet and there is nothing to do.
    """
    using = schema_editor.connection.alias
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")

    management = permissions_named(Permission, using, USER_MANAGEMENT)
    profile = permissions_named(Permission, using, OWN_PROFILE)

    for group in Group.objects.using(using).filter(name__in=OTHER_SHIPPED_GROUPS):
        group.permissions.remove(*management)
        group.permissions.add(*profile)
    for group in Group.objects.using(using).filter(name=ADMINISTRATORS):
        group.permissions.add(*profile)


class Migration(migrations.Migration):

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("ngen", "0044_redact_audit_secrets"),
    ]

    operations = [
        # Not reversed: which of those groups held what before is not known
        migrations.RunPython(
            leave_user_management_to_administrators, migrations.RunPython.noop
        ),
    ]
