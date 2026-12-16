"""Read-only dashboard views and a WhatsApp draft link."""

import re
from urllib.parse import quote

import plotly.graph_objects as go
import streamlit as st

from rules import GROUPS, group_counts, monthly_revenue, top_products


def _bar(title, pairs, unit):
    labels, values = zip(*pairs)
    figure = go.Figure(go.Bar(x=labels, y=values))
    figure.update_layout(title=title, xaxis_type="category", yaxis_title=unit)
    st.plotly_chart(figure)


def render_charts(sales, customers):
    left, right = st.columns(2)
    months = monthly_revenue(sales)
    if months:
        with left:
            _bar("Revenue by month", months, "Revenue (HK$)")
    with right:
        _bar("Customers in each group", group_counts(customers).items(), "Customers")
    products = top_products(sales)
    if products:
        _bar("Best-selling products", products, "Revenue (HK$)")


def _display_label(text):
    # Some files use an email or a phone number as a customer name or ID.
    if "@" in text or re.fullmatch(r"[+() 0-9-]+", text) and len(re.findall(r"[0-9]", text)) >= 8:
        return "(contact hidden)"
    return text


def render_customers(customers):
    st.subheader("Customers")
    st.caption("These filters only change the table. They do not change who gets a campaign.")
    groups = ("All groups", *GROUPS)
    group = st.selectbox("Customer group", groups, index=groups.index("At risk"), key="table_group")
    vip_only = st.checkbox("VIP only", key="table_vip_only")
    rows = []
    for customer in customers:
        if group != "All groups" and customer["group"] != group:
            continue
        if vip_only and not customer["vip"]:
            continue
        rows.append({
            "Customer ID": _display_label(customer["customer_id"]),
            "Name": _display_label(customer["name"]),
            "Group": customer["group"],
            "VIP": customer["vip"],
            "Last visit": customer["last_visit"],
            "Days away": customer["days_away"],
            "Visits": customer["visits"],
            "Spend (HK$)": customer["spend"],
            "Favourite product": customer["favourite"],
        })
    if rows:
        st.dataframe(rows, hide_index=True)
    else:
        st.caption("No customers match these filters.")


def whatsapp_url(phone, message):
    """Build a draft, not a send. Local eight-digit numbers are Hong Kong numbers."""
    if not isinstance(phone, str) or not isinstance(message, str) or not message.strip():
        return ""
    number = re.sub(r"[ ()-]", "", phone.strip())
    if re.fullmatch(r"[2-9][0-9]{7}", number):
        digits = "852" + number
    elif re.fullmatch(r"\+?852[2-9][0-9]{7}", number):
        digits = number.lstrip("+")
    elif not number.startswith("+852") and re.fullmatch(r"\+[1-9][0-9]{7,14}", number):
        digits = number[1:]
    else:
        return ""
    return f"https://wa.me/{digits}?text={quote(message, safe='')}"
