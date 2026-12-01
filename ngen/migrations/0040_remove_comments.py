from django.db import migrations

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
        for table in sorted(tables):
            cursor.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
        cursor.execute("DELETE FROM django_migrations WHERE app = 'comment'")
    ContentType = apps.get_model("contenttypes", "ContentType")
    ContentType.objects.filter(app_label="comment").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0039_widen_email_message_ids"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(drop_comment_tables, migrations.RunPython.noop),
    ]
