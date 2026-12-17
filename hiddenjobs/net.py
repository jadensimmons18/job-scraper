"""HTTP helpers: one polite session per thread, per-site pacing, robots.txt for company websites."""
import logging
import re
import threading
import time
from urllib import robotparser
from urllib.parse import urlparse

import requests

from . import config

log = logging.getLogger(__name__)
_local = threading.local()
_last_hit = {}
_hit_lock = threading.Lock()
_robots = {}
_robots_lock = threading.Lock()
MIN_GAP_SECONDS = 1.0  # at most ~1 request per second to any one site
SLOW_HOSTS = {"myworkdayjobs.com": 2.5, "myworkdaysite.com": 2.5}  # sites that rate-limit quickly


# ------------------------------------------------------------------ notes about blocked pages
# Each worker thread handles one company/careers source at a time. It resets its notes first, and
# afterwards reads them to tell "blocked by a bot check / robots.txt" apart from ordinary failures.
def notes_reset():
    _local.notes = []


def _note(kind, url, detail):
    if not hasattr(_local, "notes"):
        _local.notes = []
    _local.notes.append({"kind": kind, "url": url, "detail": detail})


def blocks():
    """Bot-check and robots.txt notes since the last reset, oldest first."""
    return [n for n in getattr(_local, "notes", []) if n["kind"] in ("bot", "robots")]


def last_error():
    errs = [n for n in getattr(_local, "notes", []) if n["kind"] == "error"]
    return errs[-1] if errs else None


# Phrases that only show up on bot-check / CAPTCHA walls. Only trusted on short pages (walls are short),
# so a normal careers page that happens to mention "captcha" in a form isn't mistaken for one.
_WALLS = [
    ("Cloudflare", re.compile(r"cf_chl_|cf-chl-|Just a moment\.\.\.|Attention Required! \| Cloudflare|"
                              r"Enable JavaScript and cookies to continue|cf-browser-verification", re.I)),
    ("Imperva/Incapsula", re.compile(r"_Incapsula_Resource|Incapsula incident|Request unsuccessful\. Incapsula|"
                                     r"Pardon Our Interruption", re.I)),
    ("DataDome", re.compile(r"captcha-delivery\.com|datadome", re.I)),
    ("PerimeterX", re.compile(r"px-captcha|perimeterx|Press & Hold to confirm", re.I)),
    ("Akamai", re.compile(r"Access Denied.{0,400}(?:Reference #|errors\.edgesuite\.net)", re.I | re.S)),
    ("Sucuri", re.compile(r"Sucuri WebSite Firewall|sucuri\.net/privacy-policy", re.I)),
    ("AWS WAF", re.compile(r"AwsWafIntegration|awswaf\.com|challenge\.js.{0,200}aws", re.I | re.S)),
    ("CAPTCHA", re.compile(r"verify (?:that )?you are (?:a )?human|are you a robot|unusual traffic from your|"
                           r"access to this page has been denied|automated (?:queries|requests|access)|"
                           r"g-recaptcha|h-captcha|hcaptcha\.com|recaptcha/api|challenges\.cloudflare\.com/turnstile",
                           re.I)),
]


def _visible_len(html):
    t = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    return len(" ".join(t.split()))


def wall_in_html(html):
    """Name of the bot wall if this HTML is a bot-check / CAPTCHA page instead of real content, else None."""
    if not html or _visible_len(html) > 2500:
        return None
    for name, pat in _WALLS:
        if pat.search(html[:300_000]):
            return f"{name} bot check" if name != "CAPTCHA" else "CAPTCHA / human check"
    return None


def wall_reason(r):
    """Why this response is a bot wall rather than the real page, or None if it looks normal."""
    h = {k.lower(): v.lower() for k, v in r.headers.items()}
    if h.get("cf-mitigated") == "challenge":
        return "Cloudflare bot check"
    if h.get("x-amzn-waf-action") in ("challenge", "captcha"):
        return "AWS WAF bot check"
    ctype = h.get("content-type", "")
    html = r.text if ("html" in ctype or not ctype) else ""
    found = wall_in_html(html)
    if found:
        return found
    if r.status_code == 403:
        return "Access denied (HTTP 403)"
    if r.status_code == 202 and html and _visible_len(html) < 600:
        return "Bot check (HTTP 202 challenge page)"
    return None


