"""One-off recovery for the bounced SMTP transaction. No AI imports."""
import os
import smtplib
from email.message import EmailMessage
from email import policy
from scripts.export_course import _build_html

from src.api.emailer import Emailer
from src.data.database import Database


def select_batch(db):
    rows = [dict(r) for r in db.conn.execute("""
        SELECT l.sub_id, l.course_id, c.title AS course_title, c.teacher, l.sub_title,
               l.date, l.summary, l.emailed_at
        FROM lectures l JOIN courses c USING(course_id)
        WHERE l.emailed_at LIKE '2026-12-19T14:45:03%'
        ORDER BY l.course_id,l.date,l.sub_id
    """)]
    if len(rows) != 1 or len({r["emailed_at"] for r in rows}) != 1:
        raise RuntimeError(f"Original batch mismatch ({len(rows)} rows), no mail sent")
    if not all((r["summary"] or "").strip() for r in rows):
        raise RuntimeError("Incomplete saved summaries")
    return rows


if __name__ == "__main__":
    db = Database()
    items = select_batch(db)
    print(f"Verified {len(items)} summaries in one transaction")
    mailer = Emailer()
    if not (mailer.sender and mailer.receiver and mailer.password):
        raise RuntimeError("Missing email configuration")

    def checkpoint(ids):
        db.mark_emailed_batch(ids)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("accepted=yes", file=output)

    import logging
    logging.disable(logging.CRITICAL)
    import weasyprint
    item = items[0]
    html = _build_html(item["course_title"], item["teacher"] or "", items, pdf=True)

    def local_only(url, *args, **kwargs):
        if not url.startswith("data:image/png;base64,"):
            raise ValueError("External resources disabled")
        return weasyprint.default_url_fetcher(url, *args, **kwargs)

    pdf = weasyprint.HTML(string=html, url_fetcher=local_only).write_pdf()
    if not pdf.startswith(b"%PDF-"):
        raise RuntimeError("Invalid PDF")
    msg = EmailMessage(policy=policy.SMTP)
    msg["Subject"] = "[FiCS] [1/1] " + item["course_title"] + " (PDF)"
    msg["From"] = mailer.sender
    msg["To"] = mailer.receiver
    msg.set_content("本节课程摘要见 PDF 附件。")
    msg.add_attachment(pdf, maintype="application", subtype="pdf", filename="summary.pdf")
    raw = msg.as_bytes()
    if len(raw) > mailer.MAX_BYTES:
        raise RuntimeError("PDF exceeds mail limit")
    try:
        with smtplib.SMTP_SSL(mailer.host, mailer.port, timeout=90) as smtp:
            smtp.login(mailer.sender, mailer.password)
            smtp.sendmail(mailer.sender, mailer.receiver, raw)
            checkpoint([item["sub_id"]])
            print(f"[Emailer] [1/1] lectures=1 accepted bytes={len(raw)} PDF")
    except smtplib.SMTPException as exc:
        print("[Emailer]", type(exc).__name__, getattr(exc, "smtp_code", None))
        raise SystemExit(1)
    finally:
        db.conn.close()
