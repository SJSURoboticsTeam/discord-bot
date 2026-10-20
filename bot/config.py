"""Configuration, read from environment variables (or a .env file)."""
import os
from datetime import time
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Missing required environment variable: {name} (see .env.example)")
    return value


def _time(value: str) -> time:
    hour, minute = value.strip().split(":")
    return time(int(hour), int(minute))


def _day(value: str) -> int:
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    return days.index(value.strip().lower()[:3])


def _terms(value: str) -> list[str]:
    return [t.strip().lower() for t in value.split(",") if t.strip()]


def _bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


# --- Required -----------------------------------------------------------
DISCORD_TOKEN = _required("DISCORD_TOKEN")
GUILD_ID = int(_required("GUILD_ID"))
SUPABASE_URL = _required("SUPABASE_URL")
SUPABASE_SERVICE_KEY = _required("SUPABASE_SERVICE_KEY")

# --- Schedule (all in TIMEZONE) ----------------------------------------
TZ = ZoneInfo(os.getenv("TIMEZONE", "America/Los_Angeles"))
PING_DAY = _day(os.getenv("PING_DAY", "fri"))
PING_TIME = _time(os.getenv("PING_TIME", "12:00"))
REMINDER_DAY = _day(os.getenv("REMINDER_DAY", "sat"))
REMINDER_TIME = _time(os.getenv("REMINDER_TIME", "08:00"))
DUE_DAY = _day(os.getenv("DUE_DAY", "sat"))
DUE_TIME = _time(os.getenv("DUE_TIME", "11:00"))

# --- Roles -------------------------------------------------------------
# A Discord role counts as lead/admin if its name CONTAINS one of these terms
# (case-insensitive). "lead" matches "Arm Lead", "Subsystem Lead", etc.
LEAD_ROLE_TERMS = _terms(os.getenv("LEAD_ROLE_TERMS", "lead"))
ADMIN_ROLE_TERMS = _terms(os.getenv("ADMIN_ROLE_TERMS", "admin,president,officer"))

# Remove a subsystem role from people who are no longer assigned to it.
REMOVE_UNASSIGNED_ROLES = _bool(os.getenv("REMOVE_UNASSIGNED_ROLES", "true"))
ROLE_SYNC_SECONDS = int(os.getenv("ROLE_SYNC_SECONDS", "120"))

# --- Optional ----------------------------------------------------------
_announce = os.getenv("ANNOUNCE_CHANNEL_ID", "").strip()
ANNOUNCE_CHANNEL_ID = int(_announce) if _announce else None
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "").strip()

# If set, summaries are written by Claude; otherwise a rule-based summary is used.
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")

DISCIPLINES = {
    "mechanical": "Mechanical",
    "firmware": "Firmware",
    "electrical": "Electrical",
    "intelligent_systems": "Intelligent Systems",
    "science": "Science",
    "mission_controls": "Mission Controls",
}
