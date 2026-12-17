"""Notion tracker: add new matches, read back what you've applied to, flag postings that disappeared."""
import logging
import time

import requests

from . import config

log = logging.getLogger(__name__)
API = "https://api.notion.com/v1"
VERSION = "2025-09-03"


class NotionError(RuntimeError):
    pass


def _headers():
    return {"Authorization": f"Bearer {config.NOTION_TOKEN}", "Notion-Version": VERSION,
            "Content-Type": "application/json"}


def _call(method, path, body=None):
    for attempt in range(5):
        r = requests.request(method, API + path, headers=_headers(), json=body, timeout=30)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(float(r.headers.get("Retry-After", 2 ** attempt)))
            continue
        if r.status_code >= 400:
            raise NotionError(f"Notion {r.status_code}: {r.text[:400]}")
        time.sleep(0.35)  # Notion allows ~3 requests/second
        return r.json()
    raise NotionError("Notion kept rate-limiting or failing")


def enabled():
    return bool(config.NOTION_TOKEN and config.NOTION_DATA_SOURCE_ID)


def blocked_enabled():
    return bool(config.NOTION_TOKEN and config.NOTION_BLOCKED_DATA_SOURCE_ID)


def _text(v):
    return [{"type": "text", "text": {"content": (v or "")[:1900]}}]


def add_job(job, source_label, found_iso):
    props = {
        "Job Title": {"title": _text(job["title"])},
        "Company": {"rich_text": _text(job["company"])},
        "Applied": {"checkbox": False},
        "Status": {"select": {"name": "New"}},
        "Found": {"date": {"start": found_iso}},
        "Location": {"rich_text": _text(job.get("location") or ("Remote" if job.get("remote") else ""))},
        "Remote": {"checkbox": bool(job.get("remote"))},
        "Source": {"select": {"name": source_label}},
        "Why it matched": {"rich_text": _text(job.get("reason"))},
        "Job Key": {"rich_text": _text(job["key"])},
    }
    if job.get("url"):
        props["Apply Link"] = {"url": job["url"][:1900]}
    if job.get("posted_at"):
        props["Posted"] = {"date": {"start": job["posted_at"]}}
    page = _call("POST", "/pages", {
        "parent": {"type": "data_source_id", "data_source_id": config.NOTION_DATA_SOURCE_ID},
        "properties": props})
    return page["id"]


def all_rows():
    """Yields (job_key, page_id, applied, status) for every row in the tracker."""
    cursor = None
    while True:
        body = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        d = _call("POST", f"/data_sources/{config.NOTION_DATA_SOURCE_ID}/query", body)
        for p in d.get("results", []):
            pr = p.get("properties", {})
            key = "".join(t.get("plain_text", "") for t in pr.get("Job Key", {}).get("rich_text", []))
            applied = pr.get("Applied", {}).get("checkbox", False)
            status = (pr.get("Status", {}).get("select") or {}).get("name")
            yield key, p["id"], applied, status
        if not d.get("has_more"):
            return
        cursor = d.get("next_cursor")


def set_status(page_id, status):
    _call("PATCH", f"/pages/{page_id}", {"properties": {"Status": {"select": {"name": status}}}})


# ------------------------------------------------------------------------- "Blocked sites" table
WHY = {"bot": "Bot check", "robots": "robots.txt opt-out", "failing": "Keeps failing"}


def _blocked_props(row, create):
    props = {
        "Company": {"title": _text(row["company"])},
        "Why blocked": {"select": {"name": WHY.get(row["reason"], "Keeps failing")}},
        "Details": {"rich_text": _text(row["detail"])},
        "Status": {"select": {"name": "Working again" if row["resolved_at"] else "Blocked"}},
        "First blocked": {"date": {"start": row["first_blocked"][:10]}},
        "Last blocked": {"date": {"start": row["last_blocked"][:10]}},
        "Careers Link": {"url": (row["link"] or "")[:1900] or None},
    }
    if create:  # "Checked" is yours: set once, never overwritten
        props["Checked"] = {"checkbox": False}
        props["Block Key"] = {"rich_text": _text(row["key"])}
    return props


def add_blocked(row):
    page = _call("POST", "/pages", {
        "parent": {"type": "data_source_id", "data_source_id": config.NOTION_BLOCKED_DATA_SOURCE_ID},
        "properties": _blocked_props(row, create=True)})
    return page["id"]


def update_blocked(page_id, row):
    _call("PATCH", f"/pages/{page_id}", {"properties": _blocked_props(row, create=False)})


def all_blocked_rows():
    """Yields (block_key, page_id) for every row in the Blocked sites table."""
    cursor = None
    while True:
        body = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        d = _call("POST", f"/data_sources/{config.NOTION_BLOCKED_DATA_SOURCE_ID}/query", body)
        for p in d.get("results", []):
            pr = p.get("properties", {})
            key = "".join(t.get("plain_text", "") for t in pr.get("Block Key", {}).get("rich_text", []))
            yield key, p["id"]
        if not d.get("has_more"):
            return
        cursor = d.get("next_cursor")
