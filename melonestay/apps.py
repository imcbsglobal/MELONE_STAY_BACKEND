from django.apps import AppConfig


class MeloneStayConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "melonestay"

    def ready(self):
        # Keep Melone Stay's migration bookkeeping in its own UPPERCASE table so
        # it never reads from or writes to the existing Melone `DJANGO_MIGRATIONS`
        # table in the shared `melone` database.
        from django.db.migrations.recorder import MigrationRecorder

        MigrationRecorder.Migration._meta.db_table = "MELONESTAY_DJANGO_MIGRATIONS"
