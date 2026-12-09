import json
import logging
from urllib.parse import quote

from django.http import JsonResponse
from django.views.decorators.http import require_POST, require_GET
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import DatabaseError, IntegrityError, connections, transaction
import requests
import urllib3

# Disable SSL warnings for development
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

from .authentication import issue_access_token, require_jwt, get_tenant_client_id
from .models import AdminAccount, MeloneStayUser

logger = logging.getLogger(__name__)


def _fetch_project_data():
    try:
        api_response = requests.get(
            settings.PROJECT_API_URL,
            timeout=settings.PROJECT_API_TIMEOUT,
            verify=False  # Disable SSL verification for development
        )
        api_response.raise_for_status()
        return api_response.json().get("customers", [])
    except (requests.exceptions.RequestException, ValueError):
        return None


def _live_client_status(client_id):
    customers = _fetch_project_data()
    if customers is None:
        return None
    for customer in customers:
        if customer.get("client_id", "").strip() == client_id:
            return customer.get("status", "").strip()
    return ""


def _sync_admin_status(admin, live_status):
    if live_status and live_status != admin.status:
        admin.status = live_status
        admin.save(update_fields=["status"])
    return admin.status


def _central_login_user_id(login_data):
    candidates = [login_data]
    while candidates:
        candidate = candidates.pop(0)
        if not isinstance(candidate, dict):
            continue
        for key in (
            "id",
            "user_id",
            "userId",
            "user_master_id",
            "userMasterId",
            "pk",
        ):
            user_id = candidate.get(key)
            if isinstance(user_id, int) and not isinstance(user_id, bool):
                return str(user_id)
            if isinstance(user_id, str) and user_id.strip():
                return user_id.strip()
        for key in ("data", "user", "profile", "result", "user_master", "userMaster"):
            nested = candidate.get(key)
            if isinstance(nested, dict):
                candidates.append(nested)
    return None


def _central_login_message(data, fallback):
    for key in ("message", "error", "detail"):
        message = data.get(key)
        if isinstance(message, str) and message.strip():
            return message.strip()
    return fallback


def _central_text(user_data, *keys):
    for key in keys:
        value = user_data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _upsert_central_user(user_data, central_user_id, password):
    client_id = str(user_data["client_id"]).strip()
    username = str(user_data["username"]).strip()
    email = _central_text(user_data, "email")
    first_name = _central_text(user_data, "first_name")
    last_name = _central_text(user_data, "last_name")
    full_name = " ".join(part for part in (first_name, last_name) if part)
    customer_name = (
        _central_text(user_data, "organization", "customer_name")
        or full_name
        or username
    )[:200]

    with transaction.atomic():
        admin = AdminAccount.objects.select_for_update().filter(
            central_user_id=central_user_id,
        ).first()
        if admin is None:
            admin = AdminAccount.objects.select_for_update().filter(
                client_id=client_id,
                username=username,
            ).first()
        if admin is None and email:
            admin = AdminAccount.objects.select_for_update().filter(
                username=username,
                email=email,
            ).first()
        if admin is None and email:
            admin = AdminAccount.objects.select_for_update().filter(
                username=username,
                client_id=email,
            ).first()

        if admin is None:
            username_owner = AdminAccount.objects.select_for_update().filter(
                username=username,
            ).first()
            if username_owner:
                raise ValueError("This username is already linked to another local account.")
            admin = AdminAccount(
                client_id=client_id,
                customer_name=customer_name,
                license_key="",
                package="Standard",
                module_name="Melone Stay",
                expiry_date="",
                status="ACTIVE",
                username=username,
                password="",
            )
        elif admin.central_user_id not in (None, central_user_id):
            raise ValueError("This Central Master user is already linked to another local account.")

        if AdminAccount.objects.filter(username=username).exclude(pk=admin.pk).exists():
            raise ValueError("This username is already linked to another local account.")

        admin.central_user_id = central_user_id
        admin.client_id = client_id
        admin.username = username
        admin.customer_name = customer_name
        admin.module_name = admin.module_name or "Melone Stay"
        admin.package = admin.package or "Standard"
        admin.status = _central_text(user_data, "status") or "ACTIVE"
        admin.password = make_password(password)
        admin.first_name = first_name
        admin.last_name = last_name
        admin.email = email[:254]
        admin.phone_number = _central_text(user_data, "phone_number", "phone")[:32]
        admin.user_role = _central_text(user_data, "user_role")[:50]
        admin.is_main_admin = user_data.get("is_main_admin") is True
        admin.melone_stay = user_data.get("melone_stay") is True
        admin.city = _central_text(user_data, "city")[:100]
        admin.country = _central_text(user_data, "country")[:100]
        admin.address = _central_text(user_data, "address")[:500]
        admin.save()

    return admin


def _upsert_melonestay_user(user_data, central_user_id, password, database_alias):
    client_id = str(user_data["client_id"]).strip()
    username = str(user_data["username"]).strip()
    central_user_id = str(central_user_id).strip() if central_user_id else None
    user_manager = MeloneStayUser.objects.using(database_alias)

    with transaction.atomic(using=database_alias):
        user = None
        if central_user_id:
            user = user_manager.select_for_update().filter(
                central_user_id=central_user_id,
            ).first()
        if user is None:
            user = user_manager.select_for_update().filter(
                client_id=client_id,
                username=username,
            ).first()
        if (
            user is not None
            and central_user_id
            and user.central_user_id not in (None, central_user_id)
        ):
            raise ValueError("This username is already linked to another Central Master user.")
        is_new_user = user is None
        if user is None:
            user = MeloneStayUser(
                central_user_id=central_user_id,
                client_id=client_id,
                username=username,
            )

        if central_user_id:
            user.central_user_id = central_user_id
        user.client_id = client_id
        user.username = username
        if password:
            user.password = make_password(password)
        elif is_new_user:
            user.password = make_password(None)
        user.first_name = _central_text(user_data, "first_name")
        user.last_name = _central_text(user_data, "last_name")
        user.organization = _central_text(
            user_data,
            "organization",
            "customer_name",
        )[:200]
        user.email = _central_text(user_data, "email")[:254]
        user.phone_number = _central_text(user_data, "phone_number", "phone")[:32]
        user.user_role = _central_text(user_data, "user_role")[:50]
        user.status = _central_text(user_data, "status") or "ACTIVE"
        user.is_main_admin = user_data.get("is_main_admin") is True
        user.melone_stay = user_data.get("melone_stay") is True
        user.city = _central_text(user_data, "city")[:100]
        user.country = _central_text(user_data, "country")[:100]
        user.address = _central_text(user_data, "address")[:500]
        user.save(using=database_alias)

    return user


