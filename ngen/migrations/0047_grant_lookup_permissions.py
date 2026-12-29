# Follows 0041_lookup_permissions, the last migration of its chain. Its
# number is the next one free among the migrations waiting to be merged, not
# the next one of this chain.

from django.db import migrations

# The groups that hold the lookup permissions in ngen/fixtures/group.json.
# Groups made by hand are never in this list
SHIPPED_GROUPS = ("Administrator", "Analist")

LOOKUP_PERMISSIONS = {
    "can_do_whois": "Can use the contact lookup",
    "can_do_whois_full": "Can look up contacts outside ngen (whois, rdap, security.txt)",
}


def grant_the_lookup_to_the_shipped_groups(apps, schema_editor):
    """
    The fixture of the groups is only loaded on a new installation: on one
    already running, the groups ngen ships with that hold the lookup in the
    fixture get it here. A group that is not there (renamed, deleted) is
    skipped, a group made by hand is left as it is, and running it again
    grants nothing twice.
    """
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    ContentType = apps.get_model("contenttypes", "ContentType")

    # The permissions of a model are created after the migrations have run,
    # so on the run that brings 0041 in they are not there yet
    content_type, _ = ContentType.objects.get_or_create(
        app_label="ngen", model="custompermissionsupport"
    )
    permissions = [
        Permission.objects.get_or_create(
            codename=codename, content_type=content_type, defaults={"name": name}
        )[0]
        for codename, name in LOOKUP_PERMISSIONS.items()
    ]
    for group in Group.objects.filter(name__in=SHIPPED_GROUPS):
        group.permissions.add(*permissions)


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0041_lookup_permissions"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        # Not undone on rollback: the grants stay, harmless without the code
        # that asks for them, and a later migrate does not grant anything
        # twice
        migrations.RunPython(
            grant_the_lookup_to_the_shipped_groups, migrations.RunPython.noop
        ),
    ]
