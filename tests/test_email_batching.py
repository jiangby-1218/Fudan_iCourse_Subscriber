import re
import smtplib
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import Mock, patch

from src.api.emailer import Emailer
from src.data.database import Database
from src.runtime import config
from src.runtime.delivery import resend_only, send_pending


def lecture(i, count=0, course="a"):
    return dict(sub_id=str(i), course_id=course, course_title="模拟课程",
                sub_title=f"lesson-{i}", date="2026-01-01",
                summary="测试 " + " ".join(["$x_i$"] * count))


class EmailBatchTests(unittest.TestCase):
    def setUp(self):
        smtp = self.enterContext(patch("src.api.emailer.smtplib.SMTP_SSL"))
        self.server = smtp.return_value.__enter__.return_value
        self.sendmail = self.server.sendmail
        self.enterContext(patch.multiple(config, SMTP_EMAIL="a@example.invalid",
                                        RECEIVER_EMAIL="b@example.invalid",
                                        SMTP_PASSWORD="dummy"))
        self.mailer = Emailer()

    def messages(self):
        result = []
        for call in self.sendmail.call_args_list:
            raw = call.args[2]
            self.assertLessEqual(len(raw), 15_000_000)
            self.assertIn(b"\r\n", raw)
            msg = BytesParser(policy=policy.default).parsebytes(raw)
            images = sum(p.get_content_type() == "image/png" for p in msg.walk())
            self.assertLessEqual(images, 300)
            plain = msg.get_body(("plain",)).get_content()
            ids = re.findall(r"lesson-(\d+)", plain)
            self.assertLessEqual(len(ids), 5)
            result.append((msg, ids, images))
        return result

    def test_63_lectures_567_formula_images(self):
        self.assertTrue(self.mailer.send([lecture(i, 9) for i in range(63)]))
        messages = self.messages()
        self.assertEqual(len(messages), 13)
        self.assertEqual(sum(n for _, _, n in messages), 567)
        self.assertEqual([i for _, ids, _ in messages for i in ids], list(map(str, range(63))))
        for index, (msg, _, _) in enumerate(messages, 1):
            self.assertIn(f"[{index}/13]", msg["Subject"])

    def test_recursive_image_limit_and_text_fallback(self):
        items = [lecture(i, n) for i, n in enumerate([150, 150, 151, 151, 301])]
        self.assertTrue(self.mailer.send(items))
        messages = self.messages()
        self.assertEqual([n for _, _, n in messages], [300, 151, 151, 0])
        fallback = messages[-1][0]
        self.assertEqual(fallback.get_content_type(), "text/plain")
        self.assertEqual(fallback.get_content().count("$x_i$"), 301)

    def test_encoded_size_including_base64_and_crlf(self):
        # Two images fit in raw bytes but exceed the wire budget together.
        with patch("src.api.emailer._render_latex_images",
                   return_value={("x_i", False): (1, 1, b"x" * 5_600_000)}):
            self.assertTrue(self.mailer.send([lecture(0, 1), lecture(1, 1), lecture(2, 2)]))
        self.assertEqual([n for _, _, n in self.messages()], [1, 1, 0])

    def test_oversize_text_stays_pending_and_other_course_proceeds(self):
        self.mailer.MAX_BYTES = 1000
        saved = Mock()
        large = dict(lecture(0), summary="x" * 2000)
        self.assertFalse(self.mailer.send([large, lecture(1, course="b")], on_sent=saved))
        saved.assert_called_once_with(["1"])
        self.assertEqual(len(self.messages()), 1)

    def test_same_title_different_courses_and_quit_failure(self):
        with patch("src.api.emailer.smtplib.SMTP_SSL") as smtp:
            smtp.return_value.__exit__.side_effect = smtplib.SMTPServerDisconnected()
            self.assertTrue(self.mailer.send([lecture(0), lecture(1, course="b")]))
            self.assertEqual(smtp.return_value.__enter__.return_value.sendmail.call_count, 2)

    def test_checkpoint_and_recover_only_failed_batch_without_ai(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        path = str(Path(directory) / "test.db")
        self.enterContext(patch.object(config, "DB_PATH", path))
        db = Database()
        self.addCleanup(db.conn.close)
        with db.conn:
            db.conn.execute("INSERT INTO courses(course_id,title) VALUES ('a','mock')")
            db.conn.executemany(
                """INSERT INTO lectures(sub_id,course_id,sub_title,date,summary,processed_at)
                   VALUES (:sub_id,:course_id,:sub_title,:date,:summary,'done')""",
                [lecture(i) for i in range(11)])
        self.sendmail.side_effect = [{}, smtplib.SMTPDataError(552, b"5.3.4"), {}]
        items = [lecture(i) for i in range(11)]
        self.assertFalse(send_pending(self.mailer, db, Mock(), items + items))
        self.assertEqual(self.sendmail.call_count, 3)
        self.assertEqual({r["sub_id"] for r in db.get_unsent_lectures()}, set("56789"))
        self.sendmail.reset_mock(side_effect=True)
        self.assertTrue(resend_only())
        self.assertTrue(resend_only())
        self.assertEqual(self.sendmail.call_count, 1)
        self.assertEqual(self.messages()[0][1], list("56789"))
        self.assertEqual(db.get_unsent_lectures(), [])
