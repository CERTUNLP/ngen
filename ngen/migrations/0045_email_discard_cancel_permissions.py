# Numbered 0045 on purpose: 0043 and 0044 are taken by branches open at the
# same time, and this one follows 0042. Whichever lands last adds the merge
# migration.

from django.db import migrations

NEW_PERMISSIONS = {
    "discard_emailmessage": "Can discard pending email messages",
    "cancel_emailmessage": "Can cancel email messages being sent",
}


def grant_to_queuers(apps, schema_editor):
    """
    Discarding and cancelling were POST actions of the viewset, so the model
    permissions asked for add_emailmessage, as they did for sending. Every
    group, and every user with the permission of their own, that could take a
    message off the queue yesterday keeps doing it today, the shipped groups
    and the ones made by hand alike.
    """
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    ContentType = apps.get_model("contenttypes", "ContentType")
    User = apps.get_model("ngen", "User")

    content_type, _ = ContentType.objects.get_or_create(
        app_label="ngen", model="custompermissionsupport"
    )
    granted = [
        Permission.objects.get_or_create(
            codename=codename, content_type=content_type, defaults={"name": name}
        )[0]
        for codename, name in NEW_PERMISSIONS.items()
    ]
    queuers = Group.objects.filter(
        permissions__codename="add_emailmessage",
        permissions__content_type__app_label="ngen",
    ).distinct()
    for group in queuers:
        group.permissions.add(*granted)
    users = User.objects.filter(
        user_permissions__codename="add_emailmessage",
        user_permissions__content_type__app_label="ngen",
    ).distinct()
    for user in users:
        user.user_permissions.add(*granted)


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0042_send_emailmessage_permission"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="custompermissionsupport",
            options={
                "default_permissions": (),
                "managed": False,
                "permissions": (
                    ("view_dashboard", "View Dashboard"),
                    ("view_minified_feed", "View Minified Feed"),
                    ("view_minified_tlp", "View Minified TLP"),
                    ("view_minified_priority", "View Minified Priority"),
                    ("view_minified_artifact", "View Minified Artifact"),
                    ("view_minified_user", "View Minified User"),
                    ("view_minified_case", "View Minified Case"),
                    ("view_minified_entity", "View Minified Entity"),
                    ("view_minified_contact", "View Minified Contact"),
                    ("view_minified_state", "View Minified State"),
                    ("view_minified_taxonomy", "View Minified Taxonomy"),
                    ("view_minified_taxonomygroup", "View Minified TaxonomyGroup"),
                    ("view_minified_permission", "View Minified Permission"),
                    ("view_minified_group", "View Minified Group"),
                    ("view_minified_tag", "View Minified Tag"),
                    ("view_minified_analyzer", "View Minified Analyzer"),
                    ("view_userprofile", "View UserProfile"),
                    ("change_userprofile", "Change UserProfile"),
                    ("view_stringidentifier", "View StringIdentifier"),
                    ("use_stringidentifier", "Use StringIdentifier"),
                    ("view_dashboard_network_admin", "View Dashboard as network admin"),
                    ("view_about_page", "View About page"),
                    ("send_emailmessage", "Can send queued email messages"),
                    ("discard_emailmessage", "Can discard pending email messages"),
                    ("cancel_emailmessage", "Can cancel email messages being sent"),
                    ("can_do_whois", "Can use the contact lookup"),
                    (
                        "can_do_whois_full",
                        "Can look up contacts outside ngen (whois, rdap, security.txt)",
                    ),
                ),
            },
        ),
        # Not undone on rollback, as in 0042: the permissions and the grants
        # stay, harmless without the code that asks for them, and a later
        # migrate does not grant anything twice
        migrations.RunPython(grant_to_queuers, migrations.RunPython.noop),
    ]
