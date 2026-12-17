"""Finding employers within the radius: OpenStreetMap + Google Places + your own list."""
import csv
import logging
import math
import time
from datetime import datetime

import requests

from . import config, llm, net
from .db import now_iso

log = logging.getLogger(__name__)

# Sites that are never a company's own careers page (job boards, social media, link shorteners).
BLOCKED_DOMAINS = {
    "linkedin.com", "indeed.com", "glassdoor.com", "ziprecruiter.com", "monster.com", "simplyhired.com",
    "careerbuilder.com", "dice.com", "facebook.com", "instagram.com", "twitter.com", "x.com", "yelp.com",
    "google.com", "goo.gl", "bit.ly", "linktr.ee", "wix.com", "squarespace.com", "godaddysites.com",
    "youtube.com", "tiktok.com", "nextdoor.com", "mapquest.com", "business.site", "wellfound.com",
    "handshake.com", "joinhandshake.com", "builtin.com", "snagajob.com", "usajobs.gov",
}

# --------------------------------------------------------------------------------------------
# OpenStreetMap (free)
# --------------------------------------------------------------------------------------------
OVERPASS_URLS = ["https://overpass-api.de/api/interpreter",
                 "https://overpass.private.coffee/api/interpreter",
                 "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
                 "https://overpass.kumi.systems/api/interpreter"]
# Overpass refuses browser-like user agents, so it gets a plain one.
OVERPASS_HEADERS = {"User-Agent": "HiddenJobFinder/1.0 (personal job search script)"}

# Smaller queries are far less likely to time out on busy servers.
OSM_FILTERS = [
    ['["office"]'],
    ['["company"]', '["industrial"]', '["landuse"="industrial"]["name"]', '["man_made"="works"]'],
    ['["amenity"~"^(university|college|hospital|research_institute|townhall|courthouse)$"]',
     '["healthcare"="hospital"]', '["government"]', '["research"]'],
]


def _overpass(query):
    for attempt in range(3):
        for url in OVERPASS_URLS:
            try:
                r = requests.post(url, data={"data": query}, headers=OVERPASS_HEADERS, timeout=400)
            except requests.RequestException as e:
                log.debug("Overpass %s: %s", url, e)
                continue
            if r.status_code == 200:
                try:
                    return r.json().get("elements", [])
                except ValueError:
                    pass
            log.debug("Overpass %s answered %s", url, r.status_code)
        wait = 60 * (attempt + 1)
        log.info("OpenStreetMap servers busy; retrying in %ds", wait)
        time.sleep(wait)
    return None


def from_openstreetmap():
    a = f"(around:{config.RADIUS_METERS},{config.HOME_LAT},{config.HOME_LON})"
    elements, failed = [], 0
    for group in OSM_FILTERS:
        parts = "".join(f'nwr{a}{f}["{web}"];' for f in group for web in ("website", "contact:website", "url"))
        got = _overpass(f"[out:json][timeout:300];({parts});out tags center;")
        if got is None:
            failed += 1
            continue
        elements += got
    if failed:
        log.warning("%d of %d OpenStreetMap queries failed; they'll be retried at the next discovery",
                    failed, len(OSM_FILTERS))
    out = []
    for e in elements:
        t = e.get("tags", {})
        name = t.get("name") or t.get("operator") or t.get("brand")
        site = t.get("website") or t.get("contact:website") or t.get("url")
        if not name or not site:
            continue
        cat = next((f"{k}={t[k]}" for k in ("office", "industrial", "amenity", "healthcare", "government",
                                            "research", "company", "man_made") if k in t), "")
        out.append({"name": name, "website": site, "category": cat, "origin": "osm"})
    log.info("OpenStreetMap returned %d organizations with websites", len(out))
    return out, failed == 0


# --------------------------------------------------------------------------------------------
# Google Places (API New). Cheap IDs-only searches over a grid, then a paid website look-up
# (Place Details) only for places never seen before, capped per month.
# --------------------------------------------------------------------------------------------
PLACES_QUERIES = [
    "software company", "technology company", "IT services company", "engineering firm",
    "defense contractor", "aerospace company", "simulation and training company", "robotics company",
    "data analytics company", "web development agency", "video game studio", "manufacturing company",
    "research laboratory", "hospital", "university", "bank corporate office", "insurance company headquarters",
    "corporate headquarters", "startup incubator", "electronics company",
]
CELL_DEG = 0.5


def _grid_cells():
    lat_r = config.RADIUS_MILES / 69.0
    lon_r = config.RADIUS_MILES / (69.0 * math.cos(math.radians(config.HOME_LAT)))
    lat = config.HOME_LAT - lat_r
    while lat < config.HOME_LAT + lat_r:
        lon = config.HOME_LON - lon_r
        while lon < config.HOME_LON + lon_r:
            clat, clon = lat + CELL_DEG / 2, lon + CELL_DEG / 2
            if _miles(clat, clon, config.HOME_LAT, config.HOME_LON) <= config.RADIUS_MILES + 25:
                yield (lat, lon, lat + CELL_DEG, lon + CELL_DEG)
            lon += CELL_DEG
        lat += CELL_DEG


