from django.contrib.auth.management import create_permissions
from django.db import migrations

GROUP_NAME = "Network Admin"

# What the "Network Admin" group shipped with ngen held by mistake: the
# fixture of the groups was converted from permission ids to natural keys
# against a different permission table, and the group came out with the
# permissions of other roles. As (codename, app_label, model)
SHIPPED_BY_MISTAKE = [
    ("view_group", "auth", "group"),
    ("view_permission", "auth", "permission"),
    ("add_artifact", "ngen", "artifact"),
    (
        "add_communicationchanneltyperelation",
        "ngen",
        "communicationchanneltyperelation",
    ),
    (
        "change_communicationchanneltyperelation",
        "ngen",
        "communicationchanneltyperelation",
    ),
    (
        "delete_communicationchanneltyperelation",
        "ngen",
        "communicationchanneltyperelation",
    ),
    (
        "view_communicationchanneltyperelation",
        "ngen",
        "communicationchanneltyperelation",
    ),
    ("view_minified_artifact", "ngen", "custompermissionsupport"),
    ("view_minified_case", "ngen", "custompermissionsupport"),
    ("view_minified_user", "ngen", "custompermissionsupport"),
    ("add_edge", "ngen", "edge"),
    ("view_emailmessage", "ngen", "emailmessage"),
    ("delete_event_network_admin", "ngen", "event"),
    ("change_network_network_admin", "ngen", "network"),
    ("change_taxonomy", "ngen", "taxonomy"),
    ("delete_taxonomy", "ngen", "taxonomy"),
]

# What it was meant to hold and did not: reading what belongs to the
# networks of the user, the catalogs the lists need, and the taxonomies,
# which say what their events are about
MISSING = [
    ("view_event_network_admin", "ngen", "event"),
    ("view_evidence_network_admin", "ngen", "evidence"),
    ("view_network_network_admin", "ngen", "network"),
    ("view_networkentity_network_admin", "ngen", "networkentity"),
    ("view_contact_network_admin", "ngen", "contact"),
    ("view_minified_state", "ngen", "custompermissionsupport"),
    ("view_minified_tag", "ngen", "custompermissionsupport"),
    ("view_taxonomy", "ngen", "taxonomy"),
]


def create_ngen_permissions(apps, using):
    """
    The permissions of the models are created once every migration has run.
    An installation that upgrades across several releases at once reaches
    this migration before the ones those releases defined exist, so they
    are created here, as they would be afterwards.
    """
    app_config = apps.get_app_config("ngen")
    # create_permissions skips an app without a models module, and the
    # historical one of a migration has none
    models_module = getattr(app_config, "models_module", None)
    app_config.models_module = True
    try:
        create_permissions(app_config, verbosity=0, using=using, apps=apps)
    finally:
        app_config.models_module = models_module


def repair_network_admin_group(apps, schema_editor):
    """
    Leaves the shipped "Network Admin" group of a running installation as
    the fixture of a new one has it, touching only the permissions the
    fixture changed: the ones shipped by mistake are revoked and the ones
    that were missing are granted. Whatever else the group holds, added by
    an administrator, stays, and so does every other group.

    The group is found by its name. A new installation has no groups when
    the migrations run (the fixture is loaded after them, already right), and
    an installation that deleted or renamed the group has nothing to repair:
    in both cases nothing is done.
    """
    using = schema_editor.connection.alias
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")

    group = Group.objects.using(using).filter(name=GROUP_NAME).first()
    if group is None:
        return

    def existing(natural_keys):
        permissions = []
        for codename, app_label, model in natural_keys:
            permission = (
                Permission.objects.using(using)
                .filter(
                    codename=codename,
                    content_type__app_label=app_label,
                    content_type__model=model,
                )
                .first()
            )
            if permission is not None:
                permissions.append(permission)
        return permissions

    if len(existing(MISSING)) < len(MISSING):
        create_ngen_permissions(apps, using)

    group.permissions.remove(*existing(SHIPPED_BY_MISTAKE))
    group.permissions.add(*existing(MISSING))


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0039_widen_email_message_ids"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(repair_network_admin_group, migrations.RunPython.noop),
    ]
