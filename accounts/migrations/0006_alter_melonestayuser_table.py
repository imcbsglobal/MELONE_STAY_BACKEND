from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0005_melonestayuser_and_more"),
    ]

    operations = [
        migrations.AlterModelTable(
            name="melonestayuser",
            table="MELONESTAY_USER",
        ),
    ]