def _persist_melonestay_user_to_both_databases(user_data, central_user_id, password):
    default_database = connections["default"].settings_dict
    live_menu_database = connections["live_menu"].settings_dict
    same_database = all(
        default_database.get(key) == live_menu_database.get(key)
        for key in ("ENGINE", "NAME", "HOST", "PORT", "OPTIONS")
    )
    if (
        same_database
        and not (
            default_database["ENGINE"] == "django.db.backends.sqlite3"
            and default_database["NAME"] == ":memory:"
        )
    ):
        database_aliases = ("default",)
    else:
        database_aliases = ("default", "live_menu")

    with transaction.atomic(using="default"):
        for database_alias in database_aliases:
            _upsert_melonestay_user(
                user_data,
                central_user_id,
                password,
                database_alias,
            )


@require_POST
def superuser_login(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    username = str(body.get("username", "")).strip()
    password = body.get("password", "")

    if not username or not isinstance(password, str) or not password:
        return JsonResponse({"error": "Username and password are required"}, status=400)

    try:
        api_response = requests.get(
            settings.SUPERUSER_API_URL,
            timeout=settings.SUPERUSER_API_TIMEOUT,
        )
        api_response.raise_for_status()
    except requests.exceptions.RequestException:
        return JsonResponse(
            {"error": "Service unavailable. Please try again."},
            status=503,
        )

    try:
        api_data = api_response.json()
    except ValueError:
        return JsonResponse(
            {"error": "Service unavailable. Please try again."},
            status=503,
        )

    api_username = api_data.get("username", "")
    api_password = api_data.get("password", "")
    api_status = api_data.get("status", "")

    if api_status != "active":
        return JsonResponse(
            {"error": "Account is not active"},
            status=403,
        )

    if username == api_username and password == api_password:
        return JsonResponse({
            "success": True,
            "username": api_data.get("username", ""),
            "project_name": api_data.get("project_name", ""),
            "token": issue_access_token(
                subject=api_data.get("username", ""),
                role="superuser",
            ),
        })
    else:
        return JsonResponse(
            {"error": "Invalid credentials"},
            status=401,
        )


@require_POST
@require_jwt("superuser")
def fetch_client(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    client_id = str(body.get("client_id", "")).strip()
    if not client_id:
        return JsonResponse({"error": "Gmail is required"}, status=400)

    try:
        api_response = requests.get(
            settings.PROJECT_API_URL,
            timeout=settings.PROJECT_API_TIMEOUT,
            verify=False  # Disable SSL verification for development
        )
        api_response.raise_for_status()
    except requests.exceptions.RequestException:
        return JsonResponse(
            {"error": "Failed to connect to project API. Please try again."},
            status=503,
        )

    try:
        api_data = api_response.json()
    except ValueError:
        return JsonResponse(
            {"error": "Invalid response from project API."},
            status=503,
        )

    if not api_data.get("success"):
        return JsonResponse(
            {"error": "Project API returned an error."},
            status=502,
        )

    customers = api_data.get("customers", [])
    matched = None
    for customer in customers:
        if customer.get("client_id", "").strip() == client_id:
            matched = customer
            break

    if not matched:
        return JsonResponse(
            {"error": f"No customer found with Gmail: {client_id}"},
            status=404,
        )

    license_validity = matched.get("license_validity", {})
    modules = matched.get("modules", [])
    module_name = modules[0].get("module_name", "") if modules else ""

    return JsonResponse({
        "success": True,
        "customer": {
            "client_id": matched.get("client_id", ""),
            "customer_name": matched.get("customer_name", ""),
            "license_key": matched.get("license_key", ""),
            "package": matched.get("package", ""),
            "module_name": module_name,
            "expiry_date": license_validity.get("expiry_date", ""),
            "status": matched.get("status", ""),
        },
    })


@require_POST
@require_jwt("superuser")
def create_admin(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    client_id = str(body.get("client_id", "")).strip()
    customer_name = str(body.get("customer_name", "")).strip()
    license_key = str(body.get("license_key", "")).strip()
    package = str(body.get("package", "")).strip()
    module_name = str(body.get("module_name", "")).strip()
    expiry_date = str(body.get("expiry_date", "")).strip()
    status_val = str(body.get("status", "Active")).strip()
    username = str(body.get("username", "")).strip()
    password = body.get("password", "")

    if not all([client_id, customer_name, license_key, username]) or not isinstance(password, str) or not password:
        return JsonResponse({"error": "All required fields must be filled"}, status=400)

    if AdminAccount.objects.filter(username=username).exists():
        return JsonResponse({"error": "Username already exists"}, status=409)

    if AdminAccount.objects.filter(client_id=client_id).exists():
        return JsonResponse(
            {"error": "An admin already exists for this Gmail"},
            status=409,
        )

    # Admin created by superuser - NOT a demo user
    try:
        with transaction.atomic():
            admin = AdminAccount.objects.create(
                client_id=client_id,
                customer_name=customer_name,
                license_key=license_key,
                package=package,
                module_name=module_name,
                expiry_date=expiry_date,
                status=status_val,
                username=username,
                password=make_password(password),
                is_demo_user=False,  # Explicitly mark as admin-created
            )
            _persist_melonestay_user_to_both_databases(
                {
                    "client_id": client_id,
                    "customer_name": customer_name,
                    "username": username,
                    "status": status_val,
                    "melone_stay": True,
                },
                None,
                password,
            )
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=409)
    except IntegrityError:
        logger.exception("Could not save newly created Melone Stay admin")
        return JsonResponse(
            {"error": "Could not save your user details to both databases."},
            status=500,
        )
    except DatabaseError:
        logger.exception("Database unavailable while saving newly created Melone Stay admin")
        return JsonResponse(
            {"error": "Could not save your user details to both databases."},
            status=503,
        )

    return JsonResponse({
        "success": True,
        "admin": {
            "id": admin.id,
            "username": admin.username,
            "customer_name": admin.customer_name,
            "client_id": admin.client_id,
            "package": admin.package,
        },
    })


@require_POST
def admin_login(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    client_id = str(body.get("client_id", "")).strip()
    username = str(body.get("username", "")).strip()
    password = body.get("password", "")

    if not client_id or not username or not isinstance(password, str) or not password:
        return JsonResponse(
            {"error": "Client ID, username and password are required"},
            status=400,
        )

    try:
        central_response = requests.post(
            settings.USER_LOGIN_API_URL,
            json={
                "client_id": client_id,
                "username": username,
                "password": password,
                "project": "melone_stay",
            },
            headers={"Content-Type": "application/json"},
            timeout=settings.USER_LOGIN_API_TIMEOUT,
        )
    except requests.exceptions.RequestException as error:
        logger.error("Central user login request failed: %s", error)
        return JsonResponse(
            {"error": "Central login service is unavailable. Please try again."},
            status=503,
        )

    try:
        central_data = central_response.json()
    except ValueError:
        logger.error("Central user login returned invalid JSON (%s)", central_response.status_code)
        return JsonResponse(
            {"error": "Central login service returned an invalid response."},
            status=502,
        )

    if not isinstance(central_data, dict):
        return JsonResponse(
            {"error": "Central login service returned an invalid response."},
            status=502,
        )

    if central_response.status_code >= 500:
        return JsonResponse(
            {"error": "Central login service is unavailable. Please try again."},
            status=503,
        )

    if not central_response.ok or central_data.get("success") is False:
        return JsonResponse(
            {"error": _central_login_message(central_data, "Invalid credentials")},
            status=401,
        )

    central_user_id = _central_login_user_id(central_data)
    if central_user_id:
        user_master_url = (
            f"{settings.USER_MASTER_API_URL.rstrip('/')}/"
            f"{quote(central_user_id, safe='')}/"
        )
        user_master_params = None
    else:
        logger.info(
            "Central user login response omitted User Master ID; resolving by client_id and username"
        )
        user_master_url = settings.USER_MASTER_API_URL
        user_master_params = {"client_id": client_id}

    try:
        user_master_response = requests.get(
            user_master_url,
            params=user_master_params,
            headers={"Accept": "application/json"},
            timeout=settings.USER_MASTER_API_TIMEOUT,
        )
        user_master_response.raise_for_status()
        user_master_data = user_master_response.json()
    except requests.exceptions.RequestException as error:
        logger.error("Central User Master lookup failed: %s", error)
        return JsonResponse(
            {"error": "Could not verify the account with Central User Master."},
            status=503,
        )
    except ValueError:
        logger.error("Central User Master returned invalid JSON")
        return JsonResponse(
            {"error": "Central User Master returned an invalid response."},
            status=502,
        )

    if isinstance(user_master_data, list):
        matching_users = [
            user
            for user in user_master_data
            if (
                isinstance(user, dict)
                and str(user.get("client_id", "")).strip() == client_id
                and str(user.get("username", "")).strip() == username
            )
        ]
        if len(matching_users) != 1:
            logger.error(
                "Could not uniquely resolve Central User Master record for authenticated user"
            )
            return JsonResponse(
                {"error": "Could not verify the account with Central User Master."},
                status=502,
            )
        user_master_data = matching_users[0]

    if isinstance(user_master_data, dict):
        for key in ("data", "user", "result"):
            if isinstance(user_master_data.get(key), dict):
                user_master_data = user_master_data[key]
                break

    if not isinstance(user_master_data, dict):
        return JsonResponse(
            {"error": "Central User Master returned an invalid user record."},
            status=502,
        )

    master_user_id = _central_login_user_id(user_master_data)
    if not central_user_id:
        central_user_id = master_user_id
    if not central_user_id:
        logger.error("Central User Master record did not include a User Master ID")
        return JsonResponse(
            {"error": "Central User Master returned incomplete user information."},
            status=502,
        )
    if master_user_id is not None and master_user_id != central_user_id:
        return JsonResponse({"error": "Invalid credentials"}, status=401)

    if (
        str(user_master_data.get("client_id", "")).strip() != client_id
        or str(user_master_data.get("username", "")).strip() != username
    ):
        return JsonResponse({"error": "Invalid credentials"}, status=401)

    if user_master_data.get("melone_stay") is not True:
        return JsonResponse(
            {"error": "This account does not have access to Melone Stay."},
            status=403,
        )

    if str(user_master_data.get("status", "")).strip().upper() != "ACTIVE":
        return JsonResponse(
            {"error": "Your account is inactive. Please contact the administrator."},
            status=403,
        )

    try:
        admin = _upsert_central_user(user_master_data, central_user_id, password)
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=409)
    except IntegrityError:
        logger.exception("Could not save Central Master user locally")
        return JsonResponse(
            {"error": "Could not save your Melone Stay account. Please try again."},
            status=500,
        )

    # ── 1. Pull live data from Project Activation API ─────────────────
    live_status = _live_client_status(client_id)
    # If API fails or user not found, use database status
    if live_status is None or live_status == "":
        current_status = admin.status
        logger.info(f"Using database status for {username}: {current_status}")
    else:
        current_status = _sync_admin_status(admin, live_status)
        logger.info(f"Using live API status for {username}: {current_status}")

    # ── 2. Resolve expiry_date ─────────────────────────────────────────
    # Use DB value first; fall back to live API if we can expand _fetch_project_data
    expiry_date = admin.expiry_date.strip() if admin.expiry_date else ""

    # ── 3. Check license expiry BEFORE the generic inactive check ──────
    # Expired accounts on the Project API often come back as "Inactive",
    # so we must detect the expiry date first to show the correct page.
    from datetime import date, datetime

    if expiry_date:
        try:
            expiry = datetime.strptime(expiry_date, "%Y-%m-%d").date()
            if expiry < date.today():
                return JsonResponse(
                    {
                        "error": "License expired",
                        "license_expired": True,
                        "expiry_date": expiry_date,
                        "customer_name": admin.customer_name,
                    },
                    status=403,
                )
        except ValueError:
            pass  # unrecognised date format — fall through to status check

    # ── 4. If status is non-active AND expiry_date is empty or missing, ─
    # treat as license expired (Project API returns Inactive for expired)
    if current_status.lower() not in ("active",):
        # Try to get expiry/is_expired from the live API customer record
        customers = _fetch_project_data()
        live_expiry = ""
        is_expired_flag = False
        if customers:
            for c in customers:
                if c.get("client_id", "").strip() == client_id:
                    validity = c.get("license_validity") or {}
                    live_expiry = validity.get("expiry_date", "")
                    is_expired_flag = bool(validity.get("is_expired", False))
                    break

        # Use is_expired flag from API (most reliable)
        if is_expired_flag:
            if live_expiry and admin.expiry_date != live_expiry:
                admin.expiry_date = live_expiry
                admin.save(update_fields=["expiry_date"])
            return JsonResponse(
                {
                    "error": "License expired",
                    "license_expired": True,
                    "expiry_date": live_expiry or expiry_date,
                    "customer_name": admin.customer_name,
                },
                status=403,
            )

        # Also check expiry_date manually as fallback
        if live_expiry:
            try:
                expiry = datetime.strptime(live_expiry, "%Y-%m-%d").date()
                if expiry < date.today():
                    if admin.expiry_date != live_expiry:
                        admin.expiry_date = live_expiry
                        admin.save(update_fields=["expiry_date"])
                    return JsonResponse(
                        {
                            "error": "License expired",
                            "license_expired": True,
                            "expiry_date": live_expiry,
                            "customer_name": admin.customer_name,
                        },
                        status=403,
                    )
            except ValueError:
                pass

        # Genuinely inactive (not expired) — show inactive message
        return JsonResponse(
            {"error": "Your account is inactive. Please contact the administrator."},
            status=403,
        )

    try:
        _persist_melonestay_user_to_both_databases(
            user_master_data,
            central_user_id,
            password,
        )
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=409)
    except IntegrityError:
        logger.exception("Could not save Central Master user to both databases")
        return JsonResponse(
            {"error": "Could not save your user details to both databases."},
            status=500,
        )
    except DatabaseError:
        logger.exception("Database unavailable while saving Central Master user")
        return JsonResponse(
            {"error": "Could not save your user details to both databases."},
            status=503,
        )

    return JsonResponse({
        "success": True,
        "admin": {
            "id": admin.id,
            "username": admin.username,
            "client_id": admin.client_id,
            "customer_name": admin.customer_name,
            "package": admin.package,
            "module_name": admin.module_name,
            "expiry_date": admin.expiry_date,
        },
        "token": issue_access_token(
            subject=admin.username,
            role="admin",
            client_id=admin.client_id,
        ),
    })


@require_GET
@require_jwt("admin")
def check_member_status(request):
    client_id = request.jwt_claims["client_id"]
    username = request.jwt_claims["sub"]
    requested_client_id = request.GET.get("client_id", "").strip()
    requested_username = request.GET.get("username", "").strip()
    if requested_client_id and requested_client_id != client_id:
        return JsonResponse({"error": "You are not authorized to access this account"}, status=403)
    if requested_username and requested_username != username:
        return JsonResponse({"error": "You are not authorized to access this account"}, status=403)

    try:
        admin = AdminAccount.objects.get(client_id=client_id, username=username)
    except AdminAccount.DoesNotExist:
        return JsonResponse({"error": "Admin not found"}, status=404)

    live_status = _live_client_status(admin.client_id)
    current_status = _sync_admin_status(admin, live_status or admin.status)

    return JsonResponse({
        "active": current_status.lower() == "active",
        "status": current_status,
    })


@require_GET
@require_jwt("superuser")
def list_admins(request):
    # Only show admin-created users (NOT demo/signup users)
    admins = AdminAccount.objects.filter(is_demo_user=False).order_by("-created_at")

    customers = _fetch_project_data()
    status_by_client = {}
    if customers is not None:
        for customer in customers:
            status_by_client[customer.get("client_id", "").strip()] = customer.get("status", "").strip()

    data = []
    for a in admins:
        live_status = status_by_client.get(a.client_id)
        if live_status:
            _sync_admin_status(a, live_status)
            a.refresh_from_db()
        data.append({
            "id": a.id,
            "client_id": a.client_id,
            "customer_name": a.customer_name,
            "license_key": a.license_key,
            "package": a.package,
            "module_name": a.module_name,
            "expiry_date": a.expiry_date,
            "status": a.status,
            "username": a.username,
            "created_at": a.created_at.strftime("%Y-%m-%d %H:%M"),
        })
    return JsonResponse({"success": True, "admins": data})


@require_POST
@require_jwt("superuser")
def delete_admin(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    admin_id = body.get("id")
    password = body.get("password", "")

    if not admin_id:
        return JsonResponse({"error": "Admin ID is required"}, status=400)

    if not password:
        return JsonResponse({"error": "Superuser password is required"}, status=400)

    try:
        api_response = requests.get(
            settings.SUPERUSER_API_URL,
            timeout=settings.SUPERUSER_API_TIMEOUT,
        )
        api_response.raise_for_status()
        api_data = api_response.json()
    except (requests.exceptions.RequestException, ValueError):
        return JsonResponse(
            {"error": "Service unavailable. Please try again."},
            status=503,
        )

    if api_data.get("status") != "active" or api_data.get("password") != password:
        return JsonResponse({"error": "Invalid superuser password"}, status=401)

    try:
        admin = AdminAccount.objects.get(id=admin_id)
    except AdminAccount.DoesNotExist:
        return JsonResponse({"error": "Admin not found"}, status=404)

    admin.delete()
    return JsonResponse({"success": True})


@require_POST
@require_jwt("superuser")
def edit_admin(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    admin_id = body.get("id")
    new_username = str(body.get("username", "")).strip()
    new_password = body.get("password", "")
    superuser_password = body.get("superuser_password", "")

    if not admin_id:
        return JsonResponse({"error": "Admin ID is required"}, status=400)

    if not new_username:
        return JsonResponse({"error": "Username is required"}, status=400)

    if not isinstance(new_password, str) or not isinstance(superuser_password, str) or not superuser_password:
        return JsonResponse({"error": "Superuser password is required"}, status=400)

    try:
        api_response = requests.get(
            settings.SUPERUSER_API_URL,
            timeout=settings.SUPERUSER_API_TIMEOUT,
        )
        api_response.raise_for_status()
        api_data = api_response.json()
    except (requests.exceptions.RequestException, ValueError):
        return JsonResponse(
            {"error": "Service unavailable. Please try again."},
            status=503,
        )

    if api_data.get("status") != "active" or api_data.get("password") != superuser_password:
        return JsonResponse({"error": "Invalid superuser password"}, status=401)

    try:
        admin = AdminAccount.objects.get(id=admin_id)
    except AdminAccount.DoesNotExist:
        return JsonResponse({"error": "Admin not found"}, status=404)

    if AdminAccount.objects.filter(username=new_username).exclude(id=admin_id).exists():
        return JsonResponse({"error": "Username already exists"}, status=409)

    admin.username = new_username
    update_fields = ["username"]
    if new_password:
        admin.password = make_password(new_password)
        update_fields.append("password")
    admin.save(update_fields=update_fields)

    return JsonResponse({"success": True})


@require_POST
def signup(request):
    """
    Complete signup flow integrating:
    1. Google Authentication data
    2. User details from frontend form
    3. Project Activation API
    4. Superuser API
    5. User Master API
    """
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    # Extract form data from frontend
    email = str(body.get("email", "")).strip()
    organization_name = str(body.get("organizationName", "")).strip()
    city = str(body.get("city", "")).strip()
    country = str(body.get("country", "")).strip()
    phone_number = str(body.get("phoneNumber", "")).strip()
    address = str(body.get("address", "")).strip()
    username = str(body.get("username", "")).strip()
    password = body.get("password", "")
    financial_year = str(body.get("financialYear", "")).strip()

    # Validate required fields
    if not all([email, organization_name, username]) or not isinstance(password, str) or not password:
        logger.warning(f"Signup validation failed for email: {email}")
        return JsonResponse({
            "error": "Email, organization name, username and password are required"
        }, status=400)

    # Check if user already exists
    if AdminAccount.objects.filter(username=username).exists():
        logger.warning(f"Signup attempt with existing username: {username}")
        return JsonResponse({"error": "Username already exists"}, status=409)
    
    if AdminAccount.objects.filter(client_id=email).exists():
        logger.warning(f"Signup attempt with existing email: {email}")
        return JsonResponse({
            "error": "An account with this email already exists"
        }, status=409)

    logger.info(f"Starting signup process for email: {email}, username: {username}")

    # Initialize default values
    license_key = ""
    package = "Platinum"
    module_name = "Melone Stay"
    expiry_date = ""
    status = "Active"

    # Step 1: Call Project Activation API to validate/get customer data (non-blocking)
    try:
        logger.debug("Calling Project Activation API...")
        project_response = requests.get(
            settings.PROJECT_API_URL,
            timeout=settings.PROJECT_API_TIMEOUT,
            verify=False  # Disable SSL verification for development
        )
        project_response.raise_for_status()
        project_data = project_response.json()
        logger.info("Project Activation API call successful")

        if project_data.get("success"):
            # Find customer data by email (client_id)
            customers = project_data.get("customers", [])
            customer_data = None
            for customer in customers:
                if customer.get("client_id", "").strip() == email:
                    customer_data = customer
                    logger.info(f"Found existing customer data for email: {email}")
                    break

            # If customer exists, use their data
            if customer_data:
                license_key = customer_data.get("license_key", "")
                package = customer_data.get("package", "Platinum")
                modules = customer_data.get("modules", [])
                module_name = modules[0].get("module_name", "") if modules else "Melone Stay"
                license_validity = customer_data.get("license_validity", {})
                expiry_date = license_validity.get("expiry_date", "")
                status = customer_data.get("status", "Active")
    except Exception as e:
        logger.warning(f"Project Activation API failed (non-critical): {str(e)}")
        # Continue with default values

    # Step 2: Call Superuser API to verify system is active (non-blocking)
    superuser_active = False
    try:
        logger.debug("Calling Superuser API to verify status...")
        superuser_response = requests.get(
            settings.SUPERUSER_API_URL,
            timeout=settings.SUPERUSER_API_TIMEOUT,
            verify=False  # Disable SSL verification for development
        )
        superuser_response.raise_for_status()
        superuser_data = superuser_response.json()
        superuser_active = superuser_data.get("status") == "active"
        logger.info(f"Superuser API status check successful: active={superuser_active}")
    except Exception as e:
        logger.warning(f"Superuser API check failed (non-critical): {str(e)}")
        # Continue anyway - don't block signup if superuser API is down
        superuser_active = True  # Allow signup to proceed

    # Step 3: Call User Master API to register user in central system (non-blocking)
    user_master_payload = {
        "name": username,
        "email": email,
        "phone": phone_number,
        "organization": organization_name,
        "city": city,
        "country": country,
        "address": address,
        "melone_stay": True,
        "live_menu": False,
        "inventory": False,
        "qr_menu": False,
        "pos": False,
        "delivery": False,
        "aggregator": False,
        "table_booking": False,
        "feedback": False,
        "analytics": False
    }
    
    try:
        logger.debug("Registering user with Central User Master...")
        user_master_response = requests.post(
            settings.USER_MASTER_API_URL,
            json=user_master_payload,
            headers={"Content-Type": "application/json"},
            timeout=settings.USER_MASTER_API_TIMEOUT,
        )
    except requests.exceptions.RequestException as error:
        logger.error("Central User Master registration failed: %s", error)
        return JsonResponse(
            {"error": "Central User Master is unavailable. Please try again."},
            status=503,
        )

    try:
        user_master_data = user_master_response.json()
    except ValueError:
        logger.error("Central User Master registration returned invalid JSON")
        return JsonResponse(
            {"error": "Central User Master returned an invalid response."},
            status=502,
        )

    if (
        not user_master_response.ok
        or not isinstance(user_master_data, dict)
        or user_master_data.get("success") is not True
    ):
        error = (
            _central_login_message(user_master_data, "Central User Master registration failed.")
            if isinstance(user_master_data, dict)
            else "Central User Master registration failed."
        )
        status_code = 503 if user_master_response.status_code >= 500 else 502
        if user_master_response.status_code == 409:
            status_code = 409
        return JsonResponse({"error": error}, status=status_code)

    # Step 4: Create admin account in local database
    try:
        with transaction.atomic():
            logger.debug("Creating local admin account...")
            
            # Truncate financial_year to 20 characters to prevent database errors
            financial_year_truncated = financial_year[:20] if financial_year else ""
            
            # Log all field values and their lengths for debugging
            logger.debug(f"Field values: client_id={email} (len={len(email)}), "
                        f"customer_name={organization_name} (len={len(organization_name)}), "
                        f"license_key={license_key} (len={len(license_key)}), "
                        f"package={package} (len={len(package)}), "
                        f"module_name={module_name} (len={len(module_name)}), "
                        f"expiry_date={expiry_date} (len={len(expiry_date)}), "
                        f"status={status} (len={len(status)}), "
                        f"username={username} (len={len(username)}), "
                        f"financial_year={financial_year_truncated} (len={len(financial_year_truncated)}) [original: {financial_year}]")
            
            # Mark signup users as demo users
            admin = AdminAccount.objects.create(
                client_id=email,
                customer_name=organization_name,
                license_key=license_key,
                package=package,
                module_name=module_name,
                expiry_date=expiry_date,
                status=status,
                username=username,
                password=make_password(password),
                is_demo_user=True,  # Mark as demo/signup user
                financial_year=financial_year_truncated,  # Store truncated financial year
                email=email,
                phone_number=phone_number[:32],
                city=city[:100],
                country=country[:100],
                address=address[:500],
                melone_stay=True,
            )

            signup_user_data = dict(user_master_data)
            signup_user_data.update({
                "client_id": email,
                "username": username,
                "organization": organization_name,
                "email": email,
                "phone_number": phone_number,
                "city": city,
                "country": country,
                "address": address,
                "status": status,
                "melone_stay": True,
            })
            _persist_melonestay_user_to_both_databases(
                signup_user_data,
                _central_login_user_id(user_master_data),
                password,
            )

            logger.info(f"Signup completed successfully for username: {username}, id: {admin.id}")

            return JsonResponse({
                "success": True,
                "message": "Account created successfully",
                "admin": {
                    "id": admin.id,
                    "username": admin.username,
                    "email": admin.client_id,
                    "customer_name": admin.customer_name,
                    "package": admin.package,
                    "module_name": admin.module_name,
                    "expiry_date": admin.expiry_date,
                    "status": admin.status,
                },
            }, status=201)
    except ValueError as error:
        logger.exception("Could not save newly signed-up Melone Stay user")
        return JsonResponse({"error": str(error)}, status=409)
    except IntegrityError:
        logger.exception("Could not save newly signed-up Melone Stay user")
        return JsonResponse(
            {"error": "Could not save your user details to both databases."},
            status=500,
        )
    except DatabaseError:
        logger.exception("Database unavailable while saving newly signed-up Melone Stay user")
        return JsonResponse(
            {"error": "Could not save your user details to both databases."},
            status=503,
        )
    except Exception as e:
        logger.exception(f"Failed to create admin account: {str(e)}")
        return JsonResponse({
            "error": "Failed to create account",
            "details": str(e)
        }, status=500)



@require_GET
def superuser_credentials(request):
    """
    Return superuser username/password from the external Superuser API.
    Used by the signup Done step to display credentials to the new user.
    """
    try:
        api_response = requests.get(
            settings.SUPERUSER_API_URL,
            timeout=settings.SUPERUSER_API_TIMEOUT,
            verify=False  # Disable SSL verification for development
        )
        api_response.raise_for_status()
        data = api_response.json()
    except (requests.exceptions.RequestException, ValueError):
        return JsonResponse({"success": False, "error": "Could not fetch superuser credentials"}, status=503)

    if data.get("status") != "active":
        return JsonResponse({"success": False, "error": "Superuser account is inactive"}, status=503)

    return JsonResponse({
        "success": True,
        "credentials": {
            "username": data.get("username", ""),
            "password": data.get("password", ""),
        },
    })


@require_GET
def activity_log_proxy(request):
    """
    Proxy endpoint for fetching activity logs from the external Activity Log Master API.
    Bypasses CORS restrictions by making the request server-side.
    """
    client_id = request.GET.get('client_id', '').strip()
    
    if not client_id:
        return JsonResponse({"error": "client_id parameter is required"}, status=400)
    
    try:
        api_url = f"https://centralmastermanagement.imcbs.com/api/activity-log-master/?client_id={client_id}"
        api_response = requests.get(
            api_url,
            timeout=10,
            verify=False  # Disable SSL verification for development
        )
        api_response.raise_for_status()
        data = api_response.json()
        return JsonResponse(data, safe=False)
    except requests.exceptions.RequestException as e:
        logger.error(f"Activity log proxy error: {str(e)}")
        return JsonResponse({"error": "Failed to fetch activity logs"}, status=503)
    except ValueError:
        return JsonResponse({"error": "Invalid response from activity log API"}, status=503)


@require_POST
def activity_log_create_proxy(request):
    """
    Proxy endpoint for creating activity logs in the external Activity Log Master API.
    Bypasses CORS restrictions by making the request server-side.
    """
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    
    # Validate required fields
    required_fields = ['client_id', 'project_name', 'username', 'action', 'description']
    for field in required_fields:
        if not body.get(field):
            return JsonResponse({"error": f"{field} is required"}, status=400)
    
    try:
        api_url = "https://centralmastermanagement.imcbs.com/api/activity-log-master/"
        api_response = requests.post(
            api_url,
            json=body,
            headers={"Content-Type": "application/json"},
            timeout=10,
            verify=False  # Disable SSL verification for development
        )
        api_response.raise_for_status()
        data = api_response.json()
        return JsonResponse(data, safe=False)
    except requests.exceptions.RequestException as e:
        logger.error(f"Activity log create proxy error: {str(e)}")
        return JsonResponse({"error": "Failed to create activity log"}, status=503)
    except ValueError:
        return JsonResponse({"error": "Invalid response from activity log API"}, status=503)


@require_GET
@require_jwt("superuser")
def list_signup_users(request):
    """
    List all users who signed up through the public signup form.
    Returns only demo users (is_demo_user=True).
    """
    try:
        # Only show signup/demo users (NOT admin-created users)
        admins = AdminAccount.objects.filter(is_demo_user=True).order_by('-id')
        users_list = [{
            "id": admin.id,
            "username": admin.username,
            "email": admin.client_id,
            "customer_name": admin.customer_name,
            "license_key": admin.license_key,
            "package": admin.package,
            "module_name": admin.module_name,
            "expiry_date": admin.expiry_date,
            "status": admin.status,
        } for admin in admins]
        
        return JsonResponse({"success": True, "users": users_list})
    except Exception as e:
        logger.exception(f"Failed to list signup users: {str(e)}")
        return JsonResponse({"success": False, "error": str(e)}, status=500)


@require_POST
@require_jwt("superuser")
def delete_demo_user(request):
    """Delete a demo user (signup user)"""
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    user_id = body.get("id")
    password = body.get("password", "")

    if not user_id:
        return JsonResponse({"error": "User ID is required"}, status=400)

    if not password:
        return JsonResponse({"error": "Superuser password is required"}, status=400)

    # Verify superuser password
    try:
        api_response = requests.get(
            settings.SUPERUSER_API_URL,
            timeout=settings.SUPERUSER_API_TIMEOUT,
        )
        api_response.raise_for_status()
        api_data = api_response.json()
    except (requests.exceptions.RequestException, ValueError):
        return JsonResponse(
            {"error": "Service unavailable. Please try again."},
            status=503,
        )

    if api_data.get("status") != "active" or api_data.get("password") != password:
        return JsonResponse({"error": "Invalid superuser password"}, status=401)

    # Find and delete the demo user
    try:
        user = AdminAccount.objects.get(id=user_id, is_demo_user=True)
    except AdminAccount.DoesNotExist:
        return JsonResponse({"error": "Demo user not found"}, status=404)

    user.delete()
    return JsonResponse({"success": True})


@require_POST
@require_jwt("superuser")
def edit_demo_user(request):
    """Edit a demo user (signup user)"""
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"error": "Invalid request body"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request body"}, status=400)

    user_id = body.get("id")
    new_username = str(body.get("username", "")).strip()
    new_password = body.get("password", "")
    superuser_password = body.get("superuser_password", "")

    if not user_id:
        return JsonResponse({"error": "User ID is required"}, status=400)

    if not new_username:
        return JsonResponse({"error": "Username is required"}, status=400)

    if not isinstance(new_password, str) or not isinstance(superuser_password, str) or not superuser_password:
        return JsonResponse({"error": "Superuser password is required"}, status=400)

    # Verify superuser password
    try:
        api_response = requests.get(
            settings.SUPERUSER_API_URL,
            timeout=settings.SUPERUSER_API_TIMEOUT,
        )
        api_response.raise_for_status()
        api_data = api_response.json()
    except (requests.exceptions.RequestException, ValueError):
        return JsonResponse(
            {"error": "Service unavailable. Please try again."},
            status=503,
        )

    if api_data.get("status") != "active" or api_data.get("password") != superuser_password:
        return JsonResponse({"error": "Invalid superuser password"}, status=401)

    # Find the demo user
    try:
        user = AdminAccount.objects.get(id=user_id, is_demo_user=True)
    except AdminAccount.DoesNotExist:
        return JsonResponse({"error": "Demo user not found"}, status=404)

    # Check if username is already taken by another user
    if AdminAccount.objects.filter(username=new_username).exclude(id=user_id).exists():
        return JsonResponse({"error": "Username already exists"}, status=409)

    # Update user
    user.username = new_username
    update_fields = ["username"]
    if new_password:
        user.password = make_password(new_password)
        update_fields.append("password")
    user.save(update_fields=update_fields)

    return JsonResponse({"success": True})

@require_jwt("admin")
def user_master_proxy(request):
    """
    Proxy for the external User Master API to avoid CORS issues.
    Supports GET (list), POST (create), PUT (replace), PATCH (partial), DELETE (remove).
    """
    base_url = settings.USER_MASTER_API_URL  # https://centralmastermanagement.imcbs.com/api/user-master/
    client_id = get_tenant_client_id(request)
    if client_id is None:
        return JsonResponse({"error": "Unauthorized"}, status=403)

    headers = {"Content-Type": "application/json"}
    timeout = settings.USER_MASTER_API_TIMEOUT

    if request.method == "GET":
        # Filter list by client_id using query param
        params = {"client_id": client_id}
        try:
            resp = requests.get(base_url, params=params, headers=headers, timeout=timeout, verify=False)
            return JsonResponse(resp.json(), safe=False, status=resp.status_code)
        except requests.exceptions.RequestException as e:
            logger.error("user_master GET error: %s", e)
            return JsonResponse({"error": "Failed to reach User Master API"}, status=503)

    if request.method == "POST":
        try:
            body = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({"error": "Invalid request body"}, status=400)
        if not isinstance(body, dict):
            return JsonResponse({"error": "Invalid request body"}, status=400)
        body["client_id"] = client_id
        try:
            resp = requests.post(base_url, json=body, headers=headers, timeout=timeout, verify=False)
        except requests.exceptions.RequestException as e:
            logger.error("user_master POST error: %s", e)
            return JsonResponse({"error": "Failed to reach User Master API"}, status=503)

        response_data = None
        if resp.status_code != 204:
            try:
                response_data = resp.json()
            except ValueError:
                if 200 <= resp.status_code < 300:
                    return JsonResponse(
                        {"error": "Central User Master returned an invalid response."},
                        status=502,
                    )
                return JsonResponse(
                    {"error": "Invalid response from User Master API"},
                    status=resp.status_code,
                )

        if 200 <= resp.status_code < 300 and body.get("melone_stay") is True:
            user_data = dict(body)
            if isinstance(response_data, dict):
                user_data.update(response_data)
            user_data["client_id"] = client_id
            user_data["username"] = _central_text(user_data, "username", "name")
            if not user_data["username"]:
                return JsonResponse(
                    {
                        "error": (
                            "Central User Master created the user, but its username "
                            "was unavailable for database synchronization."
                        )
                    },
                    status=502,
                )
            try:
                _persist_melonestay_user_to_both_databases(
                    user_data,
                    _central_login_user_id(response_data) or _central_login_user_id(body),
                    body.get("password"),
                )
            except ValueError as error:
                return JsonResponse({"error": str(error)}, status=409)
            except IntegrityError:
                logger.exception("Could not save newly created Central Master user")
                return JsonResponse(
                    {
                        "error": (
                            "Central User Master created the user, but it could not "
                            "be saved to both databases."
                        )
                    },
                    status=500,
                )
            except DatabaseError:
                logger.exception("Database unavailable while saving Central Master user")
                return JsonResponse(
                    {
                        "error": (
                            "Central User Master created the user, but it could not "
                            "be saved to both databases."
                        )
                    },
                    status=503,
                )

        if resp.status_code == 204:
            from django.http import HttpResponse
            return HttpResponse(status=204)
        return JsonResponse(response_data, safe=False, status=resp.status_code)
    if request.method in ("PUT", "PATCH"):
        # Extract pk from path: /api/user-master/<pk>/
        pk = request.resolver_match.kwargs.get("pk")
        url = f"{base_url}{pk}/" if pk else base_url
        try:
            body = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({"error": "Invalid request body"}, status=400)
        body["client_id"] = client_id
        fn = requests.put if request.method == "PUT" else requests.patch
        try:
            resp = fn(url, json=body, headers=headers, timeout=timeout, verify=False)
            if resp.status_code == 204:
                from django.http import HttpResponse
                return HttpResponse(status=204)
            return JsonResponse(resp.json(), safe=False, status=resp.status_code)
        except requests.exceptions.RequestException as e:
            logger.error("user_master %s error: %s", request.method, e)
            return JsonResponse({"error": "Failed to reach User Master API"}, status=503)

    if request.method == "DELETE":
        pk = request.resolver_match.kwargs.get("pk")
        url = f"{base_url}{pk}/"
        try:
            resp = requests.delete(url, headers=headers, timeout=timeout, verify=False)
            from django.http import HttpResponse
            return HttpResponse(status=resp.status_code)
        except requests.exceptions.RequestException as e:
            logger.error("user_master DELETE error: %s", e)
            return JsonResponse({"error": "Failed to reach User Master API"}, status=503)

    return JsonResponse({"error": "Method not allowed"}, status=405)


@require_GET
def countries_proxy(request):
    """Proxy for the external country/financial-year API to avoid CORS issues."""
    COUNTRIES_API_URL = 'https://centralmastermanagement.imcbs.com/api/financial-year/country-wise/'
    try:
        response = requests.get(COUNTRIES_API_URL, timeout=10, verify=False)
        response.raise_for_status()
        return JsonResponse(response.json(), safe=False)
    except requests.exceptions.RequestException as e:
        logger.error('Failed to fetch countries from external API: %s', e)
        return JsonResponse({'error': 'Failed to fetch country list. Please try again.'}, status=502)
