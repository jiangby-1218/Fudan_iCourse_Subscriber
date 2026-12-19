"""One-off recovery for the bounced SMTP transaction. No AI imports."""
import os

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
    if len(rows) != 63 or len({r["emailed_at"] for r in rows}) != 1:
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

    ok = mailer.send(items, on_sent=checkpoint)
    db.conn.close()
    raise SystemExit(0 if ok else 1)
