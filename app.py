"""RetainFlow HK, the Streamlit page.

The rules live in rules.py. This file only draws the page the memo describes:
settings on the left, the dashboard in the middle, one box per group, then
Approve and send, then the campaign file.
"""

import io
import os
import csv
from collections import Counter
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

import streamlit as st

import ai_help
from impact import render_impact
from views import render_charts, render_customers, whatsapp_url
from rules import (
    GROUPS,
    build_campaign,
    campaign_csv,
    customers_as_of,
    dashboard_numbers,
    default_template,
    examples_for,
    fill_message,
    guess_columns,
    match_columns,
    offer_for,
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


def ai_settings():
    # Same secret name as before, or HKUST_GENAI_API_KEY. The value is the course api-key.
    key = os.getenv("HKUST_GENAI_API_KEY") or os.getenv("OPENAI_API_KEY", "")
    if not key:
        try:
            key = st.secrets.get("HKUST_GENAI_API_KEY") or st.secrets.get("OPENAI_API_KEY", "")
        except FileNotFoundError:
            pass
    with st.sidebar.expander("AI writing and column suggestions"):
        if not key:
            key = st.text_input("HKUST GenAI API key (optional)", type="password")
        st.caption("With a key: HKUST GenAI (gpt-4.1-mini) drafts text. Without one: local rules and templates.")
        if key and st.button("Refresh AI suggestions"):
            st.session_state.pop("ai_cache", None)
    return key.strip()


def ai_result(key, instructions, data):
    if not key:
        return {}
    # Session-only cache: moving a table filter must not call a paid API again.
    cache = st.session_state.setdefault("ai_cache", {})
    signature = sha256(repr((key, instructions, data)).encode()).hexdigest()
    if signature not in cache:
        try:
            cache[signature] = ai_help.ask_json(key, instructions, data)
        except ValueError as error:
            cache[signature] = str(error)
    result = cache[signature]
    if isinstance(result, str):
        st.warning(f"{result}. Using local rules. Use ‘Refresh AI suggestions’ to retry.")
        return {}
    return result


def main():
    st.set_page_config(page_title="RetainFlow HK", layout="wide")
    st.title("RetainFlow HK")
    st.caption("Upload a sales file. The app groups customers, writes one message template per group, and waits for your approval.")

    uploaded = st.sidebar.file_uploader("Sales file (CSV or Excel)", type=["csv", "txt", "xlsx", "xlsm"])
    previous_campaign = st.sidebar.file_uploader("Last month's campaign file (optional)", type=["csv"], key="campaign_upload")

    key = ai_settings()
    file_token = sha256(uploaded.getvalue()).hexdigest() if uploaded else "bundled-sample"
    new_file = st.session_state.get("file_token") != file_token
    if new_file:
        for field in list(st.session_state):
            if field in ("campaign", "ai_cache", "timing_source") or field.startswith(("ask-", "template-", "offer-", "base-")):
                del st.session_state[field]
        st.session_state.file_token = file_token
    try:
        _, headers, rows = load_rows(uploaded)
    except (UnicodeError, csv.Error, BadZipFile, ParseError, KeyError, ValueError, OSError):
        st.error("Could not read the sales file. Upload a UTF-8 CSV or a valid Excel workbook.")
        st.stop()
    columns = match_columns(headers)
    missing = [role for role in REQUIRED if role not in columns]
    if key and missing:
        profiles = ai_help.profile_columns(headers, rows, columns)
        reply = ai_result(key, ai_help.MAP_COLUMNS, {"roles": missing, "columns": profiles})
        columns = ai_help.checked_columns(reply, profiles, columns, REQUIRED)
    columns = guess_columns(headers, rows, columns)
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
    if st.session_state.get("timing_source") != file_token:
        st.session_state.timing_source = file_token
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

    render_charts(sales, customers)
    facts = three_points(sales, numbers, customers, contact_groups)
    # Only aggregate statements and group names go to the writer, never customer records.
    totals_only = [facts[0].partition(" The biggest product move is ")[0], *facts[1:]]
    draft = ai_result(key, ai_help.DRAFT_COPY, {"facts": totals_only, "groups": contact_groups, "language": language})
    points, ai_templates = ai_help.checked_copy(draft, facts, contact_groups)
    assisted = points != facts or bool(ai_templates)
    st.caption("AI-assisted draft; figures calculated in Python." if assisted else "Local summary and built-in templates.")
    for point in points:
        st.text(point)
    render_customers(customers)
    render_impact(previous_campaign, sales)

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
            base_key = f"base-{group}-{language}"
            suggested = ai_templates.get(group, default_template(group, language))
            if template_key not in st.session_state or st.session_state[template_key] == st.session_state.get(base_key):
                st.session_state[template_key] = suggested
            st.session_state[base_key] = suggested
            templates[group] = st.text_area(f"Template for {group}", key=template_key, height=110)
            getting = receivers(chosen, group, control_ids, test_mode)
            st.write(f"{len(getting)} eligible {group.lower()} customers (control group excluded).")
            for preview in examples_for(group, chosen, control_ids, templates[group], owner_offers[group], max_discount, language):
                label = preview["name"] + (" · VIP" if preview["vip"] else "")
                st.text(f"{label}\n{preview['message']}")
            # WhatsApp is manual and separate from the email campaign. Never use a customer phone in test mode.
            contacts = {p["customer_id"]: p for p in chosen if p["group"] == group and p["customer_id"] not in control_ids
                        and whatsapp_url(team_phone if test_mode else p["phone"], "draft")}
            if contacts:
                contact_id = st.selectbox(f"WhatsApp draft for · {group}", list(contacts))
                person = contacts[contact_id]
                offer = offer_for(person, owner_offers[group], max_discount, language)
                message = fill_message(templates[group], person, offer, language)
                url = whatsapp_url(team_phone if test_mode else person["phone"], message)
                st.link_button(f"Open {group} draft in WhatsApp", url, help="Opens the text. You press Send in WhatsApp.")

    if test_mode:
        st.info("Test mode is on. Messages are addressed to the team email, not to customers in the file.")
    delivering = bool(smtp_host.strip())
    if not delivering:
        st.caption("No email server configured. Approval creates a preview CSV; no email is sent.")
    button_label = "Approve and send" if delivering else "Approve preview"
    if st.button(button_label, type="primary"):
        if delivering and test_mode and not team_email.strip():
            st.error("Type the team email first. Test emails go only to this address.")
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
            mode = ("test" if test_mode else "live") if delivering else "preview"
            if delivering:
                # Double clicks or retrying failed rows must not re-email confirmed recipients.
                batch = sha256(repr((mode, campaign)).encode()).hexdigest()
                history = st.session_state.setdefault("accepted_batches", {})
                accepted = history.get(batch, set())
                for row in campaign:
                    if row["customer_id"] in accepted:
                        row["status"] = "sent"
                if accepted:
                    st.info(f"Skipped {len(accepted)} emails already accepted for this approval.")
                send_emails(campaign, smtp)
                history[batch] = {r["customer_id"] for r in campaign if r["status"] == "sent"}
            st.session_state.campaign = campaign_csv(campaign, mode=mode)
            counts = Counter(row["status"] for row in campaign)
            if delivering:
                summary = f"{counts['sent']} accepted by the email server"
            else:
                summary = f"Preview only: {counts['preview']} prepared, 0 emails sent"
            show = st.warning if counts["failed"] else st.success
            show(f"{summary}, {counts['failed']} failed, {counts['control group']} in the control group.")

    if st.session_state.get("campaign"):
        st.download_button("Download the campaign file", data=st.session_state.campaign, file_name="campaign.csv", mime="text/csv")


def _delta(current, previous):
    gap = current - previous
    if abs(gap) >= 100:
        return f"{gap:,.0f}"
    return f"{gap:,.1f}"


main()
