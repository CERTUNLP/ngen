import logging
from functools import reduce
from operator import or_

from django.db import migrations
from django.db.models import Q

logger = logging.getLogger(__name__)

# The tables of django-comments-dab 2.7.1, which is no longer installed. Its
# api was mounted with the library defaults (anonymous read, any authenticated
# user writes, any model commentable) and the interface never used the
# comments. Any other table of the app found in the database goes too.
COMMENT_TABLES = [
    "comment_blockeduserhistory",
    "comment_blockeduser",
    "comment_flaginstance",
    "comment_flag",
    "comment_reactioninstance",
    "comment_reaction",
    "comment_follower",
    "comment_comment",
]


def drop_comment_tables(apps, schema_editor):
    """
    The data of the comments goes with the module, on purpose: the tables,
    the migration records and the content types of the app. Deleting the
    content types cascades to the permissions of the app and to the audit
    log entries of comment objects, which have nothing left to describe.
    """
    with schema_editor.connection.cursor() as cursor:
        tables = set(COMMENT_TABLES)
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() "
            "AND tablename LIKE 'comment\\_%'"
        )
        tables.update(row[0] for row in cursor.fetchall())
        if "comment_comment" in tables:
            cursor.execute("SELECT to_regclass('comment_comment')")
            if cursor.fetchone()[0]:
                cursor.execute('SELECT count(*) FROM "comment_comment"')
                count = cursor.fetchone()[0]
                if count:
                    logger.warning(
                        "%d comments dropped with the comments module", count
                    )
        for table in sorted(tables):
            cursor.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
        cursor.execute("DELETE FROM django_migrations WHERE app = 'comment'")
    ContentType = apps.get_model("contenttypes", "ContentType")
    ContentType.objects.filter(app_label="comment").delete()


def grant_permissions_now_checked(apps, schema_editor):
    """
    Two endpoints the interface calls started asking for a permission:
    /api/stringidentifier/ for use_stringidentifier, called by the event,
    network and case template forms to identify an address (the network
    admin ones included), and /api/eventanalysis/ for view_eventanalysis,
    read by whoever retests. The card of the retests also lists the analyzer
    mappings to offer, so whoever retests is granted view_analyzermapping as
    well: without it the card was not shown to them. The roles of a running
    installation that use them are granted them, as the fixture of a new one
    has them. On a fresh database the permissions do not exist yet and nobody
    holds anything, so nothing is done.
    """
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    User = apps.get_model("ngen", "User")

    def holds(through, codename):
        return Q(
            **{
                f"{through}__codename": codename,
                f"{through}__content_type__app_label": "ngen",
            }
        )

    def grant(codename, to_holders_of):
        permission = Permission.objects.filter(
            codename=codename, content_type__app_label="ngen"
        ).first()
        if permission is None:
            return
        groups = Group.objects.filter(
            reduce(or_, (holds("permissions", c) for c in to_holders_of))
        ).distinct()
        for group in groups:
            group.permissions.add(permission)
        # directly or through a group, unless a group granted above covers them
        users = (
            User.objects.filter(
                reduce(
                    or_,
                    (
                        holds("user_permissions", c) | holds("groups__permissions", c)
                        for c in to_holders_of
                    ),
                )
            )
            .exclude(groups__permissions=permission)
            .distinct()
        )
        for user in users:
            user.user_permissions.add(permission)

    grant(
        "use_stringidentifier",
        [
            "add_event",
            "change_event",
            "add_network",
            "change_network",
            "add_casetemplate",
            "change_casetemplate",
            "add_event_network_admin",
            "change_event_network_admin",
            "add_network_network_admin",
            "change_network_network_admin",
        ],
    )
    grant("view_eventanalysis", ["can_retest_event", "add_eventanalysis"])
    grant("view_analyzermapping", ["can_retest_event", "add_eventanalysis"])


def remove_evidence_permissions_without_effect(apps, schema_editor):
    """
    A network admin only reads evidence: nothing asks any more for the
    permissions to add, change or delete it as a network admin, and the
    model no longer declares them. They go, and with them the grants to the
    groups and users that held them, so that no role shows a permission
    that opens nothing.
    """
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.filter(
        content_type__app_label="ngen",
        content_type__model="evidence",
        codename__in=[
            "add_evidence_network_admin",
            "change_evidence_network_admin",
            "delete_evidence_network_admin",
        ],
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0039_widen_email_message_ids"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(drop_comment_tables, migrations.RunPython.noop),
        migrations.RunPython(grant_permissions_now_checked, migrations.RunPython.noop),
        migrations.AlterModelOptions(
            name="evidence",
            options={
                "permissions": [
                    (
                        "view_evidence_network_admin",
                        "Can view evidence as network admin",
                    )
                ]
            },
        ),
        migrations.RunPython(
            remove_evidence_permissions_without_effect, migrations.RunPython.noop
        ),
    ]
