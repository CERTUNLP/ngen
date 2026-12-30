from django.db import migrations

SHIPPED_GROUPS = ("Administrator", "Analist", "Incident Responder", "Network Admin")
LIST_PERMISSIONS = ("view_minified_group", "view_minified_permission")


def grant_list_permissions(apps, schema_editor):
    """
    Every user sees their own groups and permissions in their profile, which
    tells them by url: the names come from the minified lists of groups and
    of permissions. The groups ngen ships with get the permission to read
    those two lists, which is all the two permissions open: nothing is
    written through them, and no user is listed.

    The fixture grants them on a new installation; this does it on the ones
    already running, where the fixture is not loaded again. Only the shipped
    groups, by name, and only granting: a group an administrator created is
    left as it is, and running it again changes nothing. On a new
    installation the groups do not exist yet and there is nothing to do.
    """
    using = schema_editor.connection.alias
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")

    permissions = list(
        Permission.objects.using(using).filter(
            content_type__app_label="ngen",
            content_type__model="custompermissionsupport",
            codename__in=LIST_PERMISSIONS,
        )
    )

    for group in Group.objects.using(using).filter(name__in=SHIPPED_GROUPS):
        group.permissions.add(*permissions)


class Migration(migrations.Migration):

    dependencies = [
        ("auth", "0012_alter_user_first_name_max_length"),
        ("ngen", "0040_profile_permissions_for_shipped_groups"),
    ]

    operations = [
        # Not reversed: a group may have held the permissions before
        migrations.RunPython(grant_list_permissions, migrations.RunPython.noop),
    ]