def session():
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": config.USER_AGENT,
                          "Accept-Language": "en-US,en;q=0.9"})
        _local.s = s
    return s


def host_of(url):
    return (urlparse(url).hostname or "").lower()


def domain_of(url):
    """example.com from https://www.careers.example.com/x (good enough for de-duplicating companies)."""
    h = host_of(url if "://" in url else "http://" + url)
    if h.startswith("www."):
        h = h[4:]
    parts = h.split(".")
    if len(parts) > 2 and parts[-2] in ("co", "com", "org", "net", "ac", "gov", "edu") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else h


_crawl_delay = {}  # host -> seconds asked for in robots.txt


def _gap(h):
    for suffix, gap in SLOW_HOSTS.items():
        if h.endswith(suffix):
            return gap
    return max(MIN_GAP_SECONDS, min(_crawl_delay.get(h, 0), 30))


def _pace(url):
    h = host_of(url)
    gap = _gap(h)
    key = h
    while True:
        with _hit_lock:
            wait = _last_hit.get(key, 0) + gap - time.monotonic()
            if wait <= 0:
                _last_hit[key] = time.monotonic()
                return
        time.sleep(wait)


def allowed_by_robots(url):
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    with _robots_lock:
        rp = _robots.get(base)
    if rp is None:
        rp = robotparser.RobotFileParser()
        robots_text = ""
        try:
            r = session().get(base + "/robots.txt", timeout=10)
            if r.status_code == 200:
                robots_text = r.text
                rp.parse(r.text.splitlines())
            else:
                rp.parse([])  # no robots.txt = allowed
        except requests.RequestException:
            rp.parse([])
        with _robots_lock:
            _robots[base] = rp
        try:
            delay = rp.crawl_delay(config.USER_AGENT) or rp.crawl_delay("*")
        except AttributeError:
            delay = None
        if not delay:  # the standard parser misses Crawl-delay lines separated by a blank line
            found = re.findall(r"(?im)^\s*crawl-delay\s*:\s*([\d.]+)", robots_text)
            delay = max((float(x) for x in found), default=None)
        if delay:
            _crawl_delay[(p.hostname or "").lower()] = float(delay)
    return rp.can_fetch(config.USER_AGENT, url)


def _request(method, url, **kw):
    """Paced request that backs off and retries when a site says 'slow down' (429/503)."""
    kw.setdefault("timeout", config.REQUEST_TIMEOUT)
    for attempt in range(4):
        _pace(url)
        try:
            r = session().request(method, url, **kw)
        except requests.Timeout:
            _note("error", url, "timed out")
            return None
        except requests.RequestException as e:
            log.debug("%s %s failed: %s", method, url, e)
            _note("error", url, "could not connect" if isinstance(e, requests.ConnectionError) else type(e).__name__)
            return None
        wall = wall_reason(r)
        if wall:  # never try to get past these: treat the page as unreadable and report it
            log.debug("%s: %s", url, wall)
            _note("bot", url, wall)
            return None
        if r.status_code not in (429, 503) or attempt == 3:
            if r.status_code >= 400:
                _note("error", url, f"HTTP {r.status_code}")
            return r
        try:
            wait = min(float(r.headers.get("Retry-After", "")), 90)
        except ValueError:
            wait = 10 * (attempt + 1) ** 2
        log.debug("%s asked us to slow down; waiting %.0fs", host_of(url), wait)
        time.sleep(wait)
    return None


def get(url, *, check_robots=False, **kw):
    if check_robots and not allowed_by_robots(url):
        log.debug("robots.txt disallows %s", url)
        _note("robots", url, "the site's robots.txt asks automated tools not to read this page")
        return None
    return _request("GET", url, **kw)


def post(url, **kw):
    return _request("POST", url, **kw)


def get_json(url, **kw):
    r = get(url, **kw)
    if r is None or r.status_code != 200:
        return None
    try:
        return r.json()
    except ValueError:
        _note("error", url, "the response wasn't the expected data")
        return None
