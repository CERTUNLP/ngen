# Follows 0046, in the same chain as 0042: see the note on numbering there.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0046_email_panel_administrator_only"),
    ]

    operations = [
        migrations.AddField(
            model_name="emailmessage",
            name="is_inbound",
            field=models.BooleanField(
                default=False,
                editable=False,
                help_text=(
                    "True for a message ngen received (a reply, a bounce) instead of "
                    "writing it. Set when it is fetched; such a message is never sent."
                ),
            ),
        ),
    ]
