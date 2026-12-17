"""Pull the current openings from one careers source.

Every fetcher returns a list of dicts: id, title, location, url, posted (ISO date/datetime or None), remote.
Returning None means the fetch failed (the source is retried next run; nothing is marked as removed).
"""
import hashlib
import logging
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from . import config, llm, net

log = logging.getLogger(__name__)

TECH_SEARCH_TERMS = ["software", "developer", "engineer", "programmer", "data", "machine learning", "AI",
                     "intern", "robotics", "full stack", "web", "graduate", "technology", "analyst"]


def _iso_from_ms(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds") if ms else None


def _remote(*texts):
    return any(t and re.search(r"\bremote\b|work from home|telecommut", str(t), re.I) for t in texts)


# ---------------------------------------------------------------------------------------- ATS
def greenhouse(ref):
    d = net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{ref}/jobs")
    if d is None:
        return None
    return [{"id": str(j["id"]), "title": j.get("title", ""), "location": (j.get("location") or {}).get("name"),
             "url": j.get("absolute_url"), "posted": j.get("first_published"),
             "remote": _remote((j.get("location") or {}).get("name"))} for j in d.get("jobs", [])]


def lever(ref):
    d = net.get_json(f"https://api.lever.co/v0/postings/{ref}?mode=json")
    if d is None or not isinstance(d, list):
        return None
    out = []
    for j in d:
        cat = j.get("categories") or {}
        loc = cat.get("location") or ", ".join(cat.get("allLocations") or [])
        out.append({"id": j["id"], "title": j.get("text", ""), "location": loc, "url": j.get("hostedUrl"),
                    "posted": _iso_from_ms(j.get("createdAt")),
                    "remote": j.get("workplaceType") == "remote" or _remote(loc)})
    return out


def ashby(ref):
    d = net.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{ref}")
    if d is None:
        return None
    return [{"id": j.get("id") or j.get("jobUrl"), "title": j.get("title", ""), "location": j.get("location"),
             "url": j.get("jobUrl"), "posted": j.get("publishedAt"),
             "remote": bool(j.get("isRemote")) or _remote(j.get("location"))} for j in d.get("jobs", [])]


def smartrecruiters(ref):
    out, offset = [], 0
    while True:
        d = net.get_json(f"https://api.smartrecruiters.com/v1/companies/{ref}/postings?limit=100&offset={offset}")
        if d is None:
            return None  # partial results would make other jobs look removed
        for j in d.get("content", []):
            loc = j.get("location") or {}
            locs = ", ".join(x for x in (loc.get("city"), loc.get("region")) if x)
            out.append({"id": j["id"], "title": j.get("name", ""), "location": locs,
                        "url": f"https://jobs.smartrecruiters.com/{ref}/{j['id']}", "posted": j.get("releasedDate"),
                        "remote": bool(loc.get("remote")) or _remote(locs)})
        offset += 100
        if offset >= d.get("totalFound", 0) or offset > 3000:
            return out


def workable(ref):
    out, body = [], {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
    url = f"https://apply.workable.com/api/v3/accounts/{ref}/jobs"
    for _ in range(30):
        r = net.post(url, json=body)
        if r is None or r.status_code != 200:
            return None
        d = r.json()
        for j in d.get("results", []):
            loc = j.get("location") or {}
            locs = ", ".join(x for x in (loc.get("city"), loc.get("region")) if x)
            out.append({"id": j["shortcode"], "title": j.get("title", ""), "location": locs,
                        "url": f"https://apply.workable.com/{ref}/j/{j['shortcode']}/", "posted": j.get("published"),
                        "remote": bool(j.get("remote")) or _remote(locs)})
        if not d.get("nextPage"):
            break
        body["token"] = d["nextPage"]
    return out


def recruitee(ref):
    d = net.get_json(f"https://{ref}.recruitee.com/api/offers/")
    if d is None:
        return None
    return [{"id": str(j["id"]), "title": j.get("title", ""), "location": j.get("location"),
             "url": j.get("careers_url"), "posted": j.get("published_at") or j.get("created_at"),
             "remote": bool(j.get("remote")) or _remote(j.get("location"))} for j in d.get("offers", [])]


def bamboohr(ref):
    d = net.get_json(f"https://{ref}.bamboohr.com/careers/list", headers={"Accept": "application/json"})
    if d is None:
        return None
    out = []
    for j in d.get("result", []):
        loc = j.get("location") or {}
        locs = ", ".join(x for x in (loc.get("city"), loc.get("state")) if x)
        out.append({"id": str(j["id"]), "title": j.get("jobOpeningName", ""), "location": locs,
                    "url": f"https://{ref}.bamboohr.com/careers/{j['id']}", "posted": None,
                    "remote": bool(j.get("isRemote")) or _remote(locs)})
    return out


def _workday_posted(text):
    if not text:
        return None
    t = text.lower()
    today = date.today()
    if "today" in t:
        return today.isoformat()
    if "yesterday" in t:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*days?\s*ago", t)
    if m:
        return (today - timedelta(days=int(m.group(1)))).isoformat()
    return None


def workday(ref):
    """ref is the public board URL, e.g. https://acme.wd5.myworkdayjobs.com/en-US/Acme_Careers"""
    p = urlparse(ref)
    host = p.netloc
    segs = [s for s in p.path.split("/") if s and not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", s)]
    if "myworkdaysite.com" in host and len(segs) >= 3:  # /recruiting/<tenant>/<site>
        tenant, site = segs[1], segs[2]
    else:
        tenant, site = host.split(".")[0], segs[-1] if segs else ""
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"

    def page(offset, search=""):
        r = net.post(api, json={"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": search},
                     headers={"Accept": "application/json"})
        if r is None or r.status_code != 200:
            return None
        return r.json()

    def collect(search="", max_pages=250):
        first = page(0, search)
        if first is None:
            return None, 0
        total = first.get("total", 0)
        posts = list(first.get("jobPostings", []))
        if not search and total > config.WORKDAY_FULL_SCAN_LIMIT:
            return posts, total
        off = 20
        while off < total and off < max_pages * 20:
            d = page(off, search)
            if not d:
                return None, total  # cut off part-way: treat as failed, retry next run
            posts += d.get("jobPostings", [])
            off += 20
        return posts, total

    posts, total = collect()
    if posts is None:
        return None
    if total > config.WORKDAY_FULL_SCAN_LIMIT:
        # Huge board (hospital systems etc.): search tech terms instead of downloading thousands of postings.
        # Results come back most-relevant first, so the first 10 pages per term are plenty.
        posts = []
        for term in TECH_SEARCH_TERMS:
            got, _ = collect(term, max_pages=10)
            if got is None:
                return None
            posts += got
    out, seen = [], set()
    for j in posts:
        path = j.get("externalPath") or ""
        if not path or path in seen:
            continue
        seen.add(path)
        loc = j.get("locationsText") or ""
        out.append({"id": path, "title": j.get("title", ""), "location": loc,
                    "url": f"https://{host}/{site}{path}", "posted": _workday_posted(j.get("postedOn")),
                    "remote": _remote(loc, j.get("remoteType"))})
    return out


# ------------------------------------------------------------------------------- generic pages
def _page_text(html, base):
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "header", "footer", "nav", "form", "iframe"]):
        tag.decompose()
    for a in soup.find_all("a", href=True):
        label = " ".join(a.get_text(" ").split())
        if label:
            a.replace_with(f" [{label}]({urljoin(base, a['href'])}) ")
    text = re.sub(r"\n\s*\n+", "\n", soup.get_text("\n"))
    text = re.sub(r"[ \t]+", " ", text).strip()
    return text[:60_000]


def _render_with_browser(url):
    """For careers pages built with JavaScript. Optional: needs `pip install playwright && playwright install chromium`."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(user_agent=config.USER_AGENT)
            pg.goto(url, wait_until="networkidle", timeout=45000)
            pg.wait_for_timeout(1500)
            html = pg.content()
            b.close()
            return html
    except Exception as e:  # noqa: BLE001 - any browser failure just means "skip rendering"
        log.debug("Browser render failed for %s: %s", url, e)
        return None


def _fetch_page_text(url):
    r = net.get(url, check_robots=True)
    if r is None or r.status_code != 200:
        return None, url
    html, final = r.text, r.url
    hit = None
    from .careers import find_ats  # local import avoids a cycle
    text = _page_text(html, final)
    from .careers import _lists_jobs
    if len(text) < 600 or not _lists_jobs(html, final):  # likely filled in by JavaScript
        rendered = _render_with_browser(final)
        if rendered and net.wall_in_html(rendered):  # the browser got a bot check: keep what we already have
            log.debug("Browser render of %s hit a bot check", final)
            rendered = None
        if rendered:
            hit = find_ats(rendered)
            text = _page_text(rendered, final)
    return (text, final) if not hit else (("__ATS__", hit), final)


def _parse_posted(s):
    if not s:
        return None
    s = s.strip().lower()
    today = date.today()
    if "today" in s or "just" in s or re.search(r"\d+\s*(hours?|hrs?|minutes?|mins?)\s*ago", s):
        return today.isoformat()
    if "yesterday" in s:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*days?\s*ago", s)
    if m:
        return (today - timedelta(days=int(m.group(1)))).isoformat()
    m = re.search(r"(\d+)\+?\s*weeks?\s*ago", s)
    if m:
        return (today - timedelta(weeks=int(m.group(1)))).isoformat()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%b %d %Y"):
        try:
            return datetime.strptime(s.title() if "%b" in fmt or "%B" in fmt else s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def generic(ref, company, source_row=None, db=None):
    """A company's own careers page (or an applicant system without a public feed): Claude reads it."""
    text, final = _fetch_page_text(ref)
    if text is None:
        return None
    if isinstance(text, tuple):  # JS page turned out to embed a known system; caller re-routes
        return {"reroute": text[1]}
    # Hash without digits so changing timestamps/counters don't force a new Claude read.
    h = hashlib.sha256(re.sub(r"\d+", "", text.lower()).encode()).hexdigest()
    if source_row is not None and db is not None and source_row["page_hash"] == h:
        return "unchanged"
    result = llm.extract_listings(text, final, company)
    if result is None:
        return None
    listings = list(result.listings)
    # Follow up to 3 "view all openings"/next-page links, same as a person would.
    for more in result.more_listings_urls[:3]:
        from .careers import find_ats
        hit = find_ats(more)
        if hit and hit[0] != "other":
            return {"reroute": hit}
        t2, f2 = _fetch_page_text(more)
        if t2 and not isinstance(t2, tuple):
            r2 = llm.extract_listings(t2, f2, company)
            if r2:
                listings += r2.listings
    if db is not None and source_row is not None:
        db.x("UPDATE sources SET page_hash=? WHERE id=?", (h, source_row["id"]))
    out, seen = [], set()
    for l in listings:
        url = urljoin(final, l.url) if l.url else final
        jid = url if l.url else f"{final}#{l.title}"
        if jid in seen:
            continue
        seen.add(jid)
        out.append({"id": jid, "title": l.title, "location": l.location, "url": url,
                    "posted": _parse_posted(l.posted), "remote": l.remote or _remote(l.location)})
    return out


def public_url(kind, ref):
    """The careers link a person would open for this source."""
    return {
        "greenhouse": f"https://job-boards.greenhouse.io/{ref}",
        "lever": f"https://jobs.lever.co/{ref}",
        "ashby": f"https://jobs.ashbyhq.com/{ref}",
        "smartrecruiters": f"https://jobs.smartrecruiters.com/{ref}",
        "workable": f"https://apply.workable.com/{ref}",
        "recruitee": f"https://{ref}.recruitee.com",
        "bamboohr": f"https://{ref}.bamboohr.com/careers",
    }.get(kind, ref)  # workday / generic / other: ref is already the URL


FETCHERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "smartrecruiters": smartrecruiters,
            "workable": workable, "recruitee": recruitee, "bamboohr": bamboohr, "workday": workday}
SOURCE_LABEL = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "smartrecruiters": "SmartRecruiters",
                "workable": "Workable", "recruitee": "Recruitee", "bamboohr": "BambooHR", "workday": "Workday",
                "generic": "Company site", "other": "Other ATS"}
