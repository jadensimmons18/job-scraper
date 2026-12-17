"""One check: find careers pages, scan them, judge new postings, update Notion, email fresh matches."""
import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from . import blocked, careers, config, emailer, llm, net, notion_sync, sources
from .db import now_iso

log = logging.getLogger(__name__)


# ------------------------------------------------------------------------------------- helpers
def _job_key(kind, ref, jid):
    raw = f"{kind}|{ref}|{jid}"
    return f"{kind}:{hashlib.sha1(raw.encode()).hexdigest()[:20]}"


def _is_fresh(posted):
    """Posted recently enough to email: datetime within EMAIL_FRESH_HOURS, or a date of today/yesterday."""
    if not posted:
        return False
    try:
        if "T" in posted:
            dt = datetime.fromisoformat(posted.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return datetime.now(timezone.utc) - dt <= timedelta(hours=config.EMAIL_FRESH_HOURS)
        return date.fromisoformat(posted[:10]) >= date.today() - timedelta(days=1)
    except ValueError:
        return False


def _norm_posted(posted):
    if not posted:
        return None
    try:
        if "T" in posted:
            dt = datetime.fromisoformat(posted.replace("Z", "+00:00"))
            return dt.isoformat(timespec="seconds")
        return date.fromisoformat(posted[:10]).isoformat()
    except ValueError:
        return None


# ---------------------------------------------------------------------- step 1: Notion -> local
def pull_notion(db):
    try:
        blocked.pull(db)
    except notion_sync.NotionError as e:
        log.error("Could not read the Blocked sites table: %s", e)
    if not notion_sync.enabled():
        return
    n = 0
    for key, page_id, applied, status in notion_sync.all_rows():
        if not key:
            continue
        n += 1
        row = db.one("SELECT key FROM jobs WHERE key=?", (key,))
        if row:
            db.x("UPDATE jobs SET notion_page_id=?, applied=?, status=? WHERE key=?",
                 (page_id, 1 if applied else 0, status, key))
        else:  # local memory was lost: remember it so it's never added twice
            db.x("INSERT INTO jobs(key, notion_page_id, applied, status, matched, emailed, first_seen, last_seen) "
                 "VALUES(?,?,?,?,1,1,?,?)", (key, page_id, 1 if applied else 0, status, now_iso(), now_iso()))
    log.info("Read %d rows from Notion (applied: %d)", n,
             db.one("SELECT COUNT(*) n FROM jobs WHERE applied=1")["n"])


# ------------------------------------------------------------------ step 2: find careers pages
def detect_careers(db):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=config.CAREERS_RECHECK_DAYS)).isoformat()
    rows = db.q("SELECT id, name, website FROM companies WHERE relevant=1 AND "
                "(careers_checked_at IS NULL OR careers_checked_at < ?)", (cutoff,))
    if not rows:
        return
    log.info("Looking for careers pages at %d companies...", len(rows))

    def work(r):
        net.notes_reset()
        key = blocked.company_key(r["website"])
        try:
            hits, block = careers.detect(r["website"])
            if block:  # a bot check or robots.txt kept us from finding the careers page
                blocked.record(db, key, company_id=r["id"], source_id=None, company=r["name"],
                               link=r["website"], reason=block["kind"], detail=blocked.describe(block))
            else:
                blocked.resolve(db, key)
        except Exception as e:  # noqa: BLE001 - one bad site must not stop the run
            log.debug("Careers detection crashed for %s: %s", r["website"], e)
            hits = []
        for kind, ref, url in hits:
            db.upsert_source(r["id"], kind, ref, url)
        db.x("UPDATE companies SET careers_checked_at=? WHERE id=?", (now_iso(), r["id"]))
        return bool(hits)

    with ThreadPoolExecutor(config.WORKERS) as ex:
        found = sum(1 for h in ex.map(work, rows) if h)
    log.info("Found careers pages for %d of %d companies", found, len(rows))


