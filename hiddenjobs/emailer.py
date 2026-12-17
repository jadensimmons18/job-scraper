"""One digest email per check, listing only freshly posted matches."""
import html
import logging
import smtplib
from email.message import EmailMessage

from . import config

log = logging.getLogger(__name__)


def enabled():
    return bool(config.GMAIL_ADDRESS and config.GMAIL_APP_PASSWORD and config.EMAIL_TO)


def send_digest(jobs):
    if not jobs or not enabled():
        return False
    n = len(jobs)
    msg = EmailMessage()
    msg["Subject"] = f"{n} new hidden-market job{'s' if n != 1 else ''} near Longwood"
    msg["From"] = config.GMAIL_ADDRESS
    msg["To"] = config.EMAIL_TO

    lines, rows = [], []
    for j in jobs:
        where = j.get("location") or ("Remote" if j.get("remote") else "Location not listed")
        posted = j.get("posted_at") or "date not shown (new since last check)"
        lines.append(f"- {j['title']} at {j['company']} ({where}); posted {posted}\n  {j.get('url') or ''}")
        rows.append(
            f"<tr><td style='padding:8px 0;border-bottom:1px solid #eee'>"
            f"<a href='{html.escape(j.get('url') or '#')}' style='font-weight:600'>{html.escape(j['title'])}</a><br>"
            f"{html.escape(j['company'])} · {html.escape(where)}<br>"
            f"<span style='color:#666'>Posted: {html.escape(posted)}"
            f"{' · ' + html.escape(j['reason']) if j.get('reason') else ''}</span></td></tr>")
    msg.set_content("New matches from company careers pages:\n\n" + "\n".join(lines) +
                    "\n\nAll jobs are in your Notion tracker.")
    msg.add_alternative(
        "<div style='font-family:-apple-system,Segoe UI,sans-serif;max-width:640px'>"
        f"<h2 style='margin-bottom:4px'>{n} new job{'s' if n != 1 else ''} from company careers pages</h2>"
        "<p style='color:#666;margin-top:0'>Newest first. Every match is also in your Notion tracker.</p>"
        f"<table style='width:100%;border-collapse:collapse'>{''.join(rows)}</table></div>", subtype="html")
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(config.GMAIL_ADDRESS, config.GMAIL_APP_PASSWORD)
            s.send_message(msg)
        log.info("Emailed a digest of %d new job(s)", n)
        return True
    except (smtplib.SMTPException, OSError) as e:
        log.error("Could not send email: %s", e)
        return False
