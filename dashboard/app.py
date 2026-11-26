
import os

import httpx
import streamlit as st


API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("API_KEY", "").strip()

st.set_page_config(
    page_title="NovaDesk Support Dashboard",
    page_icon="🎫",
    layout="wide",
)


def api_request(method, endpoint, **kwargs):
    """Send a request to the FastAPI backend."""
    headers = kwargs.pop("headers", {})
    if API_KEY:
        headers["X-API-Key"] = API_KEY

    try:
        with httpx.Client(timeout=180.0) as client:
            response = client.request(
                method,
                f"{API_URL}{endpoint}",
                headers=headers,
                **kwargs,
            )
            response.raise_for_status()
            return response.json()

    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json().get(
                "detail", "Request failed."
            )
        except ValueError:
            detail = exc.response.text

        st.error(f"API error ({exc.response.status_code}): {detail}")

    except httpx.RequestError:
        st.error(
            "Cannot connect to FastAPI. "
            "Make sure the backend is running."
        )

    return None


st.title("🎫 NovaDesk Support Dashboard")
st.caption("AI-powered customer support ticket management")

# --------------------------------------------------
# SIDEBAR
# --------------------------------------------------

st.sidebar.header("Navigation")

page = st.sidebar.radio(
    "Select page",
    ["All Tickets", "Submit Ticket"],
)

# --------------------------------------------------
# ALL TICKETS
# --------------------------------------------------