# ----------------------------------------------------------------------- step 3: scan sources
def _scan_one(db, s):
    kind, ref = s["kind"], s["ref"]
    net.notes_reset()
    try:
        if kind in sources.FETCHERS:
            result = sources.FETCHERS[kind](ref)
        else:  # generic / other: Claude reads the page
            result = sources.generic(ref, s["company"], s, db)
    except Exception as e:  # noqa: BLE001
        log.debug("Scan crashed for %s %s: %s", kind, ref, e)
        result = None

    now = now_iso()
    bkey = blocked.source_key(kind, ref)
    if result is None:
        blocks, err = net.blocks(), net.last_error()
        if not blocks and not err:
            # The site answered fine; something on our side failed (e.g. Claude was unreachable). Not the site's fault.
            log.debug("Scan of %s %s failed without a site error; not counting it against the site", kind, ref)
            return 0
        fails = s["fails"] + 1
        db.x("UPDATE sources SET fails=fails+1 WHERE id=?", (s["id"],))
        giving_up = fails >= blocked.FAIL_LIMIT
        info = dict(company_id=s["company_id"], source_id=s["id"], company=s["company"],
                    link=sources.public_url(kind, ref))
        if blocks:  # bot check / robots.txt: report it right away
            detail = blocked.describe(blocks[0])
            if giving_up:
                detail += f". Stopped checking after {fails} tries; will look for the careers page again."
            blocked.record(db, bkey, reason=blocks[0]["kind"], detail=detail, **info)
        elif giving_up:
            detail = f"Failed {fails} checks in a row" + (f"; last error: {blocked.describe(err)}" if err else "")
            blocked.record(db, bkey, reason="failing", detail=detail + ". Will look for the careers page again.", **info)
        if giving_up:  # broken for ~3 days: look for the careers page again
            db.x("UPDATE sources SET active=0 WHERE id=?", (s["id"],))
            db.x("UPDATE companies SET careers_checked_at=NULL WHERE id=?", (s["company_id"],))
        return 0
    blocked.resolve(db, bkey)
    if isinstance(result, dict) and "reroute" in result:
        new_kind, new_ref = result["reroute"]
        db.upsert_source(s["company_id"], new_kind, new_ref, s["url"])
        db.x("UPDATE sources SET active=0 WHERE id=?", (s["id"],))
        return 0
    if result == "unchanged":
        db.x("UPDATE jobs SET last_seen=?, missing_count=0 WHERE source_id=? AND missing_count=0", (now, s["id"]))
        db.x("UPDATE sources SET scans=scans+1, fails=0, last_ok_at=? WHERE id=?", (now, s["id"]))
        return 0

    first_scan = s["scans"] == 0
    seen, new = set(), 0
    for j in result:
        if not j.get("title"):
            continue
        key = _job_key(kind, ref, j["id"])
        seen.add(key)
        posted = _norm_posted(j.get("posted"))
        if db.one("SELECT 1 FROM jobs WHERE key=?", (key,)):
            db.x("UPDATE jobs SET last_seen=?, missing_count=0 WHERE key=?", (now, key))
            continue
        # Email only if it's genuinely new: posted today/yesterday, or (undated) appeared since the last check.
        eligible = _is_fresh(posted) or (not first_scan and posted is None)
        db.x("INSERT INTO jobs(key, source_id, company, title, location, url, posted_at, remote, first_seen, "
             "last_seen, email_eligible) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
             (key, s["id"], s["company"], j["title"][:300], (j.get("location") or "")[:300], j.get("url"),
              posted, 1 if j.get("remote") else 0, now, now, 1 if eligible else 0))
        new += 1
    for r in db.q("SELECT key FROM jobs WHERE source_id=?", (s["id"],)):
        if r["key"] not in seen:
            db.x("UPDATE jobs SET missing_count=missing_count+1 WHERE key=?", (r["key"],))
    db.x("UPDATE sources SET scans=scans+1, fails=0, last_ok_at=? WHERE id=?", (now, s["id"]))
    return new


def scan_all(db):
    rows = db.q("SELECT s.*, c.name AS company FROM sources s JOIN companies c ON c.id=s.company_id "
                "WHERE s.active=1")
    log.info("Scanning %d careers sources...", len(rows))
    with ThreadPoolExecutor(config.WORKERS) as ex:
        new = sum(ex.map(lambda s: _scan_one(db, s), rows))
    log.info("%d new postings seen", new)


