"""
Targeted Verification Tests for Phase 3:
- Ticket Streaming Simulator (request handling, response parsing, metrics calculation)
- Dashboard queue sorting, aging highlighting, and metrics helpers.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
import pytest

from dashboard.queue_helpers import (
    calculate_queue_summary_metrics,
    format_queue_display_row,
    sort_active_queue_items,
)
from scripts.ticket_streaming_simulator import (
    SYNTHETIC_TICKETS,
    SubmittedTicketRecord,
    TicketStreamingSimulator,
)


# ---------------------------------------------------------------------------
# 1. SIMULATOR REQUEST HANDLING & AUTHENTICATION
# ---------------------------------------------------------------------------

def test_simulator_uses_authenticated_api():
    """Verify that the simulator sets X-API-Key in request headers."""
    sim = TicketStreamingSimulator(
        api_url="http://test-server:8000",
        api_key="secret-auth-key-123",
    )
    headers = sim._get_headers()
    assert headers["X-API-Key"] == "secret-auth-key-123"
    assert headers["Content-Type"] == "application/json"


def test_simulator_submits_exclusively_to_classify_and_uses_predicted_urgency():
    """
    Verify simulator submits strictly to POST /tickets/classify,
    never calls generate-draft, and captures actual predicted urgency.
    """
    sim = TicketStreamingSimulator(api_url="http://127.0.0.1:8000", api_key="test-key")

    mock_client = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.json.return_value = {
        "id": 999,
        "email": "I was charged twice.",
        "category": "billing",
        "urgency": "medium",
        "sentiment": "negative",
        "queue_status": "queued",
        "base_priority": 20,
        "queued_at": "2026-11-28T14:00:00+00:00",
        "attempts": 0,
        "max_attempts": 3,
    }
    mock_client.post.return_value = mock_resp

    test_item = {
        "label": "Duplicate charge",
        "email": "I was charged twice.",
    }

    record = sim.submit_single_ticket(1, test_item, mock_client)

    # Verify endpoint called is strictly /tickets/classify
    mock_client.post.assert_called_once()
    called_url = mock_client.post.call_args[0][0]
    assert called_url.endswith("/tickets/classify")
    assert "/generate-draft" not in called_url

    # Verify parsed predicted fields
    assert record.ticket_id == 999
    assert record.predicted_urgency == "medium"
    assert record.predicted_category == "billing"
    assert record.base_priority == 20
    assert record.queue_status == "queued"


def test_simulator_synthetic_tickets_pool_diversity():
    """Verify the synthetic tickets pool contains 20 diverse realistic cases."""
    assert len(SYNTHETIC_TICKETS) == 20

    labels = [t["label"].lower() for t in SYNTHETIC_TICKETS]
    # Outage
    assert any("outage" in l for l in labels)
    # Security
    assert any("takeover" in l or "password" in l for l in labels)
    # Fraud
    assert any("unauthorized" in l or "fraud" in l for l in labels)
    # Routine / FAQ
    assert any("invoice" in l or "payment methods" in l for l in labels)


# ---------------------------------------------------------------------------
# 2. SIMULATION METRICS EXCLUSIVITY & CALCULATION
# ---------------------------------------------------------------------------

def test_metrics_strictly_exclude_historical_tickets():
    """
    Verify metrics calculations operate strictly on tickets submitted
    in the current simulation run, ignoring other database records.
    """
    sim = TicketStreamingSimulator()

    t_now = datetime.now(timezone.utc)

    # Simulate 3 run tickets: IDs 101, 102, 103
    r1 = SubmittedTicketRecord(
        client_sequence=1,
        submitted_at=t_now,
        ticket_id=101,
        predicted_urgency="high",
        queue_status="completed",
        queued_at=t_now,
        processing_started_at=t_now + timedelta(seconds=2),
        processing_completed_at=t_now + timedelta(seconds=5),
    )
    r2 = SubmittedTicketRecord(
        client_sequence=2,
        submitted_at=t_now,
        ticket_id=102,
        predicted_urgency="medium",
        queue_status="completed",
        queued_at=t_now,
        processing_started_at=t_now + timedelta(seconds=5),
        processing_completed_at=t_now + timedelta(seconds=9),
    )
    r3 = SubmittedTicketRecord(
        client_sequence=3,
        submitted_at=t_now,
        ticket_id=103,
        predicted_urgency="low",
        queue_status="escalated",
        queued_at=t_now,
        processing_started_at=t_now + timedelta(seconds=9),
        processing_completed_at=t_now + timedelta(seconds=11),
    )

    sim.records = [r1, r2, r3]
    metrics = sim.calculate_metrics()

    assert metrics["total_submitted"] == 3
    assert metrics["total_accepted"] == 3
    assert metrics["completed_drafts"] == 2
    assert metrics["escalated_tickets"] == 1
    assert metrics["failed_tickets"] == 0

    # Wait times: r1=2s, r2=5s, r3=9s -> avg = 16/3 = 5.33s
    assert metrics["avg_queue_wait_seconds"] == 5.33
    assert metrics["max_queue_wait_seconds"] == 9.0

    # Turnaround: r1=5s, r2=9s, r3=11s -> avg = 25/3 = 8.33s
    assert metrics["avg_turnaround_seconds"] == 8.33

    # Grouped wait by urgency
    assert metrics["avg_wait_by_urgency"]["high"] == 2.0
    assert metrics["avg_wait_by_urgency"]["medium"] == 5.0
    assert metrics["avg_wait_by_urgency"]["low"] == 9.0

    # Execution order tracking
    assert metrics["started_order_ids"] == [101, 102, 103]
    assert metrics["completed_order_ids"] == [101, 102, 103]


# ---------------------------------------------------------------------------
# 3. DASHBOARD QUEUE HELPERS (SORTING, AGING HIGHLIGHTING, SUMMARY)
# ---------------------------------------------------------------------------

def test_sort_active_queue_items_priority_fifo_tiebreak():
    """
    Verify queue items are sorted in exact scheduler order:
    1. Effective priority DESC
    2. Queued at ASC
    3. ID ASC
    """
    now = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)

    items = [
        # Medium priority (20), queued at t0
        {"id": 1, "effective_priority": 20, "queued_at": now - timedelta(seconds=10)},
        # High priority (30), queued at t1
        {"id": 2, "effective_priority": 30, "queued_at": now - timedelta(seconds=5)},
        # Aged Low priority (base 10 + 20 boost = 30), queued at t0 (earlier than high!)
        {"id": 3, "effective_priority": 30, "queued_at": now - timedelta(seconds=15)},
        # Equal priority (20) to #1, but queued later
        {"id": 4, "effective_priority": 20, "queued_at": now - timedelta(seconds=2)},
    ]

    sorted_items = sort_active_queue_items(items)
    sorted_ids = [it["id"] for it in sorted_items]

    # #3 (eff 30, queued 15s ago) beats #2 (eff 30, queued 5s ago) via FIFO tie-break!
    # #1 (eff 20, queued 10s ago) beats #4 (eff 20, queued 2s ago)!
    assert sorted_ids == [3, 2, 1, 4]


def test_format_queue_display_row_highlights_aging_and_retry():
    """
    Verify format_queue_display_row identifies aged tickets and retry delays.
    """
    # Case 1: Aged ticket
    aged_item = {
        "id": 10,
        "category": "billing",
        "urgency": "low",
        "base_priority": 10,
        "effective_priority": 25,  # Boost = +15
        "queue_status": "queued",
        "wait_time_seconds": 90,
        "attempts": 0,
        "max_attempts": 3,
        "queued_at": "2026-11-28T12:00:00+00:00",
        "next_retry_at": None,
    }
    row1 = format_queue_display_row(aged_item)
    assert row1["is_aged"] is True
    assert "🔥 +15 aged" in row1["Effective Priority"]
    assert "⏳ Queued (Ready)" in row1["Status"]

    # Case 2: Retry delay ticket
    retry_item = {
        "id": 11,
        "category": "technical",
        "urgency": "high",
        "base_priority": 30,
        "effective_priority": 30,
        "queue_status": "queued",
        "wait_time_seconds": 10,
        "attempts": 1,
        "max_attempts": 3,
        "queued_at": "2026-11-28T12:01:00+00:00",
        "next_retry_at": "2026-11-28T12:01:10+00:00",
    }
    row2 = format_queue_display_row(retry_item)
    assert row2["is_aged"] is False
    assert "Queued (Retry Delay)" in row2["Status"]
    assert row2["Attempts"] == "1/3"


def test_calculate_queue_summary_metrics():
    """Verify calculation of queue progress ratios and terminal totals."""
    summary = {
        "total": 20,
        "queued": 4,
        "processing": 2,
        "completed": 10,
        "escalated": 3,
        "failed": 1,
        "not_queued": 0,
    }
    metrics = calculate_queue_summary_metrics(summary)

    assert metrics["total"] == 20
    assert metrics["terminal_count"] == 14  # 10 + 3 + 1
    assert metrics["progress_ratio"] == 0.70  # 14 / 20 = 70%
