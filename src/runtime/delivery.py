"""Deliver saved lecture summaries independently of the AI pipeline."""

from pathlib import Path

from src.api.emailer import Emailer
from src.data.database import Database
from src.runtime import config
from src.runtime.reporter import Reporter


def send_pending(emailer: Emailer, db: Database, reporter: Reporter,
                 new_items: list[dict]) -> bool:
    # Keep fresh metadata (including update badges) on overlap.
    pending = {item["sub_id"]: item for item in new_items}
    fresh_count = len(pending)
    for row in db.get_unsent_lectures():
        if not (row["summary"] or "").strip():
            continue
        row["course_title"] = row["course_title"] or row["course_id"]
        row["sub_title"] = row["sub_title"] or row["sub_id"]
        row["date"] = row["date"] or ""
        pending.setdefault(row["sub_id"], row)
    if len(pending) > fresh_count:
        reporter.email_recovered_unsent(len(pending) - fresh_count)
    if not pending:
        reporter.info("[Email] No pending summaries.")
        return True

    reporter.email_summary(len(pending))
    if not emailer.send(list(pending.values()), on_sent=db.mark_emailed_batch):
        reporter.email_failed()
        return False
    return True


def resend_only() -> bool:
    if not Path(config.DB_PATH).is_file():
        raise FileNotFoundError("No restored database for email recovery")
    if not (config.SMTP_EMAIL and config.SMTP_PASSWORD and config.RECEIVER_EMAIL):
        raise ValueError("Missing email configuration")
    db = Database()
    try:
        return send_pending(Emailer(), db, Reporter(), [])
    finally:
        db.conn.close()


if __name__ == "__main__":
    raise SystemExit(0 if resend_only() else 1)
