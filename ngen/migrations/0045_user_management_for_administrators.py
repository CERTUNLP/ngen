# Numbered 0045 on purpose: 0040 to 0043 are taken by branches open at the
# same time, and this one only needs 0039. Whichever lands last adds the merge
# migration. There is no 0044: the one this branch had was removed before it
# was merged.

from django.contrib.auth.management import create_permissions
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

    # Permissions are made after the migrations run: on an installation that
    # comes from before the ones of the profile existed they would not be
    # there to be granted, and the groups would lose the edit of users, which
    # is where their members changed their own password, with nothing in its
    # place
    # (the historical configuration of an application has no models module,
    # which is what create_permissions looks at before doing anything)
    app_config = apps.get_app_config("ngen")
    models_module = getattr(app_config, "models_module", None)
    app_config.models_module = True
    try:
        create_permissions(app_config, verbosity=0, using=using, apps=apps)
    finally:
        app_config.models_module = models_module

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
        ("ngen", "0039_widen_email_message_ids"),
    ]

    operations = [
        # Not reversed: which of those groups held what before is not known
        migrations.RunPython(
            leave_user_management_to_administrators, migrations.RunPython.noop
        ),
    ]
