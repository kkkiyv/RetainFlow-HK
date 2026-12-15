"""RetainFlow HK, the Streamlit page.

The rules live in rules.py. This file only draws the page the memo describes:
settings on the left, the dashboard in the middle, one box per group, then
Approve and send, then the campaign file.
"""

import io
from pathlib import Path

import pandas as pd
import streamlit as st

from rules import (
    GROUPS,
    build_campaign,
    campaign_csv,
    customers_as_of,
    dashboard_numbers,
    default_template,
    examples_for,
    group_counts,
    guess_columns,
    match_columns,
    monthly_revenue,
    parse_sales,
    pick_control,
    read_csv,
    read_excel,
    receivers,
    selected_customers,
    send_emails,
    three_points,
    timing_from_sales,
    today_hk,
    top_products,
    understood_sentence,
)

SAMPLE = Path(__file__).resolve().parent / "sample" / "retainflow_hk_pos_sales.csv"
REQUIRED = ("customer", "date", "amount")


def load_rows(uploaded):
    if uploaded is None:
        headers, rows = read_csv(SAMPLE.read_text(encoding="utf-8-sig"))
        return "retainflow_hk_pos_sales.csv (sample)", headers, rows
    name = uploaded.name
    if name.lower().endswith((".xlsx", ".xlsm")):
        headers, rows = read_excel(io.BytesIO(uploaded.getvalue()))
        return name, headers, rows
    text = uploaded.getvalue().decode("utf-8-sig")
    headers, rows = read_csv(text)
    return name, headers, rows


def ask_for_missing(headers, columns):
    """The memo: ask only when customer, date or amount still cannot be found."""
    missing = [role for role in REQUIRED if role not in columns]
    if not missing:
        return columns
    st.warning("One of the three required columns could not be found. Choose it below.")
    choices = ["—"] + [header for header in headers if header]
    updated = dict(columns)
    for role in missing:
        picked = st.selectbox(f"Which column is the {role}?", choices, key=f"ask-{role}")
        if picked != "—":
            updated[role] = picked
    return updated


def column_line(columns):
    parts = [f"{role} = {columns[role]}" for role in ("customer", "date", "amount") if role in columns]
    return "Columns used: " + ", ".join(parts) + "."


