"""The rules for the Streamlit version of RetainFlow HK.

app.py only shows what these functions return. Each function is one step
from the team memo (13 December 2026). Every figure comes from the file.
Nothing here invents a number.

The timing rule, in one sentence: measure the usual gap between visits,
call a customer at risk after 1.5 times that gap, and lost after 3 times
that gap. A 3-week habit then becomes about one month and about two months.
"""

from __future__ import annotations

import csv
import io
import random
import smtplib
import ssl
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from email import policy
from email.errors import MessageError, NonASCIILocalPartDefect
from email.message import EmailMessage
from statistics import median

# 1.5 x a 3-week gap is about a month. 3 x that gap is about two months.
AT_RISK_MULTIPLE = 1.5
LOST_MULTIPLE = 3
CONTROL_FRACTION = 0.1
CONTROL_SEED = 6670  # the course number, so the same file always picks the same people
HK = timezone(timedelta(hours=8))

GROUPS = ("New", "Active", "At risk", "Lost")

# Step 2. Names we recognise before we look at the values.
COLUMN_ALIASES = {
    "customer": ("customer_id", "customer", "member_id", "member", "client_id", "client", "user_id"),
    "date": ("transaction_date", "order_date", "sale_date", "invoice_date", "date", "day"),
    "amount": ("amount_hkd", "amount", "total", "revenue", "sales", "price", "spend"),
    "product": ("item_name", "product_name", "product", "item", "service"),
    "category": ("item_category", "category", "type"),
    "name": ("customer_name", "name", "full_name"),
    "phone": ("phone_number", "phone", "mobile", "tel"),
    "email": ("email", "e-mail", "mail"),
    "opt_in": ("opt_in_whatsapp", "opt_in", "consent", "subscribed", "marketing"),
}

YES_WORDS = {"yes", "y", "true", "1", "agreed", "opt-in", "opt in"}
NO_WORDS = {"no", "n", "false", "0", "refused", "unsubscribe", "opt-out", "opt out"}

TEMPLATES = {
    "Cantonese": {
        "New": "{name}，多謝你嚟。你試咗 {product}。{offer}\n回覆 UN 取消訂閱",
        "Active": "{name}，你好。{offer}\n回覆 UN 取消訂閱",
        "At risk": "{name}，好耐無見。你上次嚟係 {product}。{offer}\n回覆 UN 取消訂閱",
        "Lost": "{name}，好耐無見，我哋仲有 {product}。{offer}\n回覆 UN 取消訂閱",
    },
    "English": {
        "New": "Hi {name}, thanks for coming in. You tried {product}. {offer}\nReply UN to unsubscribe",
        "Active": "Hi {name}. {offer}\nReply UN to unsubscribe",
        "At risk": "Hi {name}, we have not seen you for a while. Last time you came for {product}. {offer}\nReply UN to unsubscribe",
        "Lost": "Hi {name}, it has been a long time. We still have {product}. {offer}\nReply UN to unsubscribe",
    },
}


def today_hk():
    return datetime.now(HK).date()


def _clean_header(name):
    text = str(name or "").strip().lower()
    for mark in (" ", "_", "-", "/", "(", ")"):
        text = text.replace(mark, "")
    return text


def match_columns(headers):
    """Step 2, first try: compare the column titles with common names."""
    found = {}
    cleaned = {_clean_header(header): header for header in headers}
    for role, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            key = _clean_header(alias)
            if key in cleaned:
                found[role] = cleaned[key]
                break
    return found


def _parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text or text.lower() in {"none", "nan"}:
        return None
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text[:10], pattern).date()
        except ValueError:
            continue
    return None


