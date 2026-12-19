from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("nautobot_ssot", "0020_ssotvsphereconfig_sync_guest_os"),
    ]

    operations = [
        migrations.AddField(
            model_name="ssotinfobloxconfig",
            name="sync_ext_attrs_to_infoblox",
            field=models.BooleanField(default=False),
        ),
    ]
