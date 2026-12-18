from django.db import migrations, models


def copy_solved_marks(apps, schema_editor):
    """
    The events marked as solved before the date existed take it from their
    mark: the oldest one, should an event hold more than one.
    """
    Event = apps.get_model("ngen", "Event")
    SolvedMark = apps.get_model("ngen", "SolvedMark")
    seen = set()
    marks = SolvedMark.objects.order_by("created", "id").values_list(
        "event_id", "created"
    )
    for event_id, created in marks.iterator():
        if event_id in seen:
            continue
        seen.add(event_id)
        Event.objects.filter(pk=event_id, solved_date__isnull=True).update(
            solved_date=created
        )


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0039_widen_email_message_ids"),
    ]

    operations = [
        migrations.AddField(
            model_name="event",
            name="solved_date",
            field=models.DateTimeField(
                blank=True,
                db_index=True,
                default=None,
                editable=False,
                help_text="When the event was marked as solved, empty while it is not. The mark belongs to the event that stands for its merged ones.",
                null=True,
            ),
        ),
        migrations.RunPython(copy_solved_marks, migrations.RunPython.noop),
    ]