def main():
    st.set_page_config(page_title="RetainFlow HK", layout="wide")
    st.title("RetainFlow HK")
    st.caption("Upload a sales file. The app groups customers, writes one message template per group, and waits for your approval.")

    uploaded = st.sidebar.file_uploader("Sales file (CSV or Excel)", type=["csv", "txt", "xlsx", "xlsm"])
    st.sidebar.file_uploader("Last month's campaign file (optional)", type=["csv"], key="campaign_upload")
    if st.session_state.get("campaign_upload") is not None:
        st.sidebar.caption("Saved for next phase. Measuring who came back is not built yet.")

    source_name, headers, rows = load_rows(uploaded)
    columns = guess_columns(headers, rows, match_columns(headers))
    columns = ask_for_missing(headers, columns)
    if any(role not in columns for role in REQUIRED):
        st.stop()

    opt_column = "opt_in" in columns
    sales, skipped = parse_sales(rows, columns)
    if not sales:
        st.error("No usable sales in this file. It needs a customer, a date and an amount on each line.")
        st.stop()

    as_of = max(sale["date"] for sale in sales)
    timing = timing_from_sales(sales)
    file_token = f"{source_name}-{len(rows)}"
    if st.session_state.get("file_token") != file_token:
        st.session_state.file_token = file_token
        st.session_state.at_risk_days = timing["at_risk_days"]
        st.session_state.lost_days = timing["lost_days"]

    st.sidebar.header("Settings")
    max_discount = st.sidebar.slider("Maximum discount (%)", min_value=0, max_value=50, value=20)
    contact_groups = st.sidebar.multiselect("Groups to contact", list(GROUPS), default=["At risk", "New"])
    language = st.sidebar.radio("Message language", ["Cantonese", "English"], index=0)
    test_mode = st.sidebar.checkbox("Test mode", value=True)
    team_email = st.sidebar.text_input("Team email (test mode sends here)", placeholder="team@example.com")
    team_phone = st.sidebar.text_input("Team phone for WhatsApp links", placeholder="852...")
    at_risk_days = st.sidebar.number_input("At risk after this many days away", min_value=1, step=1, key="at_risk_days")
    if int(st.session_state.lost_days) <= int(at_risk_days):
        st.session_state.lost_days = int(at_risk_days) + 1
    lost_days = st.sidebar.number_input("Lost after this many days away", min_value=1, step=1, key="lost_days")
    with st.sidebar.expander("Email server (optional)"):
        st.caption("Leave this closed for the demo. Fill it in only when you want the messages delivered to an inbox.")
        smtp_host = st.text_input("SMTP host")
        smtp_port = st.text_input("SMTP port", value="587")
        smtp_user = st.text_input("SMTP user")
        smtp_password = st.text_input("SMTP password", type="password")

    if timing["from_file"]:
        st.sidebar.caption(
            f"Typical gap between visits: {timing['typical_days']} days. "
            f"Suggested limits are {timing['at_risk_days']} and {timing['lost_days']} "
            f"({1.5:g} times that gap, then {3:g} times)."
        )

    customers, lines = customers_as_of(sales, as_of, int(at_risk_days), int(lost_days), opt_column)
    numbers = dashboard_numbers(sales, as_of, int(at_risk_days), int(lost_days), opt_column)
    refused = sum(1 for customer in customers if not customer["opt_in"])

    st.subheader(understood_sentence(sales, customers, skipped))
    st.caption(column_line(columns) + f" {refused} customers refused messages and are never contacted.")
    st.caption(
        f"VIP means spend of at least HK${lines['spend']:,.0f} or at least {lines['visits']:.0f} visits. "
        "That is the top 25%."
    )

    this, last = numbers["this"], numbers["last"]
    metric_columns = st.columns(4)
    metric_columns[0].metric(f"{numbers['this_label']} revenue", f"HK${this['revenue']:,.0f}", delta=_delta(this["revenue"], last["revenue"]))
    metric_columns[1].metric(f"{numbers['this_label']} customers", f"{this['customers']}", delta=_delta(this["customers"], last["customers"]))
    metric_columns[2].metric(f"{numbers['this_label']} average basket", f"HK${this['basket']:,.0f}", delta=_delta(this["basket"], last["basket"]))
    metric_columns[3].metric("Customers at risk", f"{this['at_risk']}", delta=_delta(this["at_risk"], last["at_risk"]))
    st.caption(f"Each change is against {numbers['last_label']}.")

    chart_left, chart_right = st.columns(2)
    months = monthly_revenue(sales)
    if months:
        chart_left.bar_chart(pd.DataFrame({"revenue": [amount for _, amount in months]}, index=[label for label, _ in months]))
        chart_left.caption("Revenue by month")
    counts = group_counts(customers)
    chart_right.bar_chart(pd.DataFrame({"customers": [counts[group] for group in GROUPS]}, index=list(GROUPS)))
    chart_right.caption("Customers in each group")
    products = top_products(sales)
    if products:
        st.bar_chart(pd.DataFrame({"revenue": [amount for _, amount in products]}, index=[name for name, _ in products]))
        st.caption("Best-selling products")

    for point in three_points(sales, numbers, customers, contact_groups):
        st.write(point)

    chosen = selected_customers(customers, contact_groups)
    control_ids = pick_control(chosen)
    held_back = sum(1 for customer in chosen if customer["customer_id"] in control_ids)
    st.subheader("Messages")
    st.caption(
        f"{len(chosen)} customers are selected. {held_back} are set aside as the control group and will not be messaged. "
        "Edit a template if you want. Nothing is sent until you approve."
    )

    owner_offers = {}
    templates = {}
    for group in contact_groups:
        with st.container(border=True):
            st.markdown(f"**{group}**")
            owner_offers[group] = st.text_input(
                f"Offer for {group} (leave blank and the app chooses one inside your {max_discount:.0f}% limit)",
                key=f"offer-{group}-{language}",
            )
            template_key = f"template-{group}-{language}"
            if template_key not in st.session_state:
                st.session_state[template_key] = default_template(group, language)
            templates[group] = st.text_area(f"Template for {group}", key=template_key, height=110)
            getting = receivers(chosen, group, control_ids, test_mode)
            st.write(f"{len(getting)} customers {group.lower()} will get this message.")
            for preview in examples_for(group, chosen, control_ids, templates[group], owner_offers[group], max_discount, language):
                label = preview["name"] + (" · VIP" if preview["vip"] else "")
                st.text(f"{label}\n{preview['message']}")
                phone = team_phone if test_mode else preview["phone"]
                if phone:
                    digits = "".join(character for character in phone if character.isdigit())
                    if len(digits) == 8:
                        digits = "852" + digits
                    if digits:
                        st.caption(f"WhatsApp link for the demo: https://wa.me/{digits}")

    if test_mode:
        st.info("Test mode is on. Messages are addressed to the team email, not to customers in the file.")
    if st.button("Approve and send", type="primary"):
        if test_mode and not team_email.strip():
            st.error("Type the team email first. Test mode sends there, and the sample file has no email column.")
        elif not contact_groups:
            st.error("Choose at least one group in the settings.")
        else:
            smtp = {"host": smtp_host.strip(), "port": smtp_port.strip(), "user": smtp_user.strip(), "password": smtp_password}
            campaign = build_campaign(
                chosen,
                control_ids,
                templates,
                owner_offers,
                max_discount,
                language,
                test_mode,
                team_email.strip(),
                today_hk(),
                will_deliver=bool(smtp["host"]),
            )
            if smtp["host"]:
                send_emails(campaign, smtp)
            st.session_state.campaign = campaign_csv(campaign)
            sent = sum(1 for row in campaign if row["status"] == "sent")
            failed = sum(1 for row in campaign if row["status"] == "failed")
            held = sum(1 for row in campaign if row["status"] == "control group")
            st.success(f"Approved. {sent} sent, {failed} failed, {held} in the control group.")

    if st.session_state.get("campaign"):
        st.download_button("Download the campaign file", data=st.session_state.campaign, file_name="campaign.csv", mime="text/csv")


def _delta(current, previous):
    gap = current - previous
    if abs(gap) >= 100:
        return f"{gap:,.0f}"
    return f"{gap:,.1f}"


main()
