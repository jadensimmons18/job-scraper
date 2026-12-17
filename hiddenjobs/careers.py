"""Find a company's careers page and work out what runs it: a known applicant system, or their own site."""
import logging
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from . import net

log = logging.getLogger(__name__)

# (kind, regex). The first group is the board identifier the fetchers need.
ATS_PATTERNS = [
    ("greenhouse", r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)"),
    ("greenhouse", r"greenhouse\.io/embed/job_board(?:/js)?\?for=([A-Za-z0-9_-]+)"),
    ("lever", r"jobs\.lever\.co/([A-Za-z0-9_.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)"),
    ("workday", r"(https?://[A-Za-z0-9-]+\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[A-Za-z0-9_-]+)"),
    ("workday", r"(https?://[A-Za-z0-9-]+\.myworkdaysite\.com/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+)"),
    ("smartrecruiters", r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)"),
    ("workable", r"apply\.workable\.com/([A-Za-z0-9_-]+)"),
    ("recruitee", r"([A-Za-z0-9-]+)\.recruitee\.com"),
    ("bamboohr", r"([A-Za-z0-9-]+)\.bamboohr\.com/(?:careers|jobs)"),
]
# Applicant systems without a simple public feed: their job list page is read by Claude like a company site.
OTHER_ATS = re.compile(
    r"https?://[^\s\"'<>]*(?:icims\.com|jobvite\.com|paylocity\.com/recruiting|ultipro\.com|ukg\.net|"
    r"adp\.com|taleo\.net|successfactors\.com|applytojob\.com|breezy\.hr|applicantpro\.com|"
    r"hrmdirect\.com|paycomonline\.net|governmentjobs\.com|schooljobs\.com|clearcompany\.com|"
    r"pinpointhq\.com|teamtailor\.com|rippling\.com/careers|rippling-ats\.com|jazzhr\.com|"
    r"careers-page\.com|myjobs\.adp\.com|recruiting\.paylocity\.com|phenompeople\.com|"
    r"brassring\.com|avature\.net|oraclecloud\.com/hcmUI/CandidateExperience|neogov\.com)[^\s\"'<>]*", re.I)
JUNK_URL = re.compile(r"privacy|policy|/api/|assets|\.js\b|\.css\b|\.png|\.svg|\{|login|signin|terms|cookie", re.I)

CAREER_LINK = re.compile(r"career|jobs?\b|join[- _]?(us|our|the)|work[- _]?(with|for)[- _]?us|employment|"
                         r"opportunit|hiring|open[- _]?positions|vacanc", re.I)
COMMON_PATHS = ["/careers", "/jobs", "/careers/", "/about/careers", "/company/careers", "/join-us",
                "/about-us/careers", "/employment", "/work-with-us", "/careers.html"]


def find_all_ats(html):
    """Every distinct job board referenced on a page (some employers have several, e.g. staff + faculty)."""
    hits = []
    for kind, pat in ATS_PATTERNS:
        for m in re.finditer(pat, html):
            ref = m.group(1)
            if kind == "recruitee" and ref in ("www", "app", "careers"):
                continue
            if kind == "workday":
                ref = ref.rstrip("/")
            if (kind, ref) not in hits:
                hits.append((kind, ref))
    if not hits:
        others = [m.group(0).split("#")[0].replace("&amp;", "&") for m in OTHER_ATS.finditer(html)]
        others = [u for u in others if not JUNK_URL.search(u)]
        others.sort(key=lambda u: 0 if re.search(r"career|job|search|opening", u, re.I) else 1)
        if others:
            hits.append(("other", others[0]))
    return hits[:6]


def find_ats(html, base_url=""):
    hits = find_all_ats(html)
    return hits[0] if hits else None


