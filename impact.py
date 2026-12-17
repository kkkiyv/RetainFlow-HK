"""Compare one approved email campaign with the next 30 days of parsed POS sales."""

import csv
import io
from datetime import date, timedelta
from hashlib import sha256
from math import isfinite


def calculate_impact(rows, sales, *, legacy_confirmed=False):
    """Return cohort metrics for one export, or raise ValueError if not measurable.

    Campaign rows come from the CSV; sales are the records returned by rules.parse_sales.
    Legacy exports cannot distinguish customer sends from simulations or team emails.
    """
    campaign_day = None
    seen, sent, control = set(), set(), set()
    for row in rows:
        customer = (row.get("customer_id") or "").strip()
        status = (row.get("status") or "").strip().lower()
        if not customer or status not in {"sent", "control group", "control", "failed", "preview", "pending"}:
            raise ValueError("Every campaign row needs a customer_id and a recognised status.")
        try:
            day = date.fromisoformat((row.get("date") or "").strip())
            end = day + timedelta(days=30)
        except (ValueError, OverflowError):
            raise ValueError("Every campaign row needs a valid date (YYYY-MM-DD).") from None
        if campaign_day is not None and day != campaign_day:
            raise ValueError("Multiple campaign dates found. Upload just one approval export.")
        campaign_day = day
        if customer in seen:
            raise ValueError("Repeated customer_id. Upload one approval, with one row per customer.")
        seen.add(customer)
        if "mode" in row:
            if (row["mode"] or "").strip().lower() != "live":
                raise ValueError("Only live campaigns can be measured. Test or unknown delivery mode found.")
        elif not legacy_confirmed:
            raise ValueError("Confirm that legacy ‘sent’ rows were real customer sends before measuring.")
        if status == "sent":
            sent.add(customer)
        elif status in {"control", "control group"}:
            control.add(customer)

    if not sent or not control:
        raise ValueError("A comparison needs both real sent rows and a held-back control group.")
    start = campaign_day + timedelta(days=1)
    if not sales or min(s["date"] for s in sales) > start or max(s["date"] for s in sales) < end:
        raise ValueError(f"Need sales data spanning {start} through {end} inclusive; the 30-day window is incomplete.")

    # One customer can buy several times: count the buyer once, but keep every sale.
    spend = {}
    for sale in sales:
        customer = sale["customer_id"]
        if start <= sale["date"] <= end and (customer in sent or customer in control):
            amount = sale["amount"]
            if not isfinite(amount):
                raise ValueError("A matching sale has an invalid amount. Check the sales file.")
            spend[customer] = spend.get(customer, 0) + amount

    def cohort(ids):
        returned = len(ids.intersection(spend))
        return {"people": len(ids), "returned": returned, "return_rate": returned / len(ids),
                "revenue_per_person": sum(spend.get(person, 0) for person in ids) / len(ids)}

    contacted, held_back = cohort(sent), cohort(control)
    estimate = len(sent) * (contacted["revenue_per_person"] - held_back["revenue_per_person"])
    return {"start": start, "end": end, "sent": contacted, "control": held_back, "estimated_incremental": estimate}


def render_impact(uploaded, sales):
    """Optional Streamlit block. Pass the campaign file_uploader value and parsed sales."""
    if uploaded is None:
        return
    import streamlit as st

    st.subheader("Prior campaign: 30-day impact")
    st.caption("Use one original approval CSV and complete sales for the same customer IDs. "
               "Do not combine approvals: two batches on the same date cannot be distinguished.")
    data = uploaded.getvalue()
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        headers = [h.strip().lower() for h in reader.fieldnames or []]
        if not {"date", "customer_id", "status"} <= set(headers) or len(headers) != len(set(headers)):
            raise ValueError("Expected distinct CSV columns including date, customer_id and status.")
        reader.fieldnames = headers
        rows = list(reader)
        if any(None in row or None in row.values() for row in rows):
            raise ValueError("Campaign row length differs from its CSV header.")
        confirmed = False
        if "mode" not in headers:
            confirmed = st.checkbox("I confirm this legacy file’s ‘sent’ rows were delivered to real customers, "
                                    "not simulated or sent to the team.", key="impact-" + sha256(data).hexdigest())
        result = calculate_impact(rows, sales, legacy_confirmed=confirmed)
    except (csv.Error, ValueError) as error:
        st.warning(str(error))
        return

    st.caption(f"Observed {result['start']} through {result['end']} inclusive. The approval day is excluded.")
    table = []
    for key, label in (("sent", "Sent"), ("control", "Control (not sent)")):
        group = result[key]
        table.append({"Group": label, "Customers": group["people"], "Returned": group["returned"],
                      "Return rate": f"{group['return_rate']:.1%}",
                      "Revenue per person": f"HK${group['revenue_per_person']:,.2f}"})
    st.table(table)
    st.metric("Estimated incremental revenue", f"HK${result['estimated_incremental']:,.2f}")
    st.caption("Sent customers × (revenue per sent customer − revenue per control customer), "
               "including non-buyers. This comparison does not prove the campaign caused the difference.")
