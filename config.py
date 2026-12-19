"""
VitalOptima Configuration and Constants
"""
import logging
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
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

from datetime import datetime, timezone, timedelta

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
    """Return True only when demo accounts/quick-access are permitted outside production."""
    app_env = os.getenv("APP_ENV", "development").strip().lower()
    default_seed = "true" if app_env != "production" else "false"
    seed_demo = os.getenv("SEED_DEMO_USERS", default_seed).strip().lower() == "true"
    return seed_demo and (app_env != "production" or os.getenv("SEED_DEMO_USERS", "false").strip().lower() == "true")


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
    }
