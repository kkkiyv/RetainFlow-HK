"""Campaign delivery checks. SMTP is mocked; no messages leave the process."""

import csv
import io
import smtplib
import ssl
import unittest
from datetime import date
from unittest.mock import patch

import rules


def person(key, email=None, vip=False):
    return {
        "customer_id": key, "name": key, "group": "New", "favourite": "Tea",
        "email": email, "vip": vip, "phone": "", "opt_in": True,
    }


def campaign(people, *, test=False, deliver=True, team="", control=()):
    return rules.build_campaign(
        people, control, {"New": rules.default_template("New", "English")},
        {}, 20, "English", test, team, date(2026, 12, 16), deliver,
    )


def statuses(rows):
    return [row["status"] for row in rows]


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("rules.smtplib.SMTP", autospec=True)
        self.addCleanup(patcher.stop)
        self.smtp = patcher.start()
        self.connection = self.smtp.return_value
        self.server = self.connection.__enter__.return_value
        self.server.send_message.return_value = {}  # No refused envelope recipients.
        self.config = {"host": "smtp.example.com", "user": "team@example.com", "password": "test"}
        self.people = [person(key, f"{key}@example.com") for key in ("a", "b", "c", "d")]

    def test_preview_routing_and_csv_contract(self):
        self.people[1]["email"] = ""
        for test, team, expected in (
            (True, "", ["preview", "preview", "preview", "control group"]),
            (True, "team@example.com", ["preview", "preview", "preview", "control group"]),
            (False, "", ["preview", "failed", "preview", "control group"]),
        ):
            with self.subTest(test=test, team=team):
                rows = campaign(self.people, test=test, team=team, deliver=False, control={"d"})
                rules.send_emails(rows, {})
                rules.send_emails(rows, self.config)  # A preview never turns into a send.
                self.assertEqual(statuses(rows), expected)
                self.assertEqual(rows[-1]["recipient"], "")
                if test:
                    self.assertEqual([r["recipient"] for r in rows[:-1]], [team] * 3)
                reader = csv.DictReader(io.StringIO(rules.campaign_csv(rows)))
                self.assertEqual(reader.fieldnames, ["date", "customer_id", "name", "group", "offer", "message", "status"])
                self.assertEqual(statuses(list(reader)), expected)
        self.smtp.assert_not_called()

    def test_removed_smtp_config_downgrades_only_pending_rows(self):
        rows = campaign(self.people, control={"d"})
        rows[0]["status"], rows[1]["status"] = "sent", "failed"
        rules.send_emails(rows, None)
        self.assertEqual(statuses(rows), ["sent", "failed", "preview", "control group"])
        self.smtp.assert_not_called()

    def test_test_sends_use_only_team_even_without_customer_addresses(self):
        self.people[1]["email"] = None
        rows = campaign(self.people, test=True, team="Team <test@example.com>", control={"c"})
        self.assertEqual(statuses(rows), ["pending", "pending", "control group", "pending"])
        self.assertIs(rules.send_emails(rows, self.config), rows)
        self.assertEqual(statuses(rows), ["sent", "sent", "control group", "sent"])
        self.smtp.assert_called_once_with("smtp.example.com", 587, timeout=20)
        self.assertEqual([c[0] for c in self.server.method_calls], ["starttls", "login", "send_message", "send_message", "send_message"])
        context = self.server.starttls.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.server.login.assert_called_once_with("team@example.com", "test")
        for call in self.server.send_message.call_args_list:
            msg = call.args[0]
            self.assertEqual(str(msg["To"]), "test@example.com")
            self.assertNotIn("Cc", msg)
            self.assertNotIn("Bcc", msg)

    def test_bad_team_never_falls_back_to_customers(self):
        for team in ("", " ", "broken", "team@example.com, a@example.com", "a@example.com\nBcc: b@example.com"):
            with self.subTest(team=team):
                rows = campaign(self.people, test=True, team=team)
                rules.send_emails(rows, self.config)
                self.assertEqual(statuses(rows), ["failed"] * 4)
        self.smtp.assert_not_called()

    def test_live_requires_one_mailbox(self):
        people = [person("a", "  "), person("b", "bad@"), person("c", "c@example.com"),
                  person("d", "d@example.com, e@example.com")]
        rows = campaign(people, team="test@example.com")
        self.assertEqual(statuses(rows), ["failed", "failed", "pending", "failed"])
        self.assertEqual(rules.receivers(people, "New", set(), False), [people[2]])
        rules.send_emails(rows, self.config)
        self.assertEqual(str(self.server.send_message.call_args.args[0]["To"]), "c@example.com")
        self.assertEqual(statuses(rows), ["failed", "failed", "sent", "failed"])

    def test_failed_connection_is_attempted_once(self):
        rows = campaign(self.people, control={"d"})
        self.smtp.side_effect = TimeoutError()
        rules.send_emails(rows, self.config)
        self.assertEqual(statuses(rows), ["failed", "failed", "failed", "control group"])
        self.smtp.assert_called_once()
        self.server.send_message.assert_not_called()

    def test_tls_and_login_failure_never_send(self):
        for stage, error in (("starttls", ssl.SSLCertVerificationError()),
                             ("login", smtplib.SMTPAuthenticationError(535, b"denied"))):
            with self.subTest(stage=stage):
                rows = campaign(self.people)
                getattr(self.server, stage).side_effect = error
                rules.send_emails(rows, self.config)
                self.assertEqual(statuses(rows), ["failed"] * 4)
                self.server.send_message.assert_not_called()
                if stage == "starttls":
                    self.server.login.assert_not_called()
                getattr(self.server, stage).side_effect = None

    def test_invalid_port_fails_without_connecting(self):
        for port in ("not-a-port", "65536", "0", -1):
            with self.subTest(port=port):
                rows = campaign(self.people, control={"d"})
                rules.send_emails(rows, {**self.config, "port": port})
                self.assertEqual(statuses(rows), ["failed", "failed", "failed", "control group"])
        self.smtp.assert_not_called()

    def test_refusals_do_not_stop_later_recipients_or_resend_on_retry(self):
        rows = campaign(self.people)
        refusal = {"b@example.com": (550, b"unavailable")}
        self.server.send_message.side_effect = [{}, smtplib.SMTPRecipientsRefused(refusal),
                                                 {"c@example.com": (450, b"busy")}, {}]
        rules.send_emails(rows, self.config)
        self.assertEqual(statuses(rows), ["sent", "failed", "failed", "sent"])
        rules.send_emails(rows, self.config)
        self.smtp.assert_called_once()
        self.assertEqual(self.server.send_message.call_count, 4)

    def test_disconnect_fails_only_unconfirmed_rows(self):
        rows = campaign(self.people)
        self.server.send_message.side_effect = [{}, smtplib.SMTPServerDisconnected("dropped")]
        rules.send_emails(rows, self.config)
        self.assertEqual(statuses(rows), ["sent", "failed", "failed", "failed"])
        self.assertEqual(self.server.send_message.call_count, 2)
        self.smtp.assert_called_once()

    def test_malformed_headers_and_quit_error_preserve_acceptance(self):
        rows = campaign(self.people)
        rows[1]["group"] = "New\nCc: other@example.com"
        rows[2]["recipient"] = "bad@example.com\r\nBcc: other@example.com"
        self.connection.__exit__.side_effect = smtplib.SMTPResponseException(500, b"quit failed")
        rules.send_emails(rows, self.config)
        self.assertEqual(statuses(rows), ["sent", "failed", "failed", "sent"])
        self.assertEqual(self.server.send_message.call_count, 2)


class MessagePreviewTests(unittest.TestCase):
    def test_mixed_preview_respects_controls_and_limit(self):
        people = [person("z"), person("a"), person("c", vip=True), person("d", vip=True), person("b", vip=True)]
        for limit, expected in ((0, []), (1, ["b"]), (2, ["b", "z"]), (3, ["b", "z", "c"])):
            with self.subTest(limit=limit):
                previews = rules.examples_for("New", people, {"a"}, "{offer}", "", 20, "English", limit)
                self.assertEqual([example["name"] for example in previews], expected)

    def test_footer_is_always_last_and_appears_once(self):
        for language in ("English", "Cantonese"):
            footer = rules.footer_for(language)
            for template in ("", "Hi", f"Hi\n{footer}", f"Hi\n{footer}\nNew closing\n{footer}\n "):
                with self.subTest(language=language, template=template):
                    msg = rules.fill_message(template, person("A"), "Tea", language)
                    self.assertEqual(msg.splitlines()[-1], footer)
                    self.assertEqual(msg.count(footer), 1)
                    if "New closing" in template:
                        self.assertIn("New closing", msg)


if __name__ == "__main__":
    unittest.main()