def _career_links(html, base):
    soup = BeautifulSoup(html, "html.parser")
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:")):
            continue
        text = " ".join(a.get_text(" ").split())[:80]
        if CAREER_LINK.search(text) or CAREER_LINK.search(href):
            links.append(urljoin(base, href))
    seen, out = set(), []
    for l in links:
        if l not in seen and "linkedin.com" not in l and "indeed.com" not in l:
            seen.add(l)
            out.append(l)
    # Links on the company's own domain (or a job board) first; random partner sites last.
    own = net.domain_of(base)
    out.sort(key=lambda l: 0 if (net.domain_of(l) == own or find_ats(l)) else 1)
    return out[:4]


def _fetch_html(url):
    r = net.get(url, check_robots=True, allow_redirects=True)
    if r is None or r.status_code != 200 or "html" not in r.headers.get("content-type", "html"):
        return None, url
    return r.text, r.url


JOB_LINK = re.compile(r"/(?:jobs?|careers?|positions?|openings?|postings?|requisitions?|vacanc(?:y|ies))/"
                      r"[^/?#]*[a-z][^/?#]{5,}", re.I)


def _lists_jobs(html, base):
    """True if the page itself links to several individual job postings on the same site."""
    own = net.domain_of(base)
    soup = BeautifulSoup(html, "html.parser")
    n = 0
    for a in soup.find_all("a", href=True):
        url = urljoin(base, a["href"])
        if net.domain_of(url) == own and JOB_LINK.search(urlparse(url).path):
            n += 1
            if n >= 3:
                return True
    return False


def _search_link(html, base):
    """A 'search all jobs' link on the same site, if any (often the full list lives there)."""
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        url = urljoin(base, a["href"]).split("?")[0].split("#")[0]
        if re.search(r"/(?:jobs|careers)/search/?$", url, re.I) and not JUNK_URL.search(url):
            return url
    return None


def detect(website):
    """Returns (results, block). results: list of (kind, ref, url), empty if nothing found; kind 'generic' =
    the company's own careers page. block: a net note if a bot check or robots.txt kept us out of the
    home page or a careers link on it (and so may be why nothing was found), else None.
    Call net.notes_reset() first."""
    home, home_url = _fetch_html(website)
    if home is None:
        b = net.blocks()
        return [], (b[0] if b else None)
    results = []
    linked = set()  # careers links the site itself shows (guessed paths like /careers.html don't count)

    def add(kind, ref, url):
        if kind in ("generic", "other") and JUNK_URL.search(ref):
            return
        if kind == "generic" and any(k == "generic" for k, _, _ in results):
            return  # one company-site page per company is enough; Claude follows its links
        if not any(k == kind and r == ref for k, r, _ in results):
            results.append((kind, ref, url))

    def inspect(html, url):
        for k, r in find_all_ats(html):
            add(k, r, url)
        if _lists_jobs(html, url):
            add("generic", _search_link(html, url) or url, url)

    inspect(home, home_url)
    if any(k != "generic" for k, _, _ in results):
        return results[:6], None

    candidates = _career_links(home, home_url)
    linked.update(candidates)
    root = f"{urlparse(home_url).scheme}://{urlparse(home_url).netloc}"
    candidates += [root + p for p in COMMON_PATHS if root + p not in candidates]
    landing = None
    for url in candidates[:6]:
        for k, r in find_all_ats(url):  # the link itself may point at a job board
            add(k, r, url)
        if results:
            break
        html, final = _fetch_html(url)
        if not html:
            continue
        inspect(html, final)
        # One more hop: careers landing pages often link to "View openings".
        subs = _career_links(html, final)[:2]
        linked.update(subs)
        for sub in subs:
            if sub == final:
                continue
            for k, r in find_all_ats(sub):
                add(k, r, sub)
            h2, f2 = _fetch_html(sub)
            if h2:
                inspect(h2, f2)
        if results:
            break
        if landing is None and (CAREER_LINK.search(final) or CAREER_LINK.search(html[:5000])):
            text = BeautifulSoup(html, "html.parser").get_text(" ")
            if re.search(r"career|position|opening|job", text, re.I):
                landing = final
    if not results and landing:
        add("generic", landing, landing)  # Claude reads it and follows "view openings" links
    if results:
        return results[:6], None
    block = next((b for b in net.blocks() if b["url"] in linked), None)
    return [], block
