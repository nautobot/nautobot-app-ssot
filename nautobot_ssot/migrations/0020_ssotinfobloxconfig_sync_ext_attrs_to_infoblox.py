from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("nautobot_ssot", "0019_backfill_infoblox_cf_grouping"),
    ]

    operations = [
        migrations.AddField(
            model_name="ssotinfobloxconfig",
            name="sync_ext_attrs_to_infoblox",
            field=models.BooleanField(default=False),
        ),
    ]
