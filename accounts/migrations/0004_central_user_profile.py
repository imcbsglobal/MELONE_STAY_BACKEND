from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_add_financial_year_field"),
    ]

    operations = [
        migrations.AddField(
            model_name="adminaccount",
            name="central_user_id",
            field=models.CharField(blank=True, max_length=100, null=True, unique=True),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="first_name",
            field=models.CharField(blank=True, default="", max_length=150),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="last_name",
            field=models.CharField(blank=True, default="", max_length=150),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="email",
            field=models.EmailField(blank=True, default="", max_length=254),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="phone_number",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="user_role",
            field=models.CharField(blank=True, default="", max_length=50),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="is_main_admin",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="melone_stay",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="city",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="country",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="adminaccount",
            name="address",
            field=models.CharField(blank=True, default="", max_length=500),
        ),
    ]
