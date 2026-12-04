"""
Queue and Metrics Helper Functions for the Support Dashboard.

Extracts data transformation, sorting, and priority-aging detection logic
from dashboard/app.py to enable isolated unit testing.
"""

from datetime import datetime, timezone
from typing import Any


def sort_active_queue_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Sort active queue items in the exact non-preemptive priority order used by the worker:
    1. Effective priority DESC (higher priority first)
    2. Queued_at ASC (FIFO tie-breaking for equal priority)
    3. Ticket ID ASC (deterministic final tie-breaker)
    """
    def sort_key(item: dict[str, Any]):
        eff = item.get("effective_priority")
        if eff is None:
            eff = item.get("base_priority", 10)

        q_at = item.get("queued_at")
        if q_at:
            if isinstance(q_at, str):
                try:
                    dt = datetime.fromisoformat(q_at.replace("Z", "+00:00"))
                except Exception:
                    dt = datetime.max.replace(tzinfo=timezone.utc)
            else:
                dt = q_at
        else:
            dt = datetime.max.replace(tzinfo=timezone.utc)

        t_id = item.get("id", 0)
        return (-eff, dt, t_id)

    return sorted(items, key=sort_key)


def format_queue_display_row(
    item: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Format an active queue item into a user-friendly display record,
    highlighting waiting-time aging boosts, separate processing duration,
    and retry delays without exposing internal helper columns.
    """
    base_p = item.get("base_priority", 10)
    eff_p = item.get("effective_priority", base_p)
    boost = eff_p - base_p

    # Priority display with aging indicator
    if boost > 0:
        priority_display = f"{eff_p} (Base: {base_p} | 🔥 +{boost} aged)"
    else:
        priority_display = f"{eff_p} (Base: {base_p})"

    # Queue status with retry delay indicator
    status = item.get("queue_status", "queued")
    next_retry = item.get("next_retry_at")
    if next_retry and status == "queued":
        status_display = "Queued (Retry Delay)"
    elif status == "processing":
        status_display = "⚙️ Processing"
    else:
        status_display = "⏳ Queued (Ready)"

    wait_sec = item.get("wait_time_seconds")
    wait_display = f"{wait_sec}s" if wait_sec is not None else "-"

    proc_sec = item.get("processing_duration_seconds")
    proc_display = f"{proc_sec}s" if proc_sec is not None else "-"

    attempts = item.get("attempts", 0)
    max_attempts = item.get("max_attempts", 3)

    return {
        "ID": item.get("id"),
        "Category": item.get("category"),
        "Urgency": item.get("urgency"),
        "Effective Priority": priority_display,
        "Wait Time": wait_display,
        "Processing Duration": proc_display,
        "Status": status_display,
        "Attempts": f"{attempts}/{max_attempts}",
        "Queued At": str(item.get("queued_at") or "")[:19],
        "is_aged": boost > 0,
    }


def calculate_queue_summary_metrics(summary: dict[str, int]) -> dict[str, Any]:
    """
    Derive queue overview metrics and completion percentage.
    - Excludes historical not_queued records from workflow progress calculation.
    - Distinguishes AI processing completion, human approval, and customer ticket resolution.
    - Displays specialist escalation counts independently from queue completion.
    """
    total = summary.get("total", 0)
    not_queued = summary.get("not_queued", 0)
    queued = summary.get("queued", 0)
    processing = summary.get("processing", 0)
    completed = summary.get("completed", 0)
    escalated = summary.get("escalated", 0)
    failed = summary.get("failed", 0)

    # Active processing workflow tickets (all tickets that actually entered the queue)
    workflow_total = total - not_queued

    # AI queue terminal count
    ai_completed_count = completed + escalated + failed
    progress = (ai_completed_count / workflow_total) if workflow_total > 0 else (1.0 if total > 0 else 0.0)

    # Independent metrics
    specialist_escalated = summary.get("specialist_escalated", escalated)
    human_approved = summary.get("human_approved", 0)
    customer_resolved = summary.get("customer_resolved", 0)

    return {
        "total": total,
        "not_queued": not_queued,
        "workflow_total": workflow_total,
        "queued": queued,
        "processing": processing,
        "completed": completed,
        "escalated": escalated,
        "failed": failed,
        "specialist_escalated": specialist_escalated,
        "human_approved": human_approved,
        "customer_resolved": customer_resolved,
        "terminal_count": ai_completed_count,
        "progress_ratio": min(1.0, max(0.0, progress)),
    }


