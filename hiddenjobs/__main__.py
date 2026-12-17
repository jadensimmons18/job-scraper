"""Command line.

  python -m hiddenjobs run         discover companies if a week has passed, then check for jobs (what the schedule runs)
  python -m hiddenjobs discover    find local companies now (OpenStreetMap + Google Places + companies_extra.csv)
  python -m hiddenjobs check       check every known careers page for new jobs now
  python -m hiddenjobs status      show what the script knows
  python -m hiddenjobs test-email  send a test email
  python -m hiddenjobs test-notion check that the Notion token can see the tracker
"""
import fcntl
import logging
import sys
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler

from . import config, discovery, emailer, notion_sync, pipeline
from .db import DB


def setup_logging():
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(config.LOG_DIR / "finder.log", maxBytes=5_000_000, backupCount=5)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)
    for noisy in ("urllib3", "httpx", "httpx2", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def discovery_due(db):
    last = db.get("last_discovery")
    if not last:
        return True
    return datetime.now(timezone.utc) - datetime.fromisoformat(last) >= timedelta(days=config.DISCOVERY_EVERY_DAYS)


def status(db):
    def n(sql):
        return db.one(sql)["n"]
    print(f"Companies known:            {n('SELECT COUNT(*) n FROM companies')}")
    print(f"  worth checking:           {n('SELECT COUNT(*) n FROM companies WHERE relevant=1')}")
    print(f"Careers sources:            {n('SELECT COUNT(*) n FROM sources WHERE active=1')}")
    for r in db.q("SELECT kind, COUNT(*) n FROM sources WHERE active=1 GROUP BY kind ORDER BY n DESC"):
        print(f"  {r['kind']:<24}  {r['n']}")
    print(f"Postings seen:              {n('SELECT COUNT(*) n FROM jobs WHERE title IS NOT NULL')}")
    print(f"Matches:                    {n('SELECT COUNT(*) n FROM jobs WHERE matched=1')}")
    print(f"Applied:                    {n('SELECT COUNT(*) n FROM jobs WHERE applied=1')}")
    print(f"Blocked sites:              "
          f"{n('SELECT COUNT(*) n FROM blocked WHERE company IS NOT NULL AND resolved_at IS NULL')}")
    for r in db.q("SELECT reason, COUNT(*) n FROM blocked WHERE company IS NOT NULL AND resolved_at IS NULL "
                  "GROUP BY reason ORDER BY n DESC"):
        print(f"  {notion_sync.WHY.get(r['reason'], r['reason']):<24}  {r['n']}")
    print(f"Last company discovery:     {db.get('last_discovery', 'never')}")
    print(f"Notion: {'on' if notion_sync.enabled() else 'OFF (set NOTION_TOKEN)'} | "
          f"Email: {'on' if emailer.enabled() else 'OFF (set GMAIL_ADDRESS / GMAIL_APP_PASSWORD)'} | "
          f"Google Places: {'on' if config.GOOGLE_PLACES_API_KEY else 'OFF (set GOOGLE_PLACES_API_KEY)'}")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return
    setup_logging()
    log = logging.getLogger("hiddenjobs")

    lock = open(config.DATA_DIR / "run.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.warning("Another run is still going; exiting.")
        return

    db = DB()
    if cmd == "run":
        if discovery_due(db):
            discovery.discover(db)
        pipeline.check(db)
    elif cmd == "discover":
        discovery.discover(db)
    elif cmd == "check":
        pipeline.check(db)
    elif cmd == "status":
        status(db)
    elif cmd == "test-email":
        ok = emailer.send_digest([{"title": "Test: Junior Software Engineer", "company": "Example Co",
                                   "location": "Orlando, FL", "url": "https://example.com",
                                   "posted_at": datetime.now().date().isoformat(),
                                   "reason": "This is a test email from your job finder"}])
        print("Sent!" if ok else "Email failed; check GMAIL_ADDRESS / GMAIL_APP_PASSWORD in .env and logs/finder.log")
    elif cmd == "test-notion":
        rows = list(notion_sync.all_rows())
        print(f"Notion OK: the Jobs table has {len(rows)} rows.")
        if notion_sync.blocked_enabled():
            print(f"Notion OK: the Blocked sites table has {len(list(notion_sync.all_blocked_rows()))} rows.")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
