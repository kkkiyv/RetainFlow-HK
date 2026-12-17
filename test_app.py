"""Offline tests of the real Streamlit page. No key, mail server or customer is used."""

import csv
import io
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from openpyxl import Workbook
from streamlit.testing.v1 import AppTest

import ai_help
from rules import _opt_value

APP = str(Path(__file__).with_name("app.py"))


def widget(items, label):
    return next(x for x in items if x.label == label)


def export(app):
    return list(csv.DictReader(io.StringIO(app.session_state["campaign"])))


class AppTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", {"OPENAI_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        http = patch("ai_help.requests.post")
        self.http = http.start()
        self.addCleanup(http.stop)
        smtp = patch("rules.smtplib.SMTP")
        self.smtp = smtp.start()
        self.addCleanup(smtp.stop)
        self.app = AppTest.from_file(APP, default_timeout=30)
        self.app.secrets["OPENAI_API_KEY"] = ""

    def test_sample_preview_download_and_whatsapp(self):
        a = self.app.run()
        self.assertFalse(a.exception)
        self.assertEqual(len(a.get("plotly_chart")), 3)
        self.assertEqual(len(a.dataframe[0].value), 157)
        self.assertFalse(a.get("download_button"))
        widget(a.text_input, "Team phone for WhatsApp links").input("23456789").run()
        a.radio[0].set_value("English").run()
        links = [urlsplit(item.proto.url) for item in a.get("link_button")]
        self.assertEqual(len(links), 2)
        for link in links:
            self.assertEqual(link.path, "/85223456789")
            self.assertTrue(parse_qs(link.query)["text"][0].strip())
            self.assertNotIn("unsubscribe", parse_qs(link.query)["text"][0].lower())
        widget(a.button, "Approve preview").click().run()
        self.assertFalse(a.exception)
        rows = export(a)
        self.assertEqual(Counter(r["status"] for r in rows), {"preview": 191, "control group": 21})
        self.assertEqual({r["mode"] for r in rows}, {"preview"})
        self.assertTrue(a.get("download_button"))
        self.smtp.assert_not_called()
        self.http.assert_not_called()

    def test_model_mapping_drafting_reruns_and_local_substitution(self):
        def respond(url, *, json: dict, **kwargs):
            import json as codec
            data = codec.loads(json["messages"][1]["content"])
            if "columns" in data:
                body = {"customer": "Ref", "amount": "Charged", "date": "Booked"}
            else:
                body = {"points": ["Check the trading period before comparing revenue.", "Review the at-risk VIPs.", "Prepare the selected offers."],
                        "templates": {g: "Hello {name}! Your usual: {product}. {offer}" for g in data["groups"]}}
            response = Mock()
            response.json.return_value = {"choices": [{"message": {"content": codec.dumps(body)}}]}
            return response

        self.http.side_effect = respond
        self.app.secrets["OPENAI_API_KEY"] = "mock-key"
        a = self.app.run()
        a.radio[0].set_value("English").run()
        data = b"Ref,Booked,Charged,name,email,product\nX7,2026-04-04,25,SecretName,private@example.org,PrivateProduct\n"
        a.file_uploader[0].upload("sales.csv", data, "text/csv").run()
        self.assertFalse(a.exception)
        self.assertTrue(any("customer = Ref" in x.value and "amount = Charged" in x.value for x in a.caption))
        self.assertTrue(any("Check the trading period" in x.value for x in a.text))
        self.assertTrue(any("Hello SecretName!" in x.value for x in a.text))
        prompts = [str(c.kwargs["json"]["messages"]) for c in self.http.call_args_list]
        self.assertTrue(any(ai_help.MAP_COLUMNS in p for p in prompts))
        for private in ("SecretName", "private@example.org", "PrivateProduct", "X7"):
            self.assertNotIn(private, str(prompts))
        calls = self.http.call_count
        a.text_area[0].input("Owner edit: {offer}").run()
        widget(a.checkbox, "VIP only").check().run()
        self.assertEqual(a.text_area[0].value, "Owner edit: {offer}")
        self.assertEqual(self.http.call_count, calls)

    def test_provider_failure_does_not_break_preview(self):
        self.app.secrets["OPENAI_API_KEY"] = "mock-key"
        self.http.side_effect = ai_help.requests.Timeout()
        a = self.app.run()
        self.assertTrue(any("Using local rules" in w.value for w in a.warning))
        widget(a.button, "Approve preview").click().run()
        self.assertFalse(a.exception)
        self.assertGreater(len(export(a)), 0)
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(self.http.call_args.args[0], ai_help.HKUST_CHAT)
        self.assertIn("api-key", self.http.call_args.kwargs["headers"])

    def test_live_and_team_approval_with_mock_server(self):
        server = self.smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}
        a = self.app.run()
        data = b"customer,date,total,email\nA,2026-06-03,10,customer@example.org\n"
        a.file_uploader[0].upload("one.csv", data, "text/csv").run()
        widget(a.text_input, "SMTP host").input("smtp.example.org").run()
        widget(a.button, "Approve and send").click().run()
        self.assertTrue(a.error)
        self.smtp.assert_not_called()
        widget(a.text_input, "Team email (test mode sends here)").input("team@example.org").run()
        widget(a.button, "Approve and send").click().run()
        self.assertEqual(str(server.send_message.call_args.args[0]["To"]), "team@example.org")
        self.assertEqual((export(a)[0]["mode"], export(a)[0]["status"]), ("test", "sent"))
        widget(a.checkbox, "Test mode").uncheck().run()
        widget(a.button, "Approve and send").click().run()
        self.assertEqual(str(server.send_message.call_args.args[0]["To"]), "customer@example.org")
        self.assertEqual((export(a)[0]["mode"], export(a)[0]["status"]), ("live", "sent"))
        widget(a.button, "Approve and send").click().run()
        self.assertEqual(server.send_message.call_count, 2)  # one team send, one customer send
        self.assertTrue(any("already accepted" in msg.value for msg in a.info))

    def test_follow_up_with_excel_sales_and_prior_campaign(self):
        wb = Workbook()
        sheet = wb.active
        sheet.append(["customer", "date", "amount"])
        sheet.append(["A", "2026-03-02", 70])
        sheet.append(["B", "2026-03-31", 20])
        data = io.BytesIO()
        wb.save(data)
        prior = b"date,customer_id,status,mode\n2026-03-01,A,sent,live\n2026-03-01,B,control group,live\n"
        a = self.app.run()
        a.file_uploader[0].upload("new.xlsx", data.getvalue()).run()
        a.file_uploader[1].upload("prior.csv", prior, "text/csv").run()
        self.assertFalse(a.exception)
        self.assertEqual(widget(a.metric, "Estimated incremental revenue").value, "HK$50.00")
        a.file_uploader[1].clear().upload("prior.csv", prior.replace(b",live", b",test"), "text/csv").run()
        self.assertFalse(a.exception)
        self.assertFalse(any(m.label == "Estimated incremental revenue" for m in a.metric))
        self.assertTrue(any("Only live campaigns" in w.value for w in a.warning))

    def test_untrusted_ai_reply_and_excel_opt_out(self):
        profiles = ai_help.profile_columns(["day", "member"], [{"day": "2026-01-02", "member": "X1"}], {})
        self.assertEqual(ai_help.checked_columns({"amount": "member", "date": "not-a-column"}, profiles, {}, ["date", "amount"]), {})
        facts = ["Sales HK$10.", "One shopper.", "Check the list."]
        self.assertEqual(ai_help.checked_copy({"points": ["Sales HK$9999!"] * 3,
                                               "templates": {"New": "{name} {product} {offer} 90% off"}},
                                              facts, ["New"]), (facts, {}))
        self.assertIs(_opt_value(False, True), False)
        self.assertIs(_opt_value(0, True), False)