def _miles(a1, o1, a2, o2):
    r = 3958.8
    p1, p2 = math.radians(a1), math.radians(a2)
    dp, dl = p2 - p1, math.radians(o2 - o1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _places_ids():
    key = config.GOOGLE_PLACES_API_KEY
    ids = set()
    headers = {"X-Goog-Api-Key": key, "X-Goog-FieldMask": "places.id,nextPageToken"}
    cells = list(_grid_cells())
    log.info("Google Places: %d grid cells x %d searches", len(cells), len(PLACES_QUERIES))
    for (s, w, n, e) in cells:
        for query in PLACES_QUERIES:
            body = {"textQuery": query, "pageSize": 20,
                    "locationRestriction": {"rectangle": {"low": {"latitude": s, "longitude": w},
                                                          "high": {"latitude": n, "longitude": e}}}}
            for _page in range(3):
                r = net.post("https://places.googleapis.com/v1/places:searchText", json=body, headers=headers)
                if r is None or r.status_code != 200:
                    if r is not None and r.status_code in (400, 401, 403):
                        log.error("Google Places refused the request: %s", r.text[:300])
                        return ids
                    break
                data = r.json()
                ids.update(p["id"] for p in data.get("places", []))
                tok = data.get("nextPageToken")
                if not tok:
                    break
                body["pageToken"] = tok
    return ids


def from_google_places(db):
    if not config.GOOGLE_PLACES_API_KEY:
        log.info("No GOOGLE_PLACES_API_KEY set; skipping Google Places")
        return []
    last = db.get("last_places_sweep")
    if last and (datetime.now() - datetime.fromisoformat(last)).days < config.DISCOVERY_EVERY_DAYS:
        return []
    ids = _places_ids()
    if ids:
        db.set("last_places_sweep", datetime.now().isoformat(timespec="seconds"))
    log.info("Google Places found %d places", len(ids))
    for pid in ids:
        db.x("INSERT OR IGNORE INTO places_seen(place_id) VALUES(?)", (pid,))

    month = datetime.now().strftime("%Y-%m")
    used = int(db.get(f"places_details_{month}", 0))
    todo = [r["place_id"] for r in db.q("SELECT place_id FROM places_seen WHERE looked_up=0")]
    budget = max(0, config.PLACES_MAX_DETAILS_PER_MONTH - used)
    if len(todo) > budget:
        log.info("Looking up %d of %d new places this month (monthly cap %d); the rest wait for next month",
                 budget, len(todo), config.PLACES_MAX_DETAILS_PER_MONTH)
    out = []
    headers = {"X-Goog-Api-Key": config.GOOGLE_PLACES_API_KEY,
               "X-Goog-FieldMask": "id,displayName,websiteUri,primaryType,businessStatus"}
    for pid in todo[:budget]:
        r = net.get(f"https://places.googleapis.com/v1/places/{pid}", headers=headers)
        used += 1
        db.set(f"places_details_{month}", used)
        if r is None or r.status_code != 200:
            continue
        db.x("UPDATE places_seen SET looked_up=1 WHERE place_id=?", (pid,))
        d = r.json()
        if d.get("businessStatus") not in (None, "OPERATIONAL") or not d.get("websiteUri"):
            continue
        out.append({"name": d.get("displayName", {}).get("text", ""), "website": d["websiteUri"],
                    "category": d.get("primaryType", ""), "origin": "places"})
    log.info("Google Places: %d new organizations with websites", len(out))
    return out


# --------------------------------------------------------------------------------------------
# Your own list: companies_extra.csv with columns name,website
# --------------------------------------------------------------------------------------------
def from_extra_file():
    p = config.EXTRA_COMPANIES_PATH
    if not p.exists():
        return []
    out = []
    with p.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(l for l in f if not l.lstrip().startswith("#")):
            if row.get("name") and row.get("website"):
                out.append({"name": row["name"].strip(), "website": row["website"].strip(),
                            "category": "added by you", "origin": "manual"})
    return out


def _clean_site(site):
    site = site.strip().split()[0].rstrip("/")
    if not site.startswith("http"):
        site = "https://" + site
    return site


def discover(db):
    osm, osm_ok = from_openstreetmap()
    found = from_extra_file() + osm + from_google_places(db)
    added = 0
    for c in found:
        try:
            site = _clean_site(c["website"])
        except IndexError:
            continue
        dom = net.domain_of(site)
        if not dom or "." not in dom or dom in BLOCKED_DOMAINS:
            continue
        if db.add_company(c["name"][:200], site, dom, c["origin"], c["category"]):
            added += 1
            if c["origin"] == "manual":
                db.x("UPDATE companies SET relevant=1 WHERE domain=?", (dom,))
    log.info("Discovery: %d organizations found, %d new", len(found), added)

    # Ask Haiku which new organizations are worth checking.
    rows = db.q("SELECT id, name, category, website FROM companies WHERE relevant IS NULL")
    for i in range(0, len(rows), 80):
        batch = [dict(r) for r in rows[i:i + 80]]
        verdicts = llm.classify_companies(batch)
        for c, ok in zip(batch, verdicts):
            if ok is not None:
                db.x("UPDATE companies SET relevant=? WHERE id=?", (1 if ok else 0, c["id"]))
    n_rel = db.one("SELECT COUNT(*) n FROM companies WHERE relevant=1")["n"]
    log.info("%d organizations kept as possible software employers", n_rel)
    if osm_ok:
        db.set("last_discovery", now_iso())
    else:  # try the whole discovery again next run instead of waiting a week
        log.warning("Discovery incomplete; it will run again next time")
    return added
