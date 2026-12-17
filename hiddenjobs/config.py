"""Settings. Secrets and personal values come from the .env file next to this project (see .env.example)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _int(name, default):
    return int(os.getenv(name, default))


# --- Search area: Longwood, FL, 100 miles -------------------------------------------------
HOME_LAT = float(os.getenv("HOME_LAT", "28.7031"))
HOME_LON = float(os.getenv("HOME_LON", "-81.3384"))
RADIUS_MILES = float(os.getenv("RADIUS_MILES", "100"))
RADIUS_METERS = int(RADIUS_MILES * 1609.34)

# --- Files -------------------------------------------------------------------------------
DATA_DIR = ROOT / "data"
LOG_DIR = ROOT / "logs"
DB_PATH = DATA_DIR / "jobs.sqlite3"
PROFILE_PATH = ROOT / "profile.md"
EXTRA_COMPANIES_PATH = ROOT / "companies_extra.csv"
DATA_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

# --- Claude ------------------------------------------------------------------------------
SCREEN_MODEL = os.getenv("SCREEN_MODEL", "claude-haiku-5-5")   # reads pages, screens titles
VERIFY_MODEL = os.getenv("VERIFY_MODEL", "claude-sonnet-5-5")  # double-checks Haiku's "yes" answers

# --- Google Places -----------------------------------------------------------------------
GOOGLE_PLACES_API_KEY = os.getenv("GOOGLE_PLACES_API_KEY", "")
# Website look-ups (the paid "Enterprise" call) per calendar month. 1000 = Google's free monthly allowance,
# so the default never costs money; companies over the cap are picked up next month.
PLACES_MAX_DETAILS_PER_MONTH = _int("PLACES_MAX_DETAILS_PER_MONTH", 1000)
DISCOVERY_EVERY_DAYS = _int("DISCOVERY_EVERY_DAYS", 7)

# --- Notion ------------------------------------------------------------------------------
NOTION_TOKEN = os.getenv("NOTION_TOKEN", "")
NOTION_DATA_SOURCE_ID = os.getenv("NOTION_DATA_SOURCE_ID", "4394046b-6a1b-8140-ad03-000b4899cd6a")
# The "Blocked sites" table on the same tracker page: careers pages the script couldn't read.
NOTION_BLOCKED_DATA_SOURCE_ID = os.getenv("NOTION_BLOCKED_DATA_SOURCE_ID", "4394046b-6a1b-8143-b236-000b79c9b163")

# --- Email (Gmail app password) ----------------------------------------------------------
GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS", "")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "")
EMAIL_TO = os.getenv("EMAIL_TO", "") or GMAIL_ADDRESS
# A job counts as "fresh" for email if its posting date is within this many hours (date-only posts: today/yesterday).
EMAIL_FRESH_HOURS = _int("EMAIL_FRESH_HOURS", 36)

# --- Crawling ----------------------------------------------------------------------------
USER_AGENT = os.getenv(
    "USER_AGENT",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36 HiddenJobFinder/1.0 (personal job search)",
)
WORKERS = _int("WORKERS", 8)
REQUEST_TIMEOUT = _int("REQUEST_TIMEOUT", 25)
# Workday boards bigger than this (e.g. large hospital systems) are searched with tech keywords
# instead of downloading every posting.
WORKDAY_FULL_SCAN_LIMIT = _int("WORKDAY_FULL_SCAN_LIMIT", 1500)
# Re-detect a company's careers page this often (days), in case it moved to a new system.
CAREERS_RECHECK_DAYS = _int("CAREERS_RECHECK_DAYS", 30)
