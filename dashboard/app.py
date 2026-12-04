import os
from datetime import datetime, timezone

import httpx
import streamlit as st
from streamlit.errors import StreamlitAPIException

from dashboard.queue_helpers import (
    calculate_queue_summary_metrics,
    format_escalation_warning_banner,
    format_queue_display_row,
    format_ticket_preparation_banner,
    resolve_preserved_ticket_selection,
    should_refresh_review_editor,
    sort_active_queue_items,
)

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("API_KEY", "").strip()

st.set_page_config(
    page_title="NovaDesk Support Dashboard",
    page_icon="🎫",
    layout="wide",
)


def api_request(method, endpoint, **kwargs):
    """Send an authenticated request to the FastAPI backend."""
    headers = kwargs.pop("headers", {})
    if API_KEY:
        headers["X-API-Key"] = API_KEY

    try:
        with httpx.Client(timeout=30.0) as client:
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
            detail = exc.response.json().get("detail", "Request failed.")
        except Exception:
            detail = exc.response.text

        st.error(f"API error ({exc.response.status_code}): {detail}")

    except httpx.RequestError:
        st.error("Cannot connect to FastAPI. Make sure the backend is running.")

    return None


def _rerun_fragment_safely() -> None:
    """Prefer fragment-scoped rerun when valid; fall back to standard rerun in full-script contexts."""
    try:
        st.rerun(scope="fragment")
    except StreamlitAPIException:
        st.rerun()


st.title("🎫 NovaDesk Support Dashboard")
st.caption("Automated Priority Queue & AI Customer Support Ticket Management")

# --------------------------------------------------
# SIDEBAR NAVIGATION & SETTINGS
# --------------------------------------------------

st.sidebar.header("Navigation")

page = st.sidebar.radio(
    "Select page",
    ["Live Queue & Overview", "All Tickets", "Submit Ticket"],
)

st.sidebar.divider()
st.sidebar.subheader("Live Refresh Settings")
auto_refresh = st.sidebar.toggle("🔄 Auto-refresh live data", value=True)
refresh_interval = st.sidebar.select_slider(
    "Refresh interval (seconds)",
    options=[3, 5, 10, 15, 30],
    value=5,
    disabled=not auto_refresh,
)


# --------------------------------------------------
# PAGE 1: LIVE QUEUE & OVERVIEW
# --------------------------------------------------

if page == "Live Queue & Overview":
    st.header("Priority Queue & Real-Time Processing")

    @st.fragment(run_every=refresh_interval if auto_refresh else None)
    def render_live_queue_section():
        queue_data = api_request("GET", "/tickets/queue/status")

        if queue_data is not None:
            summary = queue_data.get("summary", {})
            metrics = calculate_queue_summary_metrics(summary)

            col1, col2, col3, col4, col5 = st.columns(5)
            col1.metric("Total Tickets", metrics["total"], help="All tickets in system including historical")
            col2.metric("Historical Unqueued", metrics["not_queued"], help="Historical tickets not part of active automated queue")
            col3.metric("Queued", metrics["queued"], help="Tickets waiting in priority queue")
            col4.metric("Processing", metrics["processing"], help="Tickets currently being processed by worker")
            col5.metric("AI Draft Completed", metrics["completed"], help="AI drafts generated and ready for human review")

            col6, col7, col8, col9 = st.columns(4)
            col6.metric("Specialist Escalated", metrics["specialist_escalated"], help="Tickets flagged for mandatory specialist human review (independent of drafting)")
            col7.metric("Human Approved", metrics["human_approved"], help="Drafts reviewed and approved by support agent")
            col8.metric("Customer Resolved", metrics["customer_resolved"], help="Tickets marked as resolved/closed in lifecycle")
            col9.metric("Failed Processing", metrics["failed"], help="Processing attempts exhausted")

            # Processing progress (excluding historical not_queued tickets)
            w_total = metrics["workflow_total"]
            term_count = metrics["terminal_count"]
            st.progress(
                metrics["progress_ratio"],
                text=f"Active Queue Progress: {term_count} / {w_total} workflow tickets processed ({int(metrics['progress_ratio'] * 100)}%) — excluding {metrics['not_queued']} historical unqueued records",
            )

            st.subheader("Active Priority Queue")
            active_items = queue_data.get("active_items", [])

            if not active_items:
                st.info("The priority queue is currently idle. No tickets waiting or processing.")
            else:
                sorted_items = sort_active_queue_items(active_items)
                display_rows = [format_queue_display_row(item) for item in sorted_items]

                st.caption(
                    "Tickets are displayed in exact worker scheduling order (Effective Priority DESC, Queued At ASC, ID ASC). "
                    "Rows marked with 🔥 reflect priority boosts gained through waiting-time aging."
                )

                # Hide internal helper columns (such as is_aged) from the user-facing table
                user_table_rows = [
                    {k: v for k, v in row.items() if k != "is_aged"}
                    for row in display_rows
                ]

                st.dataframe(
                    user_table_rows,
                    use_container_width=True,
                    hide_index=True,
                )

            # Scheduler Configuration details
            st.divider()
            with st.expander("ℹ️ Active Scheduler & Aging Configuration"):
                cfg = queue_data.get("scheduler_config", {})
                weights = cfg.get("priority_weights", {})
                w_str = ", ".join(f"{k.capitalize()}: {v} pts" for k, v in weights.items()) if isinstance(weights, dict) else str(weights)

                st.write(f"- **Base Priority Weights:** {w_str}")
                st.write(f"- **Discrete Aging Interval:** +{cfg.get('aging_step_points', 5)} priority points every {cfg.get('aging_interval_seconds', 30)} seconds waiting in queue")
                st.write(f"- **Maximum Retry Attempts:** {cfg.get('default_max_attempts', 3)} attempts before permanent failure")

        else:
            st.warning("Unable to fetch queue metrics. Ensure the backend API is running.")

    render_live_queue_section()