def format_ticket_preparation_banner(
    queue_status: str,
    review_status: str = "pending",
    attempts: int = 0,
    max_attempts: int = 3,
    last_error: str | None = None,
    escalation_reason: str | None = None,
    rag_status: str | None = None,
) -> tuple[str, str]:
    """
    Format the customer support dashboard status banner based on BOTH
    queue_status and review_status, without conflating approval with resolution
    or altering independent specialist escalation banners.

    Returns:
        Tuple of (severity_level, display_message) where severity_level is
        one of 'info', 'warning', 'success', or 'error'.
    """
    q = (queue_status or "not_queued").lower()
    r = (review_status or "pending").lower()

    if q == "queued":
        return (
            "info",
            f"⏳ **Queued**: Waiting for automatic response preparation (Attempts: {attempts}/{max_attempts}).",
        )
    if q == "processing":
        return (
            "warning",
            f"⚙️ **Processing**: Preparing response (Attempt: {attempts}/{max_attempts}).",
        )
    if q == "completed":
        if r == "approved":
            return ("success", "✅ **Approved**: Response approved by an agent.")
        if r == "rejected":
            return ("warning", "⚠️ **Rejected**: Response rejected by an agent.")
        return ("success", "✅ **Completed**: Response draft ready for agent review.")
    if q == "escalated":
        return (
            "warning",
            f"🚨 **Historical Escalated Ticket**: (Reason: {escalation_reason or rag_status}).",
        )
    if q == "failed":
        return (
            "error",
            f"❌ **Failed**: Response preparation failed (Attempts: {attempts}/{max_attempts}). Error: {last_error or 'Inference error'}",
        )
    return ("info", "ℹ️ **Historical Unqueued Ticket**")


def format_escalation_warning_banner(escalation_reason: str | None) -> str:
    """
    Format the specialist human escalation warning banner based on incident reason.
    Always clarifies that approving or sending a response does not clear the escalation flag.
    """
    reason_key = (escalation_reason or "").strip().lower()

    if reason_key == "security_incident":
        reason_display = "security_incident"
        resolution_clause = "Approving or sending a response does not resolve the underlying security incident"
    elif reason_key == "suspected_fraud":
        reason_display = "suspected_fraud"
        resolution_clause = "Approving or sending a response does not resolve the suspected fraudulent activity"
    elif reason_key == "critical_outage":
        reason_display = "critical_outage"
        resolution_clause = "Approving or sending a response does not resolve the underlying service disruption"
    else:
        reason_display = escalation_reason.strip() if isinstance(escalation_reason, str) and escalation_reason.strip() else "specialist_review"
        resolution_clause = "Approving or sending a response does not resolve the escalated issue"

    return (
        f"🚨 **Specialist Human Escalation Required**\n\n"
        f"- **Reason:** `{reason_display}`\n"
        f"- **Policy:** Mandatory specialist review required. {resolution_clause} and does not clear this escalation flag."
    )


def resolve_preserved_ticket_selection(
    option_ids: list[int],
    current_selection: int | None,
) -> int | None:
    """
    Preserve the currently selected ticket ID across dashboard refreshes when still present
    in available options; otherwise fall back cleanly to the first option or None.
    """
    if not option_ids:
        return None
    if current_selection in option_ids:
        return current_selection
    return option_ids[0]


def should_refresh_review_editor(
    cached_signature: Any,
    ai_draft: str | None,
    processing_completed_at: Any,
    has_existing_input: bool,
) -> tuple[bool, tuple[str | None, str | None]]:
    """
    Determine whether the Agent Review text editor should be re-initialized from the
    backend draft or keep existing unsaved agent edits in session state.

    - During normal auto-refresh ticks where neither ai_draft nor processing_completed_at
      has changed and the editor already has input, preserve the agent's unsaved edits.
    - On first initialization or when a genuinely new regenerated draft arrives
      (indicated by a changed draft string or processing_completed_at timestamp),
      re-initialize the editor with the new draft.
    """
    completed_str = str(processing_completed_at) if processing_completed_at is not None else None
    new_signature = (ai_draft, completed_str)

    if not has_existing_input or cached_signature != new_signature:
        return True, new_signature

    return False, new_signature
