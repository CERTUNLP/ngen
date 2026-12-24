from django.db import migrations

SHIPPED_GROUPS = ("Administrator", "Analist", "Incident Responder", "Network Admin")
PROFILE_PERMISSIONS = ("view_userprofile", "change_userprofile")


def grant_profile_permissions(apps, schema_editor):
    """
    Every user reaches their own profile: the groups ngen ships with get the
    two permissions of the profile endpoint, which only answers with the user
    who asks. The fixture grants them on a new installation; this does it on
    the ones already running, where the fixture is not loaded again.

    Only the shipped groups, by name, and only granting: a group an
    administrator created is left as it is, and running it again changes
    nothing. On a new installation the groups do not exist yet and there is
    nothing to do.
    """
    using = schema_editor.connection.alias
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")

    permissions = list(
        Permission.objects.using(using).filter(
            content_type__app_label="ngen",
            content_type__model="custompermissionsupport",
            codename__in=PROFILE_PERMISSIONS,
        )
    )

    for group in Group.objects.using(using).filter(name__in=SHIPPED_GROUPS):
        group.permissions.add(*permissions)


class Migration(migrations.Migration):

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("ngen", "0039_widen_email_message_ids"),
    ]

    operations = [
        # Not reversed: a group may have held the permissions before
        migrations.RunPython(grant_profile_permissions, migrations.RunPython.noop),
    ]
