import json
import unittest
from urllib.parse import parse_qs, urlsplit

from streamlit.testing.v1 import AppTest

from views import whatsapp_url


def demo():
    from datetime import date

    import streamlit as st

    from rules import customers_as_of, parse_sales, selected_customers
    from views import render_charts, render_customers

    rows = [
        {"id": "A", "date": "2026-01-05", "amount": 100, "item": "Coffee"},
        {"id": "A", "date": "2026-01-15", "amount": 50, "item": "Coffee"},
        {"id": "B", "date": "2026-01-12", "amount": 30, "category": "Gear"},
        {"id": "C", "date": "2026-02-28", "amount": 42, "item": "Tea"},
    ]
    for row in rows:
        row.update(phone="98765432", email="hidden@example.org")
    columns = dict(customer="id", amount="amount", date="date", product="item",
                   category="category", phone="phone", email="email")
    sales, _ = parse_sales(rows, columns)
    customers, _ = customers_as_of(sales, date(2026, 2, 28), 15, 60, False)
    render_charts(sales, customers)
    render_customers(customers)
    st.text(f"Campaign customers: {len(selected_customers(customers, ['At risk']))}")


class ViewsTest(unittest.TestCase):
    def test_plotly_charts(self):
        app = AppTest.from_function(demo).run()
        self.assertFalse(app.exception)
        bars = [json.loads(chart.proto.spec)["data"][0] for chart in app.get("plotly_chart")]
        self.assertEqual([(bar["type"], bar["x"], bar["y"]) for bar in bars], [
            ("bar", ["2026-01", "2026-02"], [180, 42]),
            ("bar", ["New", "Active", "At risk", "Lost"], [1, 0, 2, 0]),
            ("bar", ["Coffee", "Tea", "Gear"], [150, 42, 30]),
        ])
        empty = AppTest.from_string("from views import render_charts\nrender_charts([], [])").run()
        self.assertFalse(empty.exception)
        self.assertEqual(len(empty.get("plotly_chart")), 1)

    def test_customer_filters_are_view_only(self):
        app = AppTest.from_function(demo).run()
        table = app.dataframe[0].value
        self.assertEqual(app.selectbox[0].value, "At risk")
        self.assertEqual(list(table["Customer ID"]), ["A", "B"])
        self.assertNotIn("98765432", table.to_csv())
        self.assertNotIn("hidden@example.org", table.to_csv())
        app.checkbox[0].check().run()
        self.assertEqual(list(app.dataframe[0].value["Customer ID"]), ["A"])
        app.selectbox[0].select("Lost").run()
        self.assertFalse(app.dataframe)
        self.assertEqual(app.text[0].value, "Campaign customers: 2")
        app.selectbox[0].select("All groups").run()
        app.checkbox[0].uncheck().run()
        self.assertEqual(list(app.dataframe[0].value["Customer ID"]), ["A", "B", "C"])

    def test_whatsapp_draft(self):
        message = " 你好，Amy!\n10% off + tea & gear? #1 / 回覆 UN "
        for phone in ("+852 9876 5432", "85298765432", "9876-5432"):
            url = urlsplit(whatsapp_url(phone, message))
            self.assertEqual((url.scheme, url.netloc, url.path), ("https", "wa.me", "/85298765432"))
            self.assertEqual(parse_qs(url.query), {"text": [message]})
            self.assertFalse(url.fragment)
        self.assertTrue(whatsapp_url("+44 7700 900123", message).startswith("https://wa.me/447700900123?"))
        for phone in (None, "", "123", "+852123456789", "8529876x5432", "98765432?to=1"):
            self.assertEqual(whatsapp_url(phone, message), "")
        self.assertEqual(whatsapp_url("98765432", ""), "")


if __name__ == "__main__":
    unittest.main()
