# RetainFlow HK

A Streamlit dashboard for a shop owner: read a sales export, find customers who have not returned, review an offer, then approve an email campaign.

```bash
pip install -r requirements.txt
streamlit run app.py
```

### Two-minute classroom demo (no accounts needed)
1. Open the app without uploading anything. The sample contains 2,502 sales from 500 customers. December only runs through December 7: don't compare it with a full November without mentioning that.
2. Show the **At risk** table. On the sample, the median gap between visits is 18 days. Python marks customers at risk after 27 days away and lost after 54. A customer last seen 30 days before the last sale is therefore at risk. Switching **VIP only** changes the table, not the campaign.
3. Switch the message language or edit a group template. The same template produces different messages because Python fills in each customer's name, product and offer. To demonstrate WhatsApp, enter your own team phone and open a draft. It opens the prepared text; it does not press Send.
4. Leave the email server blank and click **Approve preview**. With the default campaign groups, the CSV contains **191 previews and 21 controls**. No email was sent. The control group is held back so the owner can compare outcomes later.

### Explain the code
- `app.py` connects the parts. Streamlit reruns it when an input changes. `st.session_state` keeps the draft between reruns; clicking the approval button is what triggers campaign preparation or sending.
- `rules.py` calculates visits, spend, groups and the control list. `timing_from_sales()` computes the cutoffs; `label_customers()` applies them. There is no AI prediction of churn. `build_campaign()` prepares rows; only `send_emails()` can mark one as sent.
- `views.py` plots the calculated totals with Plotly, displays the table, and encodes the message into a WhatsApp link.
- `ai_help.py` asks the HKUST GenAI gateway to suggest unrecognised columns, interpret aggregate facts and draft group templates. It sends column titles and counts, not sample cell values. Names, contact details and the actual offer are filled in locally. Python displays the measured figures; the owner reviews the wording.
- `impact.py` compares real customer sends against the control group over days 1–30 after approval. Estimated extra revenue = (revenue per sent customer − revenue per control customer) × number sent. An estimate is not proof of cause.

### Optional connections
- **Live AI:** use your HKUST GenAI `api-key` in the sidebar, or set `HKUST_GENAI_API_KEY` (or `OPENAI_API_KEY`) in Streamlit Cloud **Secrets**. The app calls `https://hkust.azure-api.net/hkust-genai/v1/chat/completions` with model `gpt-4.1-mini`. With no key, a failed request, or an unusable suggestion, it falls back to local rules/templates. Do not commit keys.
- **Real email:** use the sidebar's **Email server** settings for an SMTP account supporting STARTTLS (usually port 587). With **Test mode** on, enter your team inbox: every eligible message goes there, **one per selected non-control customer**. Start with a small file if you want to test delivery. With test mode off, a valid customer email is required. `sent` means the mail server accepted the message, not that it reached the inbox.
- **Following month:** upload new sales covering the 30-day observation window and one original live campaign CSV. Test sends and previews do not count as real outreach. Older exports lack a mode column, so only confirm one if it actually represents customer sends.

Run the offline checks with `python -m unittest discover -v`. AI and SMTP responses are simulated in tests; no test contacts customers.
