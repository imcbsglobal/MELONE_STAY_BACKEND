import json
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.db import connections
from django.test import TestCase
import jwt

from .authentication import issue_access_token
from .models import AdminAccount, MeloneStayUser
from .views import _persist_melonestay_user_to_both_databases


class AccountJwtApiTests(TestCase):
    databases = {"default", "live_menu"}

    def test_live_menu_migrations_only_create_the_melonestay_user_table(self):
        table_names = set(connections["live_menu"].introspection.table_names())
        melon_tables = {
            table_name
            for table_name in table_names
            if table_name.upper().startswith(("MELONE", "MELONESTAY"))
        }
        melon_data_tables = melon_tables - {"MELONESTAY_DJANGO_MIGRATIONS"}
        self.assertEqual(melon_data_tables, {"MELONESTAY_USER"})
        self.assertNotIn("ST_USERS", table_names)
        for database_alias in ("default", "live_menu"):
            self.assertIn(
                "MELONESTAY_USER",
                connections[database_alias].introspection.table_names(),
            )

    def test_user_sync_writes_once_when_database_aliases_share_storage(self):
        database_config = {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": "melone",
            "HOST": "127.0.0.1",
            "PORT": "5432",
            "OPTIONS": {},
        }
        with (
            patch("accounts.views.connections") as database_connections,
            patch("accounts.views.transaction.atomic"),
            patch("accounts.views._upsert_melonestay_user") as upsert_user,
        ):
            database_connections.__getitem__.return_value.settings_dict = database_config
            _persist_melonestay_user_to_both_databases(
                {"username": "admin-a"},
                "user-42",
                "password",
            )

        upsert_user.assert_called_once_with(
            {"username": "admin-a"},
            "user-42",
            "password",
            "default",
        )

    def make_admin(self, password="legacy-password"):
        return AdminAccount.objects.create(
            client_id="hotel-a",
            customer_name="Hotel A",
            license_key="license",
            package="Standard",
            username="admin-a",
            password=password,
        )

    def post_json(self, path, payload):
        return self.client.post(path, data=json.dumps(payload), content_type="application/json")

    def test_admin_login_authenticates_central_user_and_issues_tenant_scoped_jwt(self):
        central_response = Mock(status_code=200, ok=True)
        central_response.json.return_value = {
            "success": True,
            "data": {"user_id": 42},
        }
        user_master_response = Mock()
        user_master_response.raise_for_status.return_value = None
        user_master_response.json.return_value = {
            "id": 42,
            "client_id": "hotel-a",
            "username": "admin-a",
            "melone_stay": True,
            "status": "ACTIVE",
        }
        with (
            patch("accounts.views.requests.post", return_value=central_response) as central_login,
            patch("accounts.views.requests.get", return_value=user_master_response) as user_master,
            patch("accounts.views._live_client_status", return_value="Active"),
        ):
            response = self.post_json("/api/admin-login/", {
                "client_id": "hotel-a",
                "username": "admin-a",
                "password": "legacy-password",
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(central_login.call_args.kwargs["json"]["project"], "melone_stay")
        self.assertEqual(
            user_master.call_args.args[0],
            f"{settings.USER_MASTER_API_URL}42/",
        )
        token = response.json()["token"]
        claims = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=["HS256"],
            audience="melonestay-api",
            issuer="melonestay",
        )
        self.assertEqual(claims["role"], "admin")
        self.assertEqual(claims["client_id"], "hotel-a")
        admin = AdminAccount.objects.get(central_user_id="42")
        self.assertEqual(admin.email, "")
        self.assertTrue(check_password("legacy-password", admin.password))

    def test_admin_login_updates_existing_local_user_without_duplicate(self):
        admin = AdminAccount.objects.create(
            client_id="avery@example.com",
            customer_name="Hotel A",
            license_key="license",
            package="Standard",
            username="admin-a",
            password="legacy-password",
        )
        central_response = Mock(status_code=200, ok=True)
        central_response.json.return_value = {"user": {"id": 42}}
        user_master_response = Mock()
        user_master_response.raise_for_status.return_value = None
        user_master_response.json.return_value = {
            "id": 42,
            "client_id": "hotel-a",
            "username": "admin-a",
            "first_name": "Avery",
            "last_name": "Chen",
            "email": "avery@example.com",
            "phone_number": "+1 555 0100",
            "user_role": "ADMIN",
            "is_main_admin": True,
            "melone_stay": True,
            "status": "ACTIVE",
            "organization": "Hotel A",
        }
        with (
            patch("accounts.views.requests.post", return_value=central_response),
            patch("accounts.views.requests.get", return_value=user_master_response),
            patch("accounts.views._live_client_status", return_value="Active"),
        ):
            response = self.post_json("/api/admin-login/", {
                "client_id": "hotel-a",
                "username": "admin-a",
                "password": "central-password",
            })
        self.assertEqual(response.status_code, 200)
        admin.refresh_from_db()
        self.assertEqual(AdminAccount.objects.count(), 1)
        self.assertEqual(admin.central_user_id, "42")
        self.assertEqual(admin.client_id, "hotel-a")
        self.assertEqual(admin.first_name, "Avery")
        self.assertEqual(admin.email, "avery@example.com")
        self.assertTrue(admin.is_main_admin)
        self.assertTrue(check_password("central-password", admin.password))

    def test_admin_login_accepts_opaque_central_user_id(self):
        central_response = Mock(status_code=200, ok=True)
        central_response.json.return_value = {
            "success": True,
            "data": {"userMasterId": "user-42"},
        }
        user_master_response = Mock()
        user_master_response.raise_for_status.return_value = None
        user_master_response.json.return_value = {
            "id": "user-42",
            "client_id": "hotel-a",
            "username": "admin-a",
            "melone_stay": True,
            "status": "ACTIVE",
        }
        with (
            patch("accounts.views.requests.post", return_value=central_response),
            patch("accounts.views.requests.get", return_value=user_master_response) as user_master,
            patch("accounts.views._live_client_status", return_value="Active"),
        ):
            response = self.post_json("/api/admin-login/", {
                "client_id": "hotel-a",
                "username": "admin-a",
                "password": "central-password",
            })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            user_master.call_args.args[0],
            f"{settings.USER_MASTER_API_URL}user-42/",
        )

    def test_admin_login_resolves_user_when_central_login_omits_user_id(self):
        central_response = Mock(status_code=200, ok=True)
        central_response.json.return_value = {"success": True}
        user_master_response = Mock()
        user_master_response.raise_for_status.return_value = None
        user_master_response.json.return_value = [{
            "id": 42,
            "client_id": "hotel-a",
            "username": "admin-a",
            "melone_stay": True,
            "status": "ACTIVE",
        }]
        with (
            patch("accounts.views.requests.post", return_value=central_response),
            patch("accounts.views.requests.get", return_value=user_master_response) as user_master,
            patch("accounts.views._live_client_status", return_value="Active"),
        ):
            response = self.post_json("/api/admin-login/", {
                "client_id": "hotel-a",
                "username": "admin-a",
                "password": "central-password",
            })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(user_master.call_args.args[0], settings.USER_MASTER_API_URL)
        self.assertEqual(user_master.call_args.kwargs["params"], {"client_id": "hotel-a"})
        self.assertTrue(AdminAccount.objects.filter(central_user_id="42").exists())

    def test_admin_login_upserts_user_in_both_databases_without_duplicates(self):
        central_response = Mock(status_code=200, ok=True)
        central_response.json.return_value = {"user": {"id": 42}}
        user_master_response = Mock()
        user_master_response.raise_for_status.return_value = None
        user_master_response.json.return_value = {
            "id": 42,
            "client_id": "hotel-a",
            "username": "admin-a",
            "first_name": "Avery",
            "last_name": "Chen",
            "email": "avery@example.com",
            "phone_number": "+1 555 0100",
            "user_role": "ADMIN",
            "melone_stay": True,
            "status": "ACTIVE",
            "organization": "Hotel A",
        }
        with (
            patch("accounts.views.requests.post", return_value=central_response),
            patch("accounts.views.requests.get", return_value=user_master_response),
            patch("accounts.views._live_client_status", return_value="Active"),
        ):
            for _ in range(2):
                response = self.post_json("/api/admin-login/", {
                    "client_id": "hotel-a",
                    "username": "admin-a",
                    "password": "central-password",
                })
                self.assertEqual(response.status_code, 200)

        for database_alias in ("default", "live_menu"):
            users = MeloneStayUser.objects.using(database_alias)
            self.assertEqual(users.filter(client_id="hotel-a", username="admin-a").count(), 1)
            user = users.get(central_user_id="42")
            self.assertEqual(user._meta.db_table, "MELONESTAY_USER")
            self.assertEqual(user.email, "avery@example.com")
            self.assertTrue(check_password("central-password", user.password))

    def test_admin_login_rejects_central_authentication_failure(self):
        central_response = Mock(status_code=400, ok=False)
        central_response.json.return_value = {
            "success": False,
            "message": "Unknown client_id.",
        }
        with patch("accounts.views.requests.post", return_value=central_response):
            response = self.post_json("/api/admin-login/", {
                "client_id": "hotel-a",
                "username": "admin-a",
                "password": "wrong-password",
            })
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"], "Unknown client_id.")

    def test_admin_login_rejects_user_without_melone_stay_access(self):
        central_response = Mock(status_code=200, ok=True)
        central_response.json.return_value = {"user": {"id": 42}}
        user_master_response = Mock()
        user_master_response.raise_for_status.return_value = None
        user_master_response.json.return_value = {
            "id": 42,
            "client_id": "hotel-a",
            "username": "admin-a",
            "melone_stay": False,
            "status": "ACTIVE",
        }
        with (
            patch("accounts.views.requests.post", return_value=central_response),
            patch("accounts.views.requests.get", return_value=user_master_response),
        ):
            response = self.post_json("/api/admin-login/", {
                "client_id": "hotel-a",
                "username": "admin-a",
                "password": "correct-password",
            })
        self.assertEqual(response.status_code, 403)

    def test_signup_does_not_create_local_user_when_central_registration_fails(self):
        project_response = Mock()
        project_response.raise_for_status.return_value = None
        project_response.json.return_value = {"success": False}
        superuser_response = Mock()
        superuser_response.raise_for_status.return_value = None
        superuser_response.json.return_value = {"status": "active"}
        central_response = Mock(status_code=503, ok=False)
        central_response.json.return_value = {"error": "Service unavailable"}
        with (
            patch(
                "accounts.views.requests.get",
                side_effect=[project_response, superuser_response],
            ),
            patch("accounts.views.requests.post", return_value=central_response),
        ):
            response = self.post_json("/api/signup/", {
                "email": "new-hotel@example.com",
                "organizationName": "New Hotel",
                "username": "new-admin",
                "password": "signup-password",
            })
        self.assertEqual(response.status_code, 503)
        self.assertEqual(AdminAccount.objects.count(), 0)

    def test_signup_persists_user_to_both_databases(self):
        project_response = Mock()
        project_response.raise_for_status.return_value = None
        project_response.json.return_value = {"success": False}
        superuser_response = Mock()
        superuser_response.raise_for_status.return_value = None
        superuser_response.json.return_value = {"status": "active"}
        central_response = Mock(status_code=201, ok=True)
        central_response.json.return_value = {
            "success": True,
            "data": {"id": 77},
        }
        with (
            patch(
                "accounts.views.requests.get",
                side_effect=[project_response, superuser_response],
            ),
            patch("accounts.views.requests.post", return_value=central_response),
        ):
            response = self.post_json("/api/signup/", {
                "email": "new-hotel@example.com",
                "organizationName": "New Hotel",
                "username": "new-admin",
                "password": "signup-password",
            })

        self.assertEqual(response.status_code, 201)
        for database_alias in ("default", "live_menu"):
            user = MeloneStayUser.objects.using(database_alias).get(
                client_id="new-hotel@example.com",
                username="new-admin",
            )
            self.assertEqual(user.central_user_id, "77")
            self.assertTrue(check_password("signup-password", user.password))

    def test_superuser_only_api_rejects_admin_token(self):
        token = issue_access_token(
            subject="admin-a",
            role="admin",
            client_id="hotel-a",
        )
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        response = self.client.get("/api/list-admins/")
        self.assertEqual(response.status_code, 403)

    def test_protected_api_rejects_missing_and_invalid_token(self):
        missing = self.client.get("/api/list-admins/")
        self.client.defaults["HTTP_AUTHORIZATION"] = "Bearer invalid"
        invalid = self.client.get("/api/list-admins/")
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(invalid.status_code, 401)

    def test_superuser_login_issues_superuser_jwt(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "username": "root",
            "password": "root-password",
            "status": "active",
            "project_name": "Melone Stay",
        }
        with patch("accounts.views.requests.get", return_value=response):
            result = self.post_json("/api/superuser-login/", {
                "username": "root",
                "password": "root-password",
            })
        self.assertEqual(result.status_code, 200)
        claims = jwt.decode(
            result.json()["token"],
            settings.JWT_SECRET_KEY,
            algorithms=["HS256"],
            audience="melonestay-api",
            issuer="melonestay",
        )
        self.assertEqual(claims["role"], "superuser")

    def test_admin_credentials_are_not_returned_by_superuser_listing(self):
        self.make_admin()
        token = issue_access_token(subject="root", role="superuser")
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        with patch("accounts.views._fetch_project_data", return_value=None):
            response = self.client.get("/api/list-admins/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("password", response.json()["admins"][0])

    def test_superuser_can_create_admin_with_hashed_password(self):
        token = issue_access_token(subject="root", role="superuser")
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        response = self.post_json("/api/create-admin/", {
            "client_id": "hotel-b",
            "customer_name": "Hotel B",
            "license_key": "license-b",
            "package": "Standard",
            "username": "admin-b",
            "password": "new-password",
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(check_password("new-password", AdminAccount.objects.get(username="admin-b").password))
        for database_alias in ("default", "live_menu"):
            user = MeloneStayUser.objects.using(database_alias).get(
                client_id="hotel-b",
                username="admin-b",
            )
            self.assertIsNone(user.central_user_id)
            self.assertTrue(check_password("new-password", user.password))

    def test_central_user_master_creation_persists_melonestay_user_to_both_databases(self):
        token = issue_access_token(
            subject="admin-a",
            role="admin",
            client_id="hotel-a",
        )
        self.client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        central_response = Mock(status_code=201)
        central_response.json.return_value = {
            "id": 88,
            "client_id": "hotel-a",
            "username": "new-user",
            "melone_stay": True,
            "status": "ACTIVE",
        }
        with patch("accounts.views.requests.post", return_value=central_response):
            response = self.post_json("/api/user-master/", {
                "username": "new-user",
                "email": "new-user@example.com",
                "password": "new-user-password",
                "melone_stay": True,
            })

        self.assertEqual(response.status_code, 201)
        for database_alias in ("default", "live_menu"):
            user = MeloneStayUser.objects.using(database_alias).get(
                client_id="hotel-a",
                username="new-user",
            )
            self.assertEqual(user.central_user_id, "88")
            self.assertTrue(check_password("new-user-password", user.password))
