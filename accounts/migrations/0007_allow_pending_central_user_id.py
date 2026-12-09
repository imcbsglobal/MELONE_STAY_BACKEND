from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0006_alter_melonestayuser_table"),
    ]

    operations = [
        migrations.AlterField(
            model_name="melonestayuser",
            name="central_user_id",
            field=models.CharField(
                blank=True,
                max_length=100,
                null=True,
                unique=True,
            ),
        ),
    ]
