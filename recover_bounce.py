"""One-off recovery for the bounced SMTP transaction. No AI imports."""
import os
import smtplib
import time

from src.api.emailer import Emailer
from src.data.database import Database


def select_batch(db):
    rows = [dict(r) for r in db.conn.execute("""
        SELECT l.sub_id, l.course_id, c.title AS course_title, l.sub_title,
               l.date, l.summary, l.emailed_at
        FROM lectures l JOIN courses c USING(course_id)
        WHERE l.emailed_at LIKE '2026-12-19T14:45:03%'
        ORDER BY l.course_id,l.date,l.sub_id
    """)]
    if len(rows) != 24 or len({r["emailed_at"] for r in rows}) != 1:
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

    batches = []
    courses = {}
    for item in items:
        courses.setdefault(item["course_id"], []).append(item)
    for group in courses.values():
        batches.extend(group[i:i+5] for i in range(0, len(group), 5))
    first = batches.pop(0)
    batches.extend([item] for item in first)
    messages = [mailer._encode(batch, i, len(batches), True)
                for i, batch in enumerate(batches, 1)]
    if not all(messages):
        raise RuntimeError("Text exceeds wire budget")
    print(f"Prepared {len(messages)} text messages")
    failed = False
    try:
        for i, (batch, raw) in enumerate(zip(batches, messages), 1):
            if i > 1:
                time.sleep(30)
            try:
                with smtplib.SMTP_SSL(mailer.host, mailer.port, timeout=90) as smtp:
                    smtp.login(mailer.sender, mailer.password)
                    smtp.sendmail(mailer.sender, mailer.receiver, raw)
                    checkpoint([item["sub_id"] for item in batch])
                    print(f"[Emailer] [{i}/{len(messages)}] lectures={len(batch)} accepted")
            except smtplib.SMTPDataError as exc:
                failed = True
                detail = exc.smtp_error.decode("utf-8", "replace").lower()
                hints = [k for k in ("spam", "frequen", "limit", "busy", "policy",
                         "block", "reject", "too many", "quota", "content", "denied",
                         "mailbox", "banned", "refused", "unavailable", "垃圾", "频繁",
                         "限制", "拒绝", "内容", "超出", "上限", "安全") if k in detail]
                print(f"[Emailer] [{i}/{len(messages)}] failed {exc.smtp_code} {hints}")
                if any(k in hints for k in ("frequen", "limit", "quota", "too many",
                                            "busy", "上限", "频繁", "banned")):
                    break
    finally:
        db.conn.close()
    if failed:
        raise SystemExit(1)