# ------------------------------------------------------------------------- step 4: judge jobs
def judge(db):
    rows = [dict(r) for r in db.q("SELECT key, title, company, location, remote FROM jobs WHERE matched IS NULL")]
    if not rows:
        return
    todo = []
    for r in rows:
        r["location"] = r["location"] or ("Remote" if r["remote"] else "")
        d = db.one("SELECT * FROM decisions WHERE cache_key=?", (llm.norm_key(r["title"], r["location"]),))
        if d and (d["screen"] == 0 or d["verify"] is not None):
            db.x("UPDATE jobs SET matched=?, reason=? WHERE key=?",
                 (1 if (d["screen"] and d["verify"]) else 0, d["reason"], r["key"]))
        else:
            todo.append(r)
    log.info("Asking Claude about %d new job titles (%d answered from memory)", len(todo), len(rows) - len(todo))

    maybe = []
    for i in range(0, len(todo), 100):
        batch = todo[i:i + 100]
        for r, ok in zip(batch, llm.screen_titles(batch)):
            if ok is None:
                continue
            ck = llm.norm_key(r["title"], r["location"])
            db.x("INSERT INTO decisions(cache_key, screen, decided_at) VALUES(?,?,?) "
                 "ON CONFLICT(cache_key) DO UPDATE SET screen=excluded.screen", (ck, 1 if ok else 0, now_iso()))
            if ok:
                maybe.append(r)
            else:
                db.x("UPDATE jobs SET matched=0 WHERE key=?", (r["key"],))
    for i in range(0, len(maybe), 25):
        batch = maybe[i:i + 25]
        for r, res in zip(batch, llm.verify(batch)):
            if res is None:
                continue
            ok, reason = res
            db.x("UPDATE decisions SET verify=?, reason=? WHERE cache_key=?",
                 (1 if ok else 0, reason, llm.norm_key(r["title"], r["location"])))
            db.x("UPDATE jobs SET matched=?, reason=? WHERE key=?", (1 if ok else 0, reason, r["key"]))
    log.info("Screening: %d possible, %d confirmed matches",
             len(maybe), sum(1 for r in maybe if db.one("SELECT matched FROM jobs WHERE key=?", (r["key"],))["matched"]))


# --------------------------------------------------------------------- step 5: Notion + email
def _sort_newest(rows):
    return sorted(rows, key=lambda r: (r.get("posted_at") or r.get("first_seen") or ""), reverse=True)


def push_notion(db):
    rows = [dict(r) for r in db.q(
        "SELECT j.*, s.kind FROM jobs j LEFT JOIN sources s ON s.id=j.source_id "
        "WHERE j.matched=1 AND j.notion_page_id IS NULL AND j.title IS NOT NULL")]
    if not notion_sync.enabled():
        if rows:
            log.warning("%d matches not sent to Notion: NOTION_TOKEN is not set", len(rows))
        return
    # Oldest first, so if you view by "created" the newest still end up on top. The view sorts by date anyway.
    for r in reversed(_sort_newest(rows)):
        try:
            pid = notion_sync.add_job(r, sources.SOURCE_LABEL.get(r.get("kind"), "Company site"), r["first_seen"])
        except notion_sync.NotionError as e:
            log.error("Could not add to Notion: %s", e)
            break
        db.x("UPDATE jobs SET notion_page_id=?, status='New' WHERE key=?", (pid, r["key"]))
    if rows:
        log.info("Added %d matches to Notion", len(rows))
    # Postings gone from the company site for 2+ checks: mark them, unless you've already acted on them.
    for r in db.q("SELECT key, notion_page_id FROM jobs WHERE matched=1 AND notion_page_id IS NOT NULL AND "
                  "missing_count>=2 AND applied=0 AND (status='New' OR status IS NULL)"):
        try:
            notion_sync.set_status(r["notion_page_id"], "Posting removed")
            db.x("UPDATE jobs SET status='Posting removed' WHERE key=?", (r["key"],))
        except notion_sync.NotionError as e:
            log.debug("Could not update status: %s", e)


def send_email(db):
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    rows = [dict(r) for r in db.q(
        "SELECT * FROM jobs WHERE matched=1 AND emailed=0 AND email_eligible=1 AND applied=0 AND first_seen>=?",
        (cutoff,))]
    if not rows:
        return
    if not emailer.enabled():
        log.info("%d fresh matches, but email isn't set up (GMAIL_ADDRESS / GMAIL_APP_PASSWORD)", len(rows))
        return
    if emailer.send_digest(_sort_newest(rows)):
        for r in rows:
            db.x("UPDATE jobs SET emailed=1 WHERE key=?", (r["key"],))


def check(db):
    pull_notion(db)
    detect_careers(db)
    scan_all(db)
    judge(db)
    push_notion(db)
    blocked.push(db)
    send_email(db)
    m = db.one("SELECT COUNT(*) n FROM jobs WHERE matched=1")["n"]
    log.info("Check finished. Total matches tracked: %d", m)
