"""Careers pages the script couldn't read: bot checks, robots.txt opt-outs, and sources that keep failing.
They go in the "Blocked sites" table in Notion so you can check them by hand."""
import hashlib
import logging

from . import net, notion_sync
from .db import now_iso

log = logging.getLogger(__name__)
FAIL_LIMIT = 6  # failed checks in a row before a source counts as "keeps failing" (about 3 days)


def company_key(website):
    return "co:" + net.domain_of(website)


def source_key(kind, ref):
    return "src:" + hashlib.sha1(f"{kind}|{ref}".encode()).hexdigest()[:16]


def record(db, key, *, company_id, source_id, company, link, reason, detail):
    """Remember (or refresh) a block. reason: bot / robots / failing."""
    now = now_iso()
    db.x("""INSERT INTO blocked(key, company_id, source_id, company, link, reason, detail, first_blocked, last_blocked)
            VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(key) DO UPDATE SET
              company_id=excluded.company_id, source_id=excluded.source_id, company=excluded.company,
              link=excluded.link, reason=excluded.reason, detail=excluded.detail,
              first_blocked=CASE WHEN blocked.resolved_at IS NOT NULL OR blocked.first_blocked IS NULL
                                 THEN excluded.first_blocked ELSE blocked.first_blocked END,
              last_blocked=excluded.last_blocked, resolved_at=NULL""",
         (key, company_id, source_id, company, link, reason, detail, now, now))


def resolve(db, key):
    """The site could be read again."""
    db.x("UPDATE blocked SET resolved_at=? WHERE key=? AND resolved_at IS NULL AND company IS NOT NULL",
         (now_iso(), key))


def describe(note):
    d = note["detail"]
    return f"{d} ({note['url']})" if note.get("url") else d


def pull(db):
    """Re-link Notion rows to local memory (so a lost database never makes duplicates)."""
    if not notion_sync.blocked_enabled():
        return
    for key, page_id in notion_sync.all_blocked_rows():
        if not key:
            continue
        if db.one("SELECT 1 FROM blocked WHERE key=?", (key,)):
            db.x("UPDATE blocked SET notion_page_id=? WHERE key=?", (page_id, key))
        else:  # placeholder: filled in if the site is blocked again
            db.x("INSERT INTO blocked(key, notion_page_id) VALUES(?,?)", (key, page_id))


def _sig(r):
    return "|".join(str(r[k] or "") for k in ("company", "link", "reason", "detail")) + \
        f"|{(r['last_blocked'] or '')[:10]}|{(r['first_blocked'] or '')[:10]}|{'ok' if r['resolved_at'] else 'blocked'}"


def push(db):
    rows = [r for r in db.q("SELECT * FROM blocked WHERE company IS NOT NULL")
            if _sig(r) != (r["notion_sig"] or "")]
    still = db.one("SELECT COUNT(*) n FROM blocked WHERE company IS NOT NULL AND resolved_at IS NULL")["n"]
    if not notion_sync.blocked_enabled():
        if still:
            log.warning("%d blocked sites not sent to Notion: NOTION_TOKEN is not set", still)
        return
    added = updated = 0
    for r in rows:
        if r["notion_page_id"] is None and r["resolved_at"]:
            # Blocked and readable again before Notion ever heard of it: nothing to report.
            db.x("UPDATE blocked SET notion_sig=? WHERE key=?", (_sig(r), r["key"]))
            continue
        try:
            if r["notion_page_id"]:
                notion_sync.update_blocked(r["notion_page_id"], r)
                updated += 1
            else:
                pid = notion_sync.add_blocked(r)
                db.x("UPDATE blocked SET notion_page_id=? WHERE key=?", (pid, r["key"]))
                added += 1
        except notion_sync.NotionError as e:
            log.error("Could not update the Blocked sites table: %s", e)
            break
        db.x("UPDATE blocked SET notion_sig=? WHERE key=?", (_sig(r), r["key"]))
    if added or updated:
        log.info("Blocked sites in Notion: %d added, %d updated (%d still blocked)", added, updated, still)
