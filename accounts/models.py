from django.db import models


class AdminAccount(models.Model):
    central_user_id = models.CharField(max_length=100, blank=True, null=True, unique=True)
    client_id = models.CharField(max_length=50)
    customer_name = models.CharField(max_length=200)
    license_key = models.CharField(max_length=50)
    package = models.CharField(max_length=50)
    module_name = models.CharField(max_length=200, blank=True, default="")
    expiry_date = models.CharField(max_length=20, blank=True, default="")
    status = models.CharField(max_length=20, blank=True, default="Active")
    username = models.CharField(max_length=150, unique=True)
    password = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    # Field to distinguish between admin-created users and signup users
    is_demo_user = models.BooleanField(default=False)
    # Financial year field
    financial_year = models.CharField(max_length=20, blank=True, default="")
    first_name = models.CharField(max_length=150, blank=True, default="")
    last_name = models.CharField(max_length=150, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    phone_number = models.CharField(max_length=32, blank=True, default="")
    user_role = models.CharField(max_length=50, blank=True, default="")
    is_main_admin = models.BooleanField(default=False)
    melone_stay = models.BooleanField(default=False)
    city = models.CharField(max_length=100, blank=True, default="")
    country = models.CharField(max_length=100, blank=True, default="")
    address = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        db_table = "MELONESTAY_ADMINACCOUNT"

    def __str__(self):
        return f"{self.username} ({self.customer_name})"


class MeloneStayUser(models.Model):
    central_user_id = models.CharField(max_length=100, blank=True, null=True, unique=True)
    client_id = models.CharField(max_length=50)
    username = models.CharField(max_length=150)
    password = models.CharField(max_length=128)
    first_name = models.CharField(max_length=150, blank=True, default="")
    last_name = models.CharField(max_length=150, blank=True, default="")
    organization = models.CharField(max_length=200, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    phone_number = models.CharField(max_length=32, blank=True, default="")
    user_role = models.CharField(max_length=50, blank=True, default="")
    status = models.CharField(max_length=20, blank=True, default="ACTIVE")
    is_main_admin = models.BooleanField(default=False)
    melone_stay = models.BooleanField(default=False)
    city = models.CharField(max_length=100, blank=True, default="")
    country = models.CharField(max_length=100, blank=True, default="")
    address = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_login_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "MELONESTAY_USER"
        constraints = [
            models.UniqueConstraint(
                fields=("client_id", "username"),
                name="unique_melonestay_user_client_username",
            ),
        ]
