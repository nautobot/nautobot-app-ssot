from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("nautobot_ssot", "0019_backfill_infoblox_cf_grouping"),
    ]

    operations = [
        migrations.AddField(
            model_name="ssotvsphereconfig",
            name="sync_guest_os",
            field=models.BooleanField(default=False),
        ),
    ]