# --------------------------------------------------
# PAGE 2: ALL TICKETS & HUMAN REVIEW
# --------------------------------------------------

elif page == "All Tickets":
    st.header("Customer Support Tickets")

    if st.button("Refresh tickets now"):
        st.rerun()

    col1, col2, col3, col4 = st.columns(4)

    with col1:
        category_filter = st.selectbox(
            "Category",
            ["All", "billing", "technical", "account", "other"],
            key="all_tickets_category_filter",
        )

    with col2:
        urgency_filter = st.selectbox(
            "Urgency",
            ["All", "high", "medium", "low"],
            key="all_tickets_urgency_filter",
        )

    with col3:
        review_filter = st.selectbox(
            "Review Status",
            ["All", "pending", "approved", "rejected"],
            key="all_tickets_review_filter",
        )

    with col4:
        queue_filter = st.selectbox(
            "Queue Status",
            ["All", "queued", "processing", "completed", "escalated", "failed", "not_queued"],
            key="all_tickets_queue_filter",
        )

    @st.fragment(run_every=refresh_interval if auto_refresh else None)
    def render_all_tickets_live_section():
        result = api_request("GET", "/tickets", params={"limit": 100})

        if result is not None:
            tickets = result.get("tickets", [])
            st.metric("Total Tickets in System", result.get("total", 0))

            if not tickets:
                st.info("No tickets available.")
                return

            filtered = [
                t
                for t in tickets
                if (category_filter == "All" or t["category"] == category_filter)
                and (urgency_filter == "All" or t["urgency"] == urgency_filter)
                and (review_filter == "All" or t["review_status"] == review_filter)
                and (queue_filter == "All" or t.get("queue_status") == queue_filter)
            ]

            st.dataframe(
                [
                    {
                        "ID": t["id"],
                        "Category": t["category"],
                        "Urgency": t["urgency"],
                        "Priority": t.get("base_priority", "-"),
                        "Escalated": "🚨 Yes" if t.get("requires_escalation") else "No",
                        "Strategy": t.get("response_strategy") or "-",
                        "Queue Status": t.get("queue_status", "not_queued"),
                        "Sentiment": t["sentiment"],
                        "Review": t["review_status"],
                        "Status": t["status"],
                        "Created": str(t["created_at"])[:19],
                    }
                    for t in filtered
                ],
                use_container_width=True,
                hide_index=True,
            )

            if filtered:
                st.divider()
                option_ids = [t["id"] for t in filtered]
                preserved_id = resolve_preserved_ticket_selection(
                    option_ids=option_ids,
                    current_selection=st.session_state.get("selected_ticket_id"),
                )
                if preserved_id is not None and st.session_state.get("selected_ticket_id") != preserved_id:
                    st.session_state["selected_ticket_id"] = preserved_id

                selected_id = st.selectbox(
                    "Select a ticket to review or manage",
                    options=option_ids,
                    format_func=lambda ticket_id: f"Ticket #{ticket_id}",
                    key="selected_ticket_id",
                )

                ticket = api_request("GET", f"/tickets/{selected_id}")

                if ticket is not None:
                    st.subheader(f"Ticket #{selected_id}")

                    st.write("**Customer Message**")
                    st.write(ticket["email"])

                    st.write(
                        f"**Category:** {ticket['category']} | "
                        f"**Urgency:** {ticket['urgency']} | "
                        f"**Sentiment:** {ticket['sentiment']} | "
                        f"**Base Priority:** {ticket.get('base_priority', 10)}"
                    )

                    # Specialist Escalation Warning Banner
                    if ticket.get("requires_escalation"):
                        st.error(format_escalation_warning_banner(ticket.get("escalation_reason")))

                    q_status = ticket.get("queue_status", "not_queued")
                    r_status = ticket.get("review_status", "pending")
                    attempts = ticket.get("attempts", 0)
                    max_attempts = ticket.get("max_attempts", 3)

                    # Dynamic Status Banner (depends on both queue_status and review_status)
                    banner_level, banner_text = format_ticket_preparation_banner(
                        queue_status=q_status,
                        review_status=r_status,
                        attempts=attempts,
                        max_attempts=max_attempts,
                        last_error=ticket.get("last_error"),
                        escalation_reason=ticket.get("escalation_reason"),
                        rag_status=ticket.get("rag_status"),
                    )
                    if banner_level == "info":
                        st.info(banner_text)
                    elif banner_level == "warning":
                        st.warning(banner_text)
                    elif banner_level == "success":
                        st.success(banner_text)
                    elif banner_level == "error":
                        st.error(banner_text)

                    if q_status == "failed" and r_status == "pending":
                        if st.button("🔄 Retry / Re-enqueue Ticket"):
                            retry_res = api_request("POST", f"/tickets/{selected_id}/generate-draft")
                            if retry_res is not None:
                                st.success("Ticket re-enqueued for processing.")
                                _rerun_fragment_safely()
                    elif q_status == "not_queued" and r_status == "pending":
                        if st.button("Enqueue for AI Response"):
                            enq_res = api_request("POST", f"/tickets/{selected_id}/generate-draft")
                            if enq_res is not None:
                                st.success("Ticket enqueued for background processing.")
                                _rerun_fragment_safely()

                    # ------------------------------------------
                    # RESPONSE DRAFT & EVIDENCE DISPLAY
                    # ------------------------------------------
                    if ticket.get("ai_draft"):
                        if q_status in ("queued", "processing"):
                            st.subheader("Previous Response Draft (Preserved During Regeneration)")
                        else:
                            st.subheader("Prepared Response Draft")
                        strat = ticket.get("response_strategy", "standard_rag")
                        orig = ticket.get("draft_origin", "llm")
                        st.caption(f"**Strategy:** `{strat}` | **Draft Origin:** `{orig}`")
                        preview_key = f"draft_preview_{selected_id}_{q_status}_{ticket.get('processing_completed_at') or 'init'}"
                        st.text_area(
                            "Draft response",
                            value=ticket["ai_draft"],
                            height=200,
                            disabled=True,
                            key=preview_key,
                        )

                    if ticket.get("rag_evidence"):
                        with st.expander("Supporting FAQ Evidence"):
                            for evidence in ticket["rag_evidence"]:
                                st.write("**Source:**", evidence.get("source"))
                                st.write(evidence.get("content"))
                                st.divider()

                    # ------------------------------------------
                    # HUMAN REVIEW (APPROVE / EDIT / REJECT / REGENERATE)
                    # ------------------------------------------
                    if (
                        r_status == "pending"
                        and ticket.get("ai_draft")
                        and q_status not in ("queued", "processing")
                    ):
                        st.subheader("Agent Review")

                        review_key = f"review_input_{selected_id}"
                        review_src_key = f"review_src_{selected_id}"
                        should_reset, new_sig = should_refresh_review_editor(
                            cached_signature=st.session_state.get(review_src_key),
                            ai_draft=ticket["ai_draft"],
                            processing_completed_at=ticket.get("processing_completed_at"),
                            has_existing_input=(review_key in st.session_state),
                        )
                        if should_reset:
                            st.session_state[review_key] = ticket["ai_draft"]
                            st.session_state[review_src_key] = new_sig

                        edited_response = st.text_area(
                            "Review or edit the response before approval",
                            height=200,
                            key=review_key,
                        )

                        approve_col, reject_col = st.columns(2)

                        with approve_col:
                            if st.button("Approve Response"):
                                review_result = api_request(
                                    "PATCH",
                                    f"/tickets/{selected_id}/review",
                                    json={
                                        "action": "approve",
                                        "response": edited_response,
                                    },
                                )
                                if review_result is not None:
                                    st.success("Response approved by an agent.")
                                    _rerun_fragment_safely()

                        with reject_col:
                            if st.button("Reject Response"):
                                review_result = api_request(
                                    "PATCH",
                                    f"/tickets/{selected_id}/review",
                                    json={"action": "reject"},
                                )
                                if review_result is not None:
                                    st.session_state.pop(review_key, None)
                                    st.session_state.pop(review_src_key, None)
                                    st.warning("Response rejected by an agent.")
                                    _rerun_fragment_safely()

                    elif r_status == "approved":
                        st.write("**Approved Response**")
                        st.write(ticket.get("reviewed_response"))

                    elif r_status == "rejected":
                        if q_status not in ("queued", "processing"):
                            if st.button("🔄 Regenerate Response"):
                                regen_res = api_request("POST", f"/tickets/{selected_id}/generate-draft")
                                if regen_res is not None:
                                    st.session_state.pop(f"review_input_{selected_id}", None)
                                    st.session_state.pop(f"review_src_{selected_id}", None)
                                    st.info("Ticket queued for background response regeneration.")
                                    _rerun_fragment_safely()

                    # ------------------------------------------
                    # TICKET STATUS LIFECYCLE MANAGEMENT
                    # ------------------------------------------
                    st.divider()
                    st.subheader("Ticket Status")

                    allowed_transitions = {
                        "new": ["open"],
                        "open": ["in_progress", "waiting_customer", "resolved"],
                        "in_progress": ["waiting_customer", "resolved"],
                        "waiting_customer": ["open", "in_progress", "resolved"],
                        "resolved": ["open", "closed"],
                        "closed": [],
                    }

                    current_status = ticket["status"]
                    options = allowed_transitions.get(current_status, [])
                    st.write(f"Current status: **{current_status}**")

                    if options:
                        new_status = st.selectbox(
                            "Change status to",
                            options=options,
                            key=f"status_select_{selected_id}",
                        )

                        if st.button("Update Ticket Status"):
                            status_res = api_request(
                                "PATCH",
                                f"/tickets/{selected_id}/status",
                                json={"status": new_status},
                            )
                            if status_res is not None:
                                st.success("Ticket status updated.")
                                _rerun_fragment_safely()

    render_all_tickets_live_section()


# --------------------------------------------------
# PAGE 3: SUBMIT TICKET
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
        clean_email = email.strip()
        if not clean_email:
            st.warning("Please enter a customer message.")
        elif len(clean_email) > 4000:
            st.warning("Ticket message exceeds the maximum allowed length of 4,000 characters.")
        else:
            with st.spinner("Submitting and queuing ticket..."):
                res = api_request(
                    "POST",
                    "/tickets/classify",
                    json={"email": clean_email},
                )

            if res is not None:
                st.success(
                    f"Ticket #{res['id']} submitted and automatically queued for AI response generation! "
                    f"(Category: {res.get('category')}, Urgency: {res.get('urgency')}, Priority: {res.get('base_priority')})"
                )
                st.json(res)
