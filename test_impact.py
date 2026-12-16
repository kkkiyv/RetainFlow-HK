import unittest
from datetime import date, timedelta
from io import BytesIO
from unittest.mock import Mock, patch

from impact import calculate_impact, render_impact


DAY = date(2026, 1, 25)  # The 30-day observation crosses a month boundary.


def row(customer, status, **changes):
    return {"customer_id": customer, "status": status, "date": DAY.isoformat(), "mode": "live", **changes}


def sale(customer, offset, amount):
    return {"customer_id": customer, "date": DAY + timedelta(days=offset), "amount": amount}


CAMPAIGN = [row("a", "sent"), row("b", "sent"), row("c", "control group")]
SALES = [sale("a", 1, 30), sale("c", 30, 80)]


class ImpactTests(unittest.TestCase):
    def test_window_cohorts_and_adjusted_estimate(self):
        rows = [*CAMPAIGN, row("f", "failed"), row("p", "preview"), row("w", "pending")]
        sales = [*SALES, sale("a", 30, 70), sale("a", 0, 900), sale("b", 31, 900),
                 sale("f", 10, 900), sale("p", 11, 900), sale("w", 12, 900), sale("other", 13, 900)]
        result = calculate_impact(rows, sales)
        self.assertEqual((result["start"], result["end"]), (date(2026, 1, 26), date(2026, 2, 24)))
        self.assertEqual(result["sent"], dict(people=2, returned=1, return_rate=.5, revenue_per_person=50))
        self.assertEqual(result["control"], dict(people=1, returned=1, return_rate=1, revenue_per_person=80))
        self.assertEqual(result["estimated_incremental"], -60)  # 100 - 2 × 80, not 100 - 80

    def test_no_return_is_a_valid_outcome(self):
        result = calculate_impact(CAMPAIGN, [sale("other", 1, 20), sale("other", 30, 50)])
        self.assertEqual(result["control"]["return_rate"], 0)
        self.assertEqual(result["sent"]["return_rate"], 0)
        self.assertEqual(result["estimated_incremental"], 0)

    def test_no_result_for_partial_window(self):
        for sales in ([], [sale("a", 0, 100), sale("c", 29, 100)], [sale("c", 2, 100), sale("a", 31, 100)]):
            with self.subTest(sales=sales), self.assertRaisesRegex(ValueError, "window is incomplete"):
                calculate_impact(CAMPAIGN, sales)

    def test_invalid_export_and_missing_cohorts(self):
        for rows, reason in [
            ([], "control group"), ([row("a", "sent")], "control group"),
            ([row("a", "preview"), row("b", "control")], "real sent"),
            ([*CAMPAIGN, row(" ", "failed")], "customer_id"),
            ([*CAMPAIGN, row("f", "mystery")], "status"),
            ([*CAMPAIGN, row("f", "failed", date="2026-02-31")], "valid date"),
            ([*CAMPAIGN, row("f", "failed", date="2026-01-26")], "Multiple campaign dates"),
            ([*CAMPAIGN, row("a", "sent")], "Repeated customer"),
            ([*CAMPAIGN, row("b", "control group")], "Repeated customer"),
        ]:
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, reason):
                calculate_impact(rows, SALES)
        with self.assertRaisesRegex(ValueError, "invalid amount"):
            calculate_impact(CAMPAIGN, [*SALES, sale("a", 3, float("nan"))])

    def test_delivery_provenance(self):
        legacy = [{k: v for k, v in r.items() if k != "mode"} for r in CAMPAIGN]
        with self.assertRaisesRegex(ValueError, "Confirm"):
            calculate_impact(legacy, SALES)
        self.assertEqual(calculate_impact(legacy, SALES, legacy_confirmed=True), calculate_impact(CAMPAIGN, SALES))
        for mode in ("test", "", "preview"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "Only live"):
                calculate_impact([*CAMPAIGN, row("d", "sent", mode=mode)], SALES, legacy_confirmed=True)

    def test_upload_confirmation_and_csv_errors(self):
        data = b"\xef\xbb\xbfdate,customer_id,status\n2026-01-25,a,sent\n2026-01-25,c,control group\n"
        ui = Mock()
        with patch.dict("sys.modules", streamlit=ui):
            render_impact(None, SALES)
            ui.subheader.assert_not_called()
            ui.checkbox.return_value = False
            render_impact(BytesIO(data), SALES)
            ui.metric.assert_not_called()
            ui.table.assert_not_called()
            first_key = ui.checkbox.call_args.kwargs["key"]
            render_impact(BytesIO(data.replace(b",a,", b",b,")), SALES)
            self.assertNotEqual(first_key, ui.checkbox.call_args.kwargs["key"])
            ui.checkbox.return_value = True
            render_impact(BytesIO(data), SALES)
            ui.metric.assert_called_once_with("Estimated incremental revenue", "HK$-50.00")
            for bad in (b"nothing", data.replace(b",a,", b",a,extra,"), data + b'"unclosed', b"\xff"):
                with self.subTest(bad=bad):
                    ui.warning.reset_mock()
                    render_impact(BytesIO(bad), SALES)
                    ui.warning.assert_called_once()
            self.assertEqual(ui.metric.call_count, 1)


if __name__ == "__main__":
    unittest.main()