def _parse_amount(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value or "").strip().lower().replace(",", "").replace("hk$", "").replace("$", "")
    if not text or text in {"none", "nan"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def guess_columns(headers, rows, already):
    """Step 2, second try: look at the title and a few values.

    Used only for a required column that the names did not match.
    A date column is one whose values are dates. An amount column is one
    whose values are numbers. A customer column repeats, and is not a date.
    """
    found = dict(already)
    sample = rows[:30]

    def values(header):
        return [row.get(header) for row in sample]

    if "date" not in found:
        best_header, best_score = None, 0
        for header in headers:
            if header in found.values():
                continue
            score = sum(1 for value in values(header) if _parse_date(value))
            if score > best_score:
                best_header, best_score = header, score
        if best_header and best_score >= 3:
            found["date"] = best_header

    if "amount" not in found:
        best_header, best_score = None, 0
        for header in headers:
            if header in found.values():
                continue
            score = sum(1 for value in values(header) if _parse_amount(value) is not None)
            if score > best_score:
                best_header, best_score = header, score
        if best_header and best_score >= 3:
            found["amount"] = best_header

    if "customer" not in found:
        best_header, best_score = None, 0
        for header in headers:
            if header in found.values():
                continue
            texts = [str(value).strip() for value in values(header) if str(value or "").strip()]
            dates = sum(1 for value in values(header) if _parse_date(value))
            if len(texts) < 3 or dates > len(texts) / 2:
                continue
            repeats = len(texts) - len(set(texts))
            if repeats > best_score:
                best_header, best_score = header, repeats
        if best_header:
            found["customer"] = best_header
    return found


def read_csv(text):
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    headers = list(reader.fieldnames or [])
    return headers, list(reader)


def read_excel(source):
    from openpyxl import load_workbook

    book = load_workbook(source, read_only=True, data_only=True)
    sheet = book.active
    raw_rows = list(sheet.iter_rows(values_only=True))
    book.close()
    if not raw_rows:
        return [], []
    headers = [str(cell).strip() if cell is not None else "" for cell in raw_rows[0]]
    rows = []
    for raw in raw_rows[1:]:
        rows.append({headers[index]: raw[index] if index < len(raw) else "" for index in range(len(headers))})
    return headers, rows


def parse_sales(rows, columns):
    """Step 2, check. Keep a line only when the customer, date and amount make sense."""
    sales = []
    skipped = 0
    has_opt = "opt_in" in columns
    for row in rows:
        customer_id = str(row.get(columns["customer"]) or "").strip()
        day = _parse_date(row.get(columns["date"]))
        amount = _parse_amount(row.get(columns["amount"]))
        if not customer_id or day is None or amount is None:
            skipped += 1
            continue
        opt_cell = row.get(columns["opt_in"]) if has_opt else None
        sales.append(
            {
                "date": day,
                "customer_id": customer_id,
                "amount": amount,
                "product": str(row.get(columns.get("product")) or "").strip(),
                "category": str(row.get(columns.get("category")) or "").strip(),
                "name": str(row.get(columns.get("name")) or "").strip(),
                "phone": str(row.get(columns.get("phone")) or "").strip(),
                "email": str(row.get(columns.get("email")) or "").strip(),
                "opt": _opt_value(opt_cell, has_opt),
            }
        )
    return sales, skipped


def _opt_value(value, column_exists):
    if not column_exists:
        return None
    text = str(value if value is not None else "").strip().lower()
    if text in YES_WORDS:
        return True
    if text in NO_WORDS:
        return False
    return None


def build_customers(sales, opt_column_present):
    """Step 3. Four facts: last visit, number of visits, total spend, favourite product.

    One calendar day counts as one visit, even when that visit has several lines.
    A recorded refusal means we never message that customer. If the file has no
    opt-in column, nobody has refused.
    """
    bucket = defaultdict(list)
    for sale in sales:
        bucket[sale["customer_id"]].append(sale)
    customers = []
    for customer_id, visits in bucket.items():
        days = sorted({sale["date"] for sale in visits})
        product_counts = Counter()
        product_spend = defaultdict(float)
        for sale in visits:
            label = sale["product"] or sale["category"]
            if label:
                product_counts[label] += 1
                product_spend[label] += sale["amount"]
        favourite = ""
        if product_counts:
            favourite = sorted(product_counts, key=lambda name: (product_counts[name], product_spend[name], name))[-1]
        latest = max(visits, key=lambda sale: sale["date"])
        customers.append(
            {
                "customer_id": customer_id,
                "name": latest["name"],
                "phone": latest["phone"],
                "email": latest["email"],
                "opt_in": _agreed(visits, opt_column_present),
                "first_visit": days[0],
                "last_visit": days[-1],
                "visits": len(days),
                "spend": sum(sale["amount"] for sale in visits),
                "favourite": favourite,
            }
        )
    return customers


def _agreed(visits, opt_column_present):
    if not opt_column_present:
        return True
    answers = [sale["opt"] for sale in visits if sale["opt"] is not None]
    if False in answers:
        return False
    if True in answers:
        return True
    return False


def timing_from_sales(sales):
    by_customer = defaultdict(set)
    for sale in sales:
        by_customer[sale["customer_id"]].add(sale["date"])
    gaps = []
    for days in by_customer.values():
        ordered = sorted(days)
        for earlier, later in zip(ordered, ordered[1:]):
            gaps.append((later - earlier).days)
    if not gaps:
        return {"typical_days": 21, "at_risk_days": 30, "lost_days": 60, "from_file": False}
    typical = int(round(median(gaps)))
    at_risk = max(1, int(round(typical * AT_RISK_MULTIPLE)))
    lost = max(at_risk + 1, int(round(typical * LOST_MULTIPLE)))
    return {"typical_days": typical, "at_risk_days": at_risk, "lost_days": lost, "from_file": True}


def percentile_75(values):
    """The line where the top 25% starts. One quarter of the values sit above it."""
    ordered = sorted(values)
    if not ordered:
        return 0
    index = 0.75 * (len(ordered) - 1)
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    weight = index - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def label_customers(customers, as_of, at_risk_days, lost_days):
    """Step 3. Four groups, then a VIP label on the top 25% by spend or by visits."""
    if not customers:
        return {"spend": 0, "visits": 0}
    spend_line = percentile_75([customer["spend"] for customer in customers])
    visit_line = percentile_75([customer["visits"] for customer in customers])
    for customer in customers:
        away = (as_of - customer["last_visit"]).days
        since_first = (as_of - customer["first_visit"]).days
        customer["days_away"] = away
        if away > lost_days:
            customer["group"] = "Lost"
        elif away > at_risk_days:
            customer["group"] = "At risk"
        elif customer["visits"] <= 2 and since_first <= at_risk_days:
            customer["group"] = "New"
        else:
            customer["group"] = "Active"
        customer["vip"] = customer["spend"] >= spend_line or customer["visits"] >= visit_line
    return {"spend": spend_line, "visits": visit_line}


def customers_as_of(sales, as_of, at_risk_days, lost_days, opt_column_present):
    past = [sale for sale in sales if sale["date"] <= as_of]
    customers = build_customers(past, opt_column_present)
    lines = label_customers(customers, as_of, at_risk_days, lost_days)
    return customers, lines


def understood_sentence(sales, customers, skipped):
    """Step 2. The one sentence the memo asks for, plus the skip count when it is not zero."""
    if not sales:
        return "The file has no usable sales."
    start = min(sale["date"] for sale in sales)
    end = max(sale["date"] for sale in sales)
    sentence = (
        f"Understood: {len(sales):,} sales, {len(customers):,} customers, "
        f"from {_day_month(start)} to {_day_month(end)}."
    )
    if start.year != end.year:
        sentence = (
            f"Understood: {len(sales):,} sales, {len(customers):,} customers, "
            f"from {_day_month(start)} {start.year} to {_day_month(end)} {end.year}."
        )
    if skipped:
        sentence += f" {skipped:,} lines were skipped."
    return sentence


def _day_month(day):
    return f"{day.day} {day.strftime('%B')}"


def _month_key(day):
    return (day.year, day.month)


def previous_month(day):
    first = day.replace(day=1)
    return first - timedelta(days=1)


def month_sales(sales, month):
    return [sale for sale in sales if _month_key(sale["date"]) == month]


def average_basket(sales):
    if not sales:
        return 0
    return sum(sale["amount"] for sale in sales) / len(sales)


def dashboard_numbers(sales, as_of, at_risk_days, lost_days, opt_column_present):
    """Step 4. Four numbers, each against the previous calendar month."""
    this_key = _month_key(as_of)
    last_day = previous_month(as_of)
    last_key = _month_key(last_day)
    this_sales = month_sales(sales, this_key)
    last_sales = month_sales(sales, last_key)
    this_customers, _ = customers_as_of(sales, as_of, at_risk_days, lost_days, opt_column_present)
    last_customers, _ = customers_as_of(sales, last_day, at_risk_days, lost_days, opt_column_present)

    def pack(month_sales_rows, people):
        buyers = {sale["customer_id"] for sale in month_sales_rows}
        at_risk = sum(1 for person in people if person["group"] == "At risk")
        return {
            "revenue": sum(sale["amount"] for sale in month_sales_rows),
            "customers": len(buyers),
            "basket": average_basket(month_sales_rows),
            "at_risk": at_risk,
            "days": len({sale["date"] for sale in month_sales_rows}),
        }

    return {
        "this": pack(this_sales, this_customers),
        "last": pack(last_sales, last_customers),
        "this_label": as_of.strftime("%B"),
        "last_label": last_day.strftime("%B"),
        "customers": this_customers,
    }


def monthly_revenue(sales):
    totals = defaultdict(float)
    for sale in sales:
        totals[sale["date"].strftime("%Y-%m")] += sale["amount"]
    return sorted(totals.items())


def group_counts(customers):
    counts = {group: 0 for group in GROUPS}
    for customer in customers:
        counts[customer["group"]] += 1
    return counts


def top_products(sales, limit=8):
    totals = defaultdict(float)
    for sale in sales:
        name = sale["product"] or sale["category"]
        if name:
            totals[name] += sale["amount"]
    ordered = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    return ordered[:limit]


def product_change(sales, as_of):
    """Largest rise or fall in product revenue, this month against the month before."""
    this_key = _month_key(as_of)
    last_key = _month_key(previous_month(as_of))
    this_totals = defaultdict(float)
    last_totals = defaultdict(float)
    for sale in sales:
        name = sale["product"] or sale["category"]
        if not name:
            continue
        if _month_key(sale["date"]) == this_key:
            this_totals[name] += sale["amount"]
        elif _month_key(sale["date"]) == last_key:
            last_totals[name] += sale["amount"]
    names = set(this_totals) | set(last_totals)
    if not names:
        return None
    name = max(names, key=lambda item: abs(this_totals[item] - last_totals[item]))
    return name, this_totals[name] - last_totals[name]


def three_points(sales, numbers, customers, contact_groups):
    """Step 4. Three sentences. Only numbers this file produced."""
    this = numbers["this"]
    last = numbers["last"]
    change = product_change(sales, max(sale["date"] for sale in sales))
    revenue = (
        f"{numbers['this_label']} revenue is HK${this['revenue']:,.0f}, against "
        f"HK${last['revenue']:,.0f} in {numbers['last_label']} "
        f"({this['days']} days of sales in {numbers['this_label']})."
    )
    if change:
        name, delta = change
        direction = "up" if delta >= 0 else "down"
        revenue += f" The biggest product move is {name}, {direction} HK${abs(delta):,.0f}."
    at_risk = [person for person in customers if person["group"] == "At risk"]
    lost = [person for person in customers if person["group"] == "Lost"]
    vip_at_risk = sum(1 for person in at_risk if person["vip"])
    attention = (
        f"{len(at_risk)} customers are at risk and {len(lost)} are lost. "
        f"{vip_at_risk} of the at-risk customers are VIPs."
    )
    reachable = [person for person in customers if person["group"] in contact_groups and person["opt_in"]]
    names = " and ".join(contact_groups) if contact_groups else "no group"
    action = (
        f"This week the list is {names}: {len(reachable)} people who agreed to messages, "
        f"before 1 in 10 is set aside as the control group."
    )
    return [revenue, attention, action]


def auto_offer(group, vip, product, max_discount, language):
    """Step 6. Empty owner box: stay inside the maximum discount, and name the favourite product."""
    product = product or ("下次嚟" if language == "Cantonese" else "your next visit")
    cap = max(0, float(max_discount))
    if group == "Active":
        if language == "Cantonese":
            return f"今個星期照常有{product}。"
        return f"{product} is on as usual this week."
    if group == "New":
        welcome = min(10, cap)
        if language == "Cantonese":
            return f"歡迎優惠：{product} {welcome:.0f}% off。"
        return f"Welcome offer: {welcome:.0f}% off {product}."
    if group == "Lost" or (group == "At risk" and vip):
        rate = cap
    else:
        rate = cap / 2
    if language == "Cantonese":
        return f"{product} {rate:.0f}% off。"
    return f"{rate:.0f}% off {product}."


def apply_owner_offer(text, customer):
    product = customer["favourite"] or "your next visit"
    return text.replace("{product}", product).replace("{name}", customer["name"])


def offer_for(customer, owner_text, max_discount, language):
    if owner_text and owner_text.strip():
        return apply_owner_offer(owner_text.strip(), customer)
    return auto_offer(customer["group"], customer["vip"], customer["favourite"], max_discount, language)


def footer_for(language):
    if language == "Cantonese":
        return "回覆 UN 取消訂閱"
    return "Reply UN to unsubscribe"


def fill_message(template, customer, offer, language):
    """Step 7. One template, then the customer's own name, product and offer."""
    name = (customer["name"] or "").strip()
    product = customer["favourite"] or ("下次嚟" if language == "Cantonese" else "your next visit")
    text = template or ""
    if name:
        text = text.replace("{name}", name)
    else:
        text = text.replace("{name}，", "").replace("{name}, ", "").replace("Hi {name}", "Hi")
        text = text.replace("{name}", "")
    text = text.replace("{product}", product).replace("{offer}", offer)
    footer = footer_for(language)
    body = text.replace(footer, "").strip()
    return f"{body}\n{footer}" if body else footer


def default_template(group, language):
    language_templates = TEMPLATES.get(language) or TEMPLATES["Cantonese"]
    return language_templates[group]


def selected_customers(customers, groups):
    """People in the chosen groups who did not refuse messages."""
    return [customer for customer in customers if customer["group"] in groups and customer["opt_in"]]


def pick_control(customers):
    """Step 8. About 1 in 10 of the selected customers, the same people every time for this file."""
    ids = sorted(customer["customer_id"] for customer in customers)
    count = round(len(ids) * CONTROL_FRACTION)
    picker = random.Random(CONTROL_SEED)
    picker.shuffle(ids)
    return set(ids[:count])


def _mailbox(value):
    """Return one mailbox, never an address list or an injected header."""
    if not isinstance(value, str) or not value.strip() or "\r" in value or "\n" in value:
        return ""
    try:
        header = policy.default.header_factory("To", value.strip())
        # International mailboxes are valid if the SMTP server supports SMTPUTF8.
        if len(header.addresses) == 1 and all(isinstance(d, NonASCIILocalPartDefect) for d in header.defects):
            address = header.addresses[0]
            if address.username and address.domain:
                return address.addr_spec
    except (MessageError, ValueError, IndexError, RecursionError):
        pass
    return ""


def reachable(customer, test_mode):
    """Email is the channel. In test mode the team address stands in for the customer."""
    if test_mode:
        return True
    return bool(_mailbox(customer.get("email")))


def build_campaign(customers, control_ids, templates, owner_offers, max_discount, language, test_mode, team_email, send_date, will_deliver):
    """Prepare previews or pending sends. Only send_emails can confirm 'sent'."""
    rows = []
    for customer in sorted(customers, key=lambda person: (person["group"], person["customer_id"])):
        offer = offer_for(customer, owner_offers.get(customer["group"], ""), max_discount, language)
        message = fill_message(templates.get(customer["group"], ""), customer, offer, language)
        if customer["customer_id"] in control_ids:
            status = "control group"
            recipient = ""
        else:
            recipient = _mailbox(team_email if test_mode else customer.get("email"))
            if not will_deliver and (test_mode or recipient):
                status = "preview"
            else:
                status = "pending" if recipient else "failed"
        rows.append(
            {
                "date": send_date.isoformat(),
                "customer_id": customer["customer_id"],
                "name": customer["name"],
                "group": customer["group"],
                "offer": offer,
                "message": message,
                "status": status,
                "recipient": recipient,
            }
        )
    return rows


def campaign_csv(rows, mode=None):
    buffer = io.StringIO()
    fieldnames = ["date", "customer_id", "name", "group", "offer", "message", "status"]
    if mode is not None:
        fieldnames.append("mode")
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({**row, "mode": mode})
    return buffer.getvalue()


def _send_row(server, row, user):
    recipient = _mailbox(row.get("recipient"))
    if not recipient:
        return "failed"
    message = EmailMessage()
    message["To"] = recipient
    message["From"] = user or recipient
    message["Subject"] = f"RetainFlow {row['group']}"
    message.set_content(row["message"])
    refused = server.send_message(message)
    return "failed" if refused else "sent"


def send_emails(rows, smtp):
    """Deliver pending rows once over verified STARTTLS; update and return the same rows."""
    pending = [row for row in rows if row["status"] == "pending"]
    if not pending:
        return rows
    host = (smtp or {}).get("host")
    if not host or not host.strip():
        for row in pending:
            row["status"] = "preview"
        return rows

    user = smtp.get("user") or ""
    try:
        raw_port = smtp.get("port")
        port = 587 if raw_port in (None, "") else int(str(raw_port))
        if not 1 <= port <= 65535:
            raise ValueError("Invalid SMTP port")
        with smtplib.SMTP(host.strip(), port, timeout=20) as server:
            server.starttls(context=ssl.create_default_context())
            if user:
                server.login(user, smtp.get("password") or "")
            for row in pending:
                try:
                    row["status"] = _send_row(server, row, user)
                except smtplib.SMTPServerDisconnected:
                    raise  # The shared connection is gone; don't retry the batch.
                except (smtplib.SMTPException, MessageError, ValueError, IndexError, RecursionError):
                    row["status"] = "failed"
    except (OSError, ValueError):
        # Connect, TLS, login, disconnect or QUIT failure: preserve confirmed outcomes.
        for row in pending:
            if row["status"] == "pending":
                row["status"] = "failed"
    return rows


def examples_for(group, customers, control_ids, template, owner_offer, max_discount, language, limit=3):
    """Two or three filled-in messages, mixing VIP and not when both exist."""
    people = [customer for customer in customers if customer["group"] == group and customer["customer_id"] not in control_ids]
    people.sort(key=lambda customer: customer["customer_id"])
    vips = [person for person in people if person["vip"]]
    others = [person for person in people if not person["vip"]]
    chosen = (vips[:1] + others[:1] + vips[1:] + others[1:])[:max(0, limit)]
    previews = []
    for customer in chosen:
        offer = offer_for(customer, owner_offer, max_discount, language)
        previews.append(
            {
                "name": customer["name"] or customer["customer_id"],
                "vip": customer["vip"],
                "offer": offer,
                "message": fill_message(template, customer, offer, language),
                "phone": customer["phone"],
            }
        )
    return previews


def receivers(customers, group, control_ids, test_mode):
    people = [
        customer
        for customer in customers
        if customer["group"] == group and customer["customer_id"] not in control_ids and reachable(customer, test_mode)
    ]
    return people
