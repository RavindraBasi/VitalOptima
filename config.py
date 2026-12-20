"""
VitalOptima Configuration and Constants
"""
import logging
import os
from pathlib import Path
from datetime import datetime, timezone, timedelta

BASE_DIR = Path(__file__).resolve().parent

try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env", override=False)
except ImportError:
    pass
PROJECT_ROOT = BASE_DIR
DATA_DIR = BASE_DIR / "data"
ASSETS_DIR = BASE_DIR / "assets"
DB_DIR = BASE_DIR / "db"
DB_PATH = DB_DIR / "vitaloptima.db"
ML_OUTPUTS_DIR = BASE_DIR / "ml_outputs"

# HL7 FHIR R4 Configuration (overridable via environment variables)
FHIR_BASE_URL = os.getenv("FHIR_BASE_URL", "http://localhost:8080/fhir").rstrip("/")
FHIR_VERSION = os.getenv("FHIR_VERSION", "R4")
FHIR_TIMEOUT_SECONDS = float(os.getenv("FHIR_TIMEOUT_SECONDS", "10.0"))
FHIR_MAX_RETRIES = int(os.getenv("FHIR_MAX_RETRIES", "3"))
# IST Timezone (UTC+5:30)
IST_TZ = timezone(timedelta(hours=5, minutes=30), name="IST")

def utc_now() -> datetime:
    """Returns the current timezone-aware datetime in UTC."""
    return datetime.now(timezone.utc)


