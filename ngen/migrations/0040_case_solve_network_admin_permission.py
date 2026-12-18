from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("ngen", "0039_widen_email_message_ids"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="case",
            options={
                "permissions": [
                    ("view_case_network_admin", "Can view case as network admin"),
                    ("add_case_network_admin", "Can add case as network admin"),
                    ("change_case_network_admin", "Can change case as network admin"),
                    ("delete_case_network_admin", "Can delete case as network admin"),
                    ("solve_case_network_admin", "Can solve case as network admin"),
                ]
            },
        ),
    ]