if page == "All Tickets":
    st.header("Customer Support Tickets")

    if st.button("Refresh tickets"):
        st.rerun()

    result = api_request(
        "GET",
        "/tickets",
        params={"limit": 100},
    )

    if result is not None:
        tickets = result.get("tickets", [])

        st.metric("Total Tickets", result.get("total", 0))

        if not tickets:
            st.info("No tickets available.")

        else:
            col1, col2, col3 = st.columns(3)

            with col1:
                category_filter = st.selectbox(
                    "Category",
                    ["All", "billing", "technical", "account", "other"],
                )

            with col2:
                urgency_filter = st.selectbox(
                    "Urgency",
                    ["All", "high", "medium", "low"],
                )

            with col3:
                review_filter = st.selectbox(
                    "Review Status",
                    ["All", "pending", "approved", "rejected"],
                )

            filtered = [
                ticket
                for ticket in tickets
                if (
                    category_filter == "All"
                    or ticket["category"] == category_filter
                )
                and (
                    urgency_filter == "All"
                    or ticket["urgency"] == urgency_filter
                )
                and (
                    review_filter == "All"
                    or ticket["review_status"] == review_filter
                )
            ]

            st.dataframe(
                [
                    {
                        "ID": ticket["id"],
                        "Category": ticket["category"],
                        "Urgency": ticket["urgency"],
                        "Sentiment": ticket["sentiment"],
                        "Review": ticket["review_status"],
                        "Status": ticket["status"],
                        "Created": ticket["created_at"],
                    }
                    for ticket in filtered
                ],
                use_container_width=True,
                hide_index=True,
            )

            if filtered:
                selected_id = st.selectbox(
                    "Select a ticket to review",
                    options=[ticket["id"] for ticket in filtered],
                    format_func=lambda ticket_id: f"Ticket #{ticket_id}",
                )

                ticket = api_request(
                    "GET",
                    f"/tickets/{selected_id}",
                )

                if ticket is not None:
                    st.divider()
                    st.subheader(f"Ticket #{selected_id}")

                    st.write("**Customer Message**")
                    st.write(ticket["email"])

                    st.write(
                        f"**Category:** {ticket['category']} | "
                        f"**Urgency:** {ticket['urgency']} | "
                        f"**Sentiment:** {ticket['sentiment']}"
                    )

                    st.write(
                        f"**RAG Status:** "
                        f"{ticket.get('rag_status') or 'Not generated'}"
                    )

                    # ------------------------------------------
                    # AI DRAFT GENERATION
                    # ------------------------------------------

                    if ticket["review_status"] == "pending":
                        if st.button("Generate AI Draft"):
                            with st.spinner("Generating response..."):
                                response = api_request(
                                    "POST",
                                    f"/tickets/{selected_id}/generate-draft",
                                )

                            if response is not None:
                                st.rerun()

                    # ------------------------------------------
                    # DRAFT REVIEW
                    # ------------------------------------------

                    if ticket.get("ai_draft"):
                        st.subheader("AI-Generated Draft")

                        st.text_area(
                            "Generated response",
                            value=ticket["ai_draft"],
                            height=220,
                            disabled=True,
                        )

                    if ticket.get("rag_evidence"):
                        with st.expander("Supporting FAQ Evidence"):
                            for evidence in ticket["rag_evidence"]:
                                st.write(
                                    "**Source:**",
                                    evidence.get("source"),
                                )
                                st.write(evidence.get("content"))
                                st.divider()

                    if (
                        ticket["review_status"] == "pending"
                        and ticket.get("rag_status") == "draft_generated"
                    ):
                        st.subheader("Agent Review")

                        edited_response = st.text_area(
                            "Review or edit the response",
                            value=ticket["ai_draft"],
                            height=220,
                            key=f"review_{selected_id}",
                        )

                        approve_col, reject_col = st.columns(2)

                        with approve_col:
                            if st.button("Approve Response"):
                                result = api_request(
                                    "PATCH",
                                    f"/tickets/{selected_id}/review",
                                    json={
                                        "action": "approve",
                                        "response": edited_response,
                                    },
                                )
                                if result is not None:
                                    st.success("Response approved.")
                                    st.rerun()

                        with reject_col:
                            if st.button("Reject Response"):
                                result = api_request(
                                    "PATCH",
                                    f"/tickets/{selected_id}/review",
                                    json={"action": "reject"},
                                )
                                if result is not None:
                                    st.success("Response rejected.")
                                    st.rerun()

                    if ticket["review_status"] == "approved":
                        st.success("This ticket has been approved.")
                        st.write("**Approved Response**")
                        st.write(ticket.get("reviewed_response"))

                    if ticket["review_status"] == "rejected":
                        st.warning("The AI response was rejected.")

                    # ------------------------------------------
                    # TICKET STATUS MANAGEMENT
                    # ------------------------------------------

                    st.subheader("Ticket Status")

                    allowed_transitions = {
                        "new": ["open"],
                        "open": [
                            "in_progress",
                            "waiting_customer",
                            "resolved",
                        ],
                        "in_progress": [
                            "waiting_customer",
                            "resolved",
                        ],
                        "waiting_customer": [
                            "open",
                            "in_progress",
                            "resolved",
                        ],
                        "resolved": ["open", "closed"],
                        "closed": [],
                    }

                    current_status = ticket["status"]
                    options = allowed_transitions.get(
                        current_status, []
                    )

                    st.write(f"Current status: **{current_status}**")

                    if options:
                        new_status = st.selectbox(
                            "Change status to",
                            options=options,
                        )

                        if st.button("Update Ticket Status"):
                            result = api_request(
                                "PATCH",
                                f"/tickets/{selected_id}/status",
                                json={"status": new_status},
                            )

                            if result is not None:
                                st.success("Ticket status updated.")
                                st.rerun()

# --------------------------------------------------
# SUBMIT TICKET
# --------------------------------------------------

elif page == "Submit Ticket":
    st.header("Submit Customer Ticket")

    with st.form("ticket_form"):
        email = st.text_area(
            "Customer support message",
            placeholder="Describe the customer's issue...",
            height=160,
        )

        submitted = st.form_submit_button("Submit Ticket")

    if submitted:
        if not email.strip():
            st.warning("Please enter a customer message.")

        else:
            with st.spinner("Classifying ticket..."):
                result = api_request(
                    "POST",
                    "/tickets/classify",
                    json={"email": email},
                )

            if result is not None:
                st.success(
                    f"Ticket #{result['id']} created successfully!"
                )
                st.json(result)