def utc_now_naive() -> datetime:
    """Returns the current UTC datetime without tzinfo for SQLite/SQLAlchemy compatibility."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_now_str() -> str:
    """Returns the current UTC timestamp formatted as '%Y-%m-%d %H:%M:%S'."""
    return utc_now().strftime("%Y-%m-%d %H:%M:%S")


def get_ist_now() -> datetime:
    """Returns the current datetime in Indian Standard Time (IST)."""
    return datetime.now(IST_TZ)

def get_system_timestamp() -> str:
    """Returns current IST timestamp formatted as 'Oct 14, 2026 22:45'."""
    return get_ist_now().strftime("%b %d, %Y %H:%M")

def get_current_shift() -> dict:
    """
    Returns current hospital clinical shift details based on IST hour:
    - Morning Shift: 07:00 - 15:00 IST
    - Evening Shift: 15:00 - 23:00 IST
    - Night Shift: 23:00 - 07:00 IST
    """
    hour = get_ist_now().hour
    if 7 <= hour < 15:
        return {
            "name": "Morning Shift",
            "hours": "07:00 - 15:00 IST",
            "icon": "☀️",
            "lead": "Dr. Ramesh Patel",
            "staff_active": 142
        }
    elif 15 <= hour < 23:
        return {
            "name": "Evening Shift",
            "hours": "15:00 - 23:00 IST",
            "icon": "🌆",
            "lead": "Dr. Priya Sharma",
            "staff_active": 128
        }
    else:
        return {
            "name": "Night Shift",
            "hours": "23:00 - 07:00 IST",
            "icon": "🌙",
            "lead": "Dr. Vikram Sethi",
            "staff_active": 85
        }

def get_greeting(user_name: str = "Admin") -> tuple[str, str]:
    """
    Returns dynamic greeting title and contextual subtitle based on current IST time of day.
    """
    now = get_ist_now()
    hour = now.hour
    shift = get_current_shift()

    if 5 <= hour < 12:
        title = f"Good morning, {user_name}"
        subtitle = f"{shift['icon']} {shift['name']} active ({shift['hours']}). Here's your hospital census overview for today."
    elif 12 <= hour < 17:
        title = f"Good afternoon, {user_name}"
        subtitle = f"{shift['icon']} {shift['name']} peak volume underway ({shift['hours']}). Here's what's happening at your hospital today."
    elif 17 <= hour < 22:
        title = f"Good evening, {user_name}"
        subtitle = f"{shift['icon']} {shift['name']} active ({shift['hours']}). Reviewing overnight bed capacity and shift handover."
    else:
        title = f"Good evening, {user_name}"
        subtitle = f"{shift['icon']} {shift['name']} operational ({shift['hours']}). Emergency arrivals, trauma response, and ICU beds tracked live."
    return title, subtitle

# Hospital Metadata
HOSPITAL_NAME = "City General Hospital"
SYSTEM_TIMEZONE = "IST"
ADMIN_USER = "Admin"
ADMIN_INITIALS = "AD"

def __getattr__(name):
    if name == "SYSTEM_TIMESTAMP":
        return get_system_timestamp()
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")

# Core Operational Baselines (derived from official 365-day census & department capacity)
GENERAL_BEDS_TOTAL = 300
GENERAL_BEDS_OCCUPIED = 238
GENERAL_BEDS_AVAILABLE = 50
GENERAL_BEDS_RATE = 79

ICU_BEDS_TOTAL = 30
ICU_BEDS_OCCUPIED = 23
ICU_BEDS_AVAILABLE = 5
ICU_BEDS_RATE = 77

STAFF_TOTAL = 410
STAFF_SCHEDULED = 405
STAFF_AVAILABLE = 393
STAFF_ASSIGNED = 393
STAFF_SHORTAGE = 12
STAFF_RATE = 97

OR_TOTAL = 12
OR_OPERATIONAL = 8
OR_UNAVAILABLE = 1
OR_SCHEDULED = 8
OR_AVAILABLE_SLOTS = 3
OR_RATE = 67

# Color Palette
COLORS = {
    "primary": "#1E60F2",
    "primary_dark": "#0B192C",
    "sidebar_bg": "#071426",
    "card_bg": "#FFFFFF",
    "bg_light": "#F4F7FC",
    "text_dark": "#1E293B",
    "text_muted": "#64748B",
    "danger": "#EF4444",
    "warning": "#F59E0B",
    "success": "#10B981",
    "info": "#3B82F6",
    "border": "#E2E8F0"
}


def _read_positive_int_env(var_name: str, default: int) -> int:
    """Parse a positive integer configuration override from the environment."""
    raw = os.getenv(var_name)
    if raw is None or not str(raw).strip():
        return default
    try:
        parsed = int(str(raw).strip())
        return parsed if parsed > 0 else default
    except ValueError:
        return default


# Configurable Rate Limiting & Lockout Thresholds (Requirement R4)
RATE_LIMIT_LOGIN_ATTEMPTS = _read_positive_int_env("RATE_LIMIT_LOGIN_ATTEMPTS", 5)
RATE_LIMIT_LOGIN_IP_ATTEMPTS = _read_positive_int_env("RATE_LIMIT_LOGIN_IP_ATTEMPTS", 15)
RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS = _read_positive_int_env(
    "RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS", 25
)
RATE_LIMIT_LOGIN_WINDOW_SECONDS = _read_positive_int_env("RATE_LIMIT_LOGIN_WINDOW_SECONDS", 900)
RATE_LIMIT_ADMISSION_MAX_REQUESTS = _read_positive_int_env("RATE_LIMIT_ADMISSION_MAX_REQUESTS", 30)
RATE_LIMIT_ADMISSION_WINDOW_SECONDS = _read_positive_int_env("RATE_LIMIT_ADMISSION_WINDOW_SECONDS", 60)
RATE_LIMIT_USER_MGMT_MAX_REQUESTS = _read_positive_int_env("RATE_LIMIT_USER_MGMT_MAX_REQUESTS", 20)
RATE_LIMIT_USER_MGMT_WINDOW_SECONDS = _read_positive_int_env("RATE_LIMIT_USER_MGMT_WINDOW_SECONDS", 60)


# Production Security & Environment Configuration (Requirement R4 Priority 4)
class SecurityConfigurationError(RuntimeError):
    """Raised when required security configuration is missing, weak, or unsafe."""


PRODUCTION_ENV_NAMES = frozenset({"production", "prod"})
NON_PRODUCTION_ENV_NAMES = frozenset({"development", "dev", "demo", "testing", "test", "local"})
SUPPORTED_ENV_NAMES = PRODUCTION_ENV_NAMES | NON_PRODUCTION_ENV_NAMES | frozenset({"staging"})

_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_ENV_VALUES = frozenset({"0", "false", "no", "off"})

MIN_SESSION_SIGNING_KEY_LENGTH = 32
_WEAK_SIGNING_KEY_MARKERS = (
    "replace_with",
    "changeme",
    "change_me",
    "your_secret",
    "your-secret",
    "placeholder",
    "example",
    "default_secret",
    "dev-secret",
    "test-secret",
    "secret_key",
    "session_signing_key",
    "password",
    "12345678",
)


def get_app_env() -> str:
    """Return normalized runtime environment name (defaults to 'development')."""
    raw = os.getenv("APP_ENV")
    if raw is None or not str(raw).strip():
        raw = os.getenv("VITALOPTIMA_ENV")
    cleaned = str(raw).strip().lower() if raw is not None else ""
    return cleaned or "development"


def is_production_env() -> bool:
    """Return True when running in a production environment."""
    return get_app_env() in PRODUCTION_ENV_NAMES


def is_strict_security_env() -> bool:
    """Return True when strict production-grade secret and demo guards apply."""
    app_env = get_app_env()
    return app_env in PRODUCTION_ENV_NAMES or app_env == "staging"


def should_seed_demo_users() -> bool:
    """
    Determine whether demo accounts should be seeded.
    Fail-closed: never seeds in production, staging, or unrecognized APP_ENV values.
    """
    app_env = get_app_env()
    if app_env not in NON_PRODUCTION_ENV_NAMES:
        return False
    raw = os.getenv("SEED_DEMO_USERS")
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() in _TRUTHY_ENV_VALUES


def get_logger(name: str) -> logging.Logger:
    """Return a consistently configured module logger."""
    root_logger = logging.getLogger("vitaloptima")
    if not root_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        root_logger.addHandler(handler)
        root_logger.setLevel(logging.INFO)
    return logging.getLogger(name)


def is_postgres_primary() -> bool:
    """Return True when PostgreSQL is configured as the authoritative primary engine."""
    db_url = (os.getenv("DATABASE_URL") or "").strip()
    mode = (os.getenv("DB_PRIMARY_ENGINE", "auto") or "auto").strip().lower()
    if mode == "sqlite":
        return False
    if mode == "postgres":
        return bool(db_url)
    return bool(db_url)


def is_demo_mode_enabled() -> bool:
    """Return True only in explicit non-production mode when demo seeding is enabled."""
    return should_seed_demo_users()


def validate_session_signing_key(key_value: str | None) -> tuple[bool, str]:
    """
    Validate strength of SESSION_SIGNING_KEY without ever echoing the secret value.
    Returns (is_valid, non_sensitive_reason).
    """
    cleaned = str(key_value).strip() if key_value is not None else ""
    if not cleaned:
        return False, "SESSION_SIGNING_KEY is missing or empty."
    if len(cleaned) < MIN_SESSION_SIGNING_KEY_LENGTH:
        return (
            False,
            f"SESSION_SIGNING_KEY must be at least {MIN_SESSION_SIGNING_KEY_LENGTH} characters long.",
        )
    lowered = cleaned.lower()
    if any(marker in lowered for marker in _WEAK_SIGNING_KEY_MARKERS):
        return False, "SESSION_SIGNING_KEY uses a placeholder or predictable value."
    if len(set(cleaned)) < 8:
        return False, "SESSION_SIGNING_KEY has insufficient character diversity."
    for period in (1, 2, 3, 4):
        if len(cleaned) >= period and (cleaned[:period] * ((len(cleaned) // period) + 1))[:len(cleaned)] == cleaned:
            return False, "SESSION_SIGNING_KEY uses a trivial repeating pattern."
    hex_seq = "0123456789abcdef" * 8
    if lowered in hex_seq or lowered in hex_seq[::-1]:
        return False, "SESSION_SIGNING_KEY uses a sequential pattern."
    return True, "OK"


def validate_security_configuration() -> dict:
    """
    Validate security-critical environment configuration at startup.
    Raises SecurityConfigurationError with a non-sensitive message when unsafe.
    """
    app_env = get_app_env()
    if app_env not in SUPPORTED_ENV_NAMES:
        raise SecurityConfigurationError(
            "Unsupported APP_ENV value. Expected 'production', 'development', 'demo', or 'testing'."
        )

    raw_seed = os.getenv("SEED_DEMO_USERS")
    if raw_seed is not None and str(raw_seed).strip():
        seed_norm = str(raw_seed).strip().lower()
        if seed_norm not in (_TRUTHY_ENV_VALUES | _FALSY_ENV_VALUES):
            raise SecurityConfigurationError(
                "Invalid SEED_DEMO_USERS value; expected 'true' or 'false'."
            )
        if is_strict_security_env() and seed_norm in _TRUTHY_ENV_VALUES:
            raise SecurityConfigurationError(
                "Production configuration error: SEED_DEMO_USERS must be 'false' when APP_ENV is production or staging."
            )

    key_valid, key_reason = validate_session_signing_key(os.getenv("SESSION_SIGNING_KEY"))
    if is_strict_security_env() and not key_valid:
        raise SecurityConfigurationError(
            f"Production configuration error: {key_reason}"
        )

    return {
        "app_env": app_env,
        "production_mode": is_production_env(),
        "strict_security": is_strict_security_env(),
        "demo_mode_enabled": is_demo_mode_enabled(),
        "session_signing_key_configured": key_valid,
    }


def get_demo_credentials() -> dict:
    """Return centralized development/testing demo credentials when demo mode is active."""
    if not is_demo_mode_enabled():
        return {}
    return {
        "admin": (
            os.getenv("DEMO_ADMIN_USER", "admin").strip() or "admin",
            os.getenv("DEMO_ADMIN_PASSWORD", "Admin@Vital2026!"),
        ),
        "admit_officer": (
            os.getenv("DEMO_OFFICER_USER", "admit_officer").strip() or "admit_officer",
            os.getenv("DEMO_OFFICER_PASSWORD", "Admit@Vital2026!"),
        ),
        "doctor": (
            os.getenv("DEMO_DOCTOR_USER", "doctor").strip() or "doctor",
            os.getenv("DEMO_DOCTOR_PASSWORD", "Doctor@Vital2026!"),
        ),
        "nurse": (
            os.getenv("DEMO_NURSE_USER", "nurse").strip() or "nurse",
            os.getenv("DEMO_NURSE_PASSWORD", "Nurse@Vital2026!"),
        ),
        "ops_manager": (
            os.getenv("DEMO_OPS_USER", "ops_manager").strip() or "ops_manager",
            os.getenv("DEMO_OPS_PASSWORD", "OpsMgr@Vital2026!"),
        ),
    }
