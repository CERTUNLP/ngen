from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ngen', '0040_emailmessage_is_bounce'),
    ]

    operations = [
        migrations.AddField(
            model_name='emailmessage',
            name='pending_bounce_note',
            field=models.TextField(blank=True, editable=False, help_text='On a bounce: the failure still to be noted on the message it reports on (its last_error). Emptied once noted, or dropped when there is nothing to note it on.', null=True),
        ),
        migrations.AddIndex(
            model_name='emailmessage',
            index=models.Index(condition=models.Q(('pending_bounce_note__isnull', False)), fields=['id'], name='email_message_pending_note'),
        ),
    ]
