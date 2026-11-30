from django.db import migrations

# The tables of django-comments-dab, which is no longer installed. Its api was
# mounted with the library defaults (anonymous read, any authenticated user
# writes, any model commentable) and the interface never used the comments.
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
    with schema_editor.connection.cursor() as cursor:
        for table in COMMENT_TABLES:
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
