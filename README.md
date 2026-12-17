# Hidden Job Market Finder

Finds entry-level software / ML / AI / full-stack / robotics jobs on **company careers pages** within
100 miles of Longwood, FL (plus remote roles at those companies). It never searches LinkedIn, Indeed or other job boards.

Every day at **10:00 and 16:00** on your Mac mini it:

1. **Finds employers** (weekly): OpenStreetMap + Google Places + your own `companies_extra.csv`.
   Claude Haiku skips organizations that would never hire developers (restaurants, salons, churches...).
2. **Finds each company's careers page** and works out what runs it:
   - Workday, Greenhouse, Lever, Ashby, SmartRecruiters, Workable, Recruitee, BambooHR → read through their public job feeds
   - The company's own system (or iCIMS, Taleo, ADP, NEOGOV, etc.) → Claude Haiku reads the page like a person would
     and follows "View all openings" links. Pages built with JavaScript are opened in a headless browser.
3. **Judges every new posting:** Claude Haiku answers yes/no per job title using `profile.md`; Claude Sonnet
   double-checks every "yes". Titles it has already judged are remembered and never re-sent.
4. **Adds matches to Notion** ("Hidden Job Market Tracker" → Jobs, newest postings first).
5. **Lists sites it couldn't read** in a second Notion table, **Blocked sites**, so you can check them by hand
   (see below).
6. **Emails you one digest** of matches that are genuinely new (posted today/yesterday, or appeared since the last check).
   Nothing older is ever emailed.

It remembers everything in `data/jobs.sqlite3`, and reads your **Applied** checkbox and **Status** back from Notion
every run, so stopping it, restarting it or rebooting never loses track. A job is never added twice.

---

## Setup on the Mac mini (about 15 minutes)

### 1. Copy this folder to the Mac
Put the `hidden-job-finder` folder somewhere permanent, e.g. `~/hidden-job-finder`.

### 2. Run the installer
```bash
cd ~/hidden-job-finder
bash install_mac.sh
```
This creates a Python environment, installs everything, creates `.env`, and schedules the 10:00 / 16:00 runs.

### 3. Fill in `.env` (open it in TextEdit)

| Setting | Where to get it |
|---|---|
| Claude | Easiest: run `ant auth login` once in Terminal (browser sign-in to the Claude Console, no key to copy). Or create an API key at console.anthropic.com → API Keys and paste it as `ANTHROPIC_API_KEY`. |
| `NOTION_TOKEN` | notion.so/my-integrations → **New integration** (Internal) → copy the secret. Then open the **Hidden Job Market Tracker** page in Notion → `•••` menu → **Connections** → add your integration (this covers both the Jobs and Blocked sites tables). |
| `GMAIL_ADDRESS`, `EMAIL_TO` | Replace `you@gmail.com` with your Gmail address (the account that sends the digest) and the address that should receive it (usually the same). |
| `GMAIL_APP_PASSWORD` | myaccount.google.com/apppasswords (2-Step Verification must be on) → create one named "Job finder" → paste the 16 characters. |
| `GOOGLE_PLACES_API_KEY` | console.cloud.google.com → new project → enable **Places API (New)** → Credentials → Create API key. Restrict the key to Places API. Recommended: Billing → Budgets & alerts → a $5 budget alert. |

### 4. Test, then do the first run
```bash
./venv/bin/python -m hiddenjobs test-notion
./venv/bin/python -m hiddenjobs test-email
./venv/bin/python -m hiddenjobs run
```
The **first run is long** (roughly 1–3 hours): it looks for careers pages at every company it found. Later runs only
check known pages and take far less time. Watch progress in `logs/finder.log`.

---

## Everyday use

- **Notion:** tick **Applied** when you apply (or set **Status**: Applied / Interviewing / Offer / Rejected /
  Not interested). Postings that vanish from the company's site for two checks are marked **Posting removed**
  (unless you already applied).
- **Blocked sites table** (same Notion page, below Jobs): one row per careers page it couldn't read, with
  **Why blocked**:
  - **Bot check**: the site showed a bot / CAPTCHA wall or "Access denied". Listed right away.
  - **robots.txt opt-out**: the site asks automated tools not to read that page. Listed right away.
  - **Keeps failing**: the page or job board failed 6 checks in a row (about 3 days). It then looks for the
    company's careers page again.

  Open the **Careers Link** yourself and tick **Checked** once you've looked (the script never changes that box).
  If a site becomes readable again, its **Status** switches to **Working again**. Blocked job pages are re-tried
  every check; a blocked company *homepage* is re-tried with the monthly careers-page re-check.
- **Change what counts as a match:** edit `profile.md` (plain English). It's the core prompt Claude uses.
- **Add a company you know about:** add a line to `companies_extra.csv` (`name,website`).
- **See what it knows:** `./venv/bin/python -m hiddenjobs status`
- **Run now:** `./venv/bin/python -m hiddenjobs run`
- **Stop the schedule:** `launchctl bootout gui/$(id -u)/com.hiddenjobs.finder` (run `bash install_mac.sh` again to restart it)

## Costs (estimates)

- **Google Places:** website look-ups are capped at 1,000 a month (`PLACES_MAX_DETAILS_PER_MONTH`), which is Google's
  free monthly allowance; the area searches only ask for place IDs, the cheapest kind of request. Expected ≈ $0/month.
  Google's free allowances can change, so set the budget alert.
- **Claude:** Haiku does almost all the work ($0.10 per million input tokens). The first run (thousands of
  titles and a few hundred careers pages) should be a few dollars; after that, only new postings and changed pages
  are sent, so expect a few dollars to ~$15 a month depending on how many company-run pages there are.
  Check usage at console.anthropic.com.

## Good to know

- Big job boards (e.g. hospital systems with thousands of postings on Workday) are searched with tech keywords
  ("software", "developer", "intern", "data", ...) instead of downloading every posting.
- The location check (within ~100 miles of Longwood, or remote) is done by Claude in the same yes/no call as the title.
- It's polite: about one request per second per site (slower for Workday, and whatever a site's robots.txt asks for),
  it honors robots.txt on company sites, and it skips any site that shows a bot check instead of trying to get past it.
- Some careers pages can't be read automatically. Bot checks, robots.txt opt-outs and repeated failures go to the
  **Blocked sites** table; pages that load but list no jobs (PDFs, "email us your resume") are just skipped.
- Files: `data/` holds the memory, `logs/` the logs. Deleting `data/` makes it start over; it re-reads your
  Notion rows so nothing already in Notion is added twice.
