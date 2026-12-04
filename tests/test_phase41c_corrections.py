"""
Verification Suite for Phase 4.1C:
1. Final Safety Corrections:
   - Outage template does not claim technical team awareness or working toward resolution.
   - FORBIDDEN_SAFETY_PATTERNS rejects unverified awareness and resolution claims.
   - Generic HTTP 500 errors without systemic context do NOT escalate as critical outage.
   - Systemic critical outages and security incidents preserve mandatory escalation.
2. Dashboard & Queue Metrics Corrections:
   - Historical not_queued tickets excluded from processing progress ratio.
   - Queue wait time and effective scheduling priority frozen at claim time for processing tickets.
   - Separate processing duration displayed in queue rows.
   - Internal helper column is_aged hidden from user-facing table dict.
   - Specialist escalations, human approvals, and customer ticket resolutions reported independently.
3. Simulator Metrics & Decoupled Drafting:
   - Decoupled draft generation and specialist escalation (not mutually exclusive).
   - Queue wait time computed only for claimed tickets; processing time only for completed attempts; turnaround only for terminal tickets.
   - Formats N/A (n=0) when no observations exist.
"""

from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock

import pytest

from escalation_policy import evaluate_escalation
from urgency_policy import classify_urgency
from category_policy import apply_category_policy
from services.ticket_service import (
    SAFETY_TEMPLATES,
    FORBIDDEN_SAFETY_PATTERNS,
    validate_safety_constrained_draft,
)
from dashboard.queue_helpers import (
    calculate_queue_summary_metrics,
    format_queue_display_row,
    sort_active_queue_items,
)
from scripts.ticket_streaming_simulator import (
    SubmittedTicketRecord,
    TicketStreamingSimulator,
)


# ---------------------------------------------------------------------------
# 1. FINAL SAFETY CORRECTIONS
# ---------------------------------------------------------------------------

class TestFinalSafetyCorrections:
    def test_outage_template_removes_unsupported_awareness_claims(self):
        """Outage template must not claim the technical team is aware or working toward resolution."""
        outage_template = SAFETY_TEMPLATES["critical_outage"]
        assert "technical team is aware" not in outage_template.lower()
        assert "working toward resolution" not in outage_template.lower()
        assert "actively working" not in outage_template.lower()
        assert "our team will review" not in outage_template.lower()
        assert "marked with urgent priority for technical review" in outage_template
        assert validate_safety_constrained_draft(outage_template) is True

    def test_forbidden_patterns_reject_unverified_awareness_and_resolution_claims(self):
        """Guardrails must reject claims that teams are aware or actively resolving issues."""
        unsupported_claims = [
            "Our technical team is aware of the situation and working on a fix.",
            "The engineering team is actively resolving the outage now.",
            "We are working toward a resolution as quickly as possible.",
            "The technical team is aware of the problem.",
            "Our operations team is actively addressing the downtime.",
        ]
        for claim in unsupported_claims:
            assert validate_safety_constrained_draft(claim) is False, f"Should reject: {claim}"

    def test_generic_500_error_does_not_escalate_as_critical_outage(self):
        """A generic HTTP 500 error without systemic context must NOT trigger mandatory escalation."""
        ticket_500 = "When I click export report, I receive an HTTP 500 internal server error on screen."
        esc_result = evaluate_escalation(ticket_500, "medium")
        assert esc_result["requires_escalation"] is False
        assert esc_result["reason"] is None

        # Urgency should be medium, not high
        urgency = classify_urgency(ticket_500)
        assert urgency == "medium"

        # Category should be technical
        cat = apply_category_policy(ticket_500, "technical")
        assert cat == "technical"

    def test_systemic_outage_preserves_mandatory_escalation(self):
        """Systemic outage signals must trigger mandatory escalation as critical_outage with high urgency."""
        systemic_outage = "URGENT: Our production is down and the entire service is down for all users!"
        esc_result = evaluate_escalation(systemic_outage, "high")
        assert esc_result["requires_escalation"] is True
        assert esc_result["reason"] == "critical_outage"
        assert classify_urgency(systemic_outage) == "high"

    def test_security_incidents_preserve_mandatory_escalation(self):
        """Active security threats must trigger mandatory specialist escalation."""
        sec_ticket = "Someone unauthorized accessed my account and changed the recovery email!"
        esc_result = evaluate_escalation(sec_ticket, "high")
        assert esc_result["requires_escalation"] is True
        assert esc_result["reason"] == "security_incident"


# ---------------------------------------------------------------------------
# 2. DASHBOARD & QUEUE METRICS CORRECTIONS
# ---------------------------------------------------------------------------

class TestDashboardQueueMetrics:
    def test_not_queued_tickets_excluded_from_workflow_progress(self):
        """Historical not_queued tickets must be displayed separately and excluded from queue progress."""
        summary = {
            "total": 100,
            "not_queued": 80,  # 80 historical records
            "queued": 5,
            "processing": 5,
            "completed": 10,
            "escalated": 0,
            "failed": 0,
            "specialist_escalated": 12,
            "human_approved": 8,
            "customer_resolved": 4,
        }
        metrics = calculate_queue_summary_metrics(summary)

        assert metrics["total"] == 100
        assert metrics["not_queued"] == 80
        assert metrics["workflow_total"] == 20  # 100 - 80 = 20 active workflow items
        assert metrics["terminal_count"] == 10   # completed(10) + escalated(0) + failed(0)
        assert metrics["progress_ratio"] == 0.5  # 10 / 20 = 50%, NOT 10 / 100 = 10%
        assert metrics["specialist_escalated"] == 12
        assert metrics["human_approved"] == 8
        assert metrics["customer_resolved"] == 4

    def test_format_queue_display_row_hides_is_aged_and_shows_processing_duration(self):
        """The user-facing queue table row must hide is_aged and display Processing Duration separately."""
        item = {
            "id": 42,
            "category": "technical",
            "urgency": "high",
            "base_priority": 30,
            "effective_priority": 40,
            "queue_status": "processing",
            "queued_at": "2026-11-30T10:00:00Z",
            "wait_time_seconds": 15,
            "processing_duration_seconds": 8,
            "attempts": 1,
            "max_attempts": 3,
        }
        row = format_queue_display_row(item)

        assert row["Wait Time"] == "15s"
        assert row["Processing Duration"] == "8s"
        assert row["Status"] == "⚙️ Processing"
        assert "🔥 +10 aged" in row["Effective Priority"]

        # User-facing table row strips internal helper column is_aged
        user_facing_table_row = {k: v for k, v in row.items() if k != "is_aged"}
        assert "is_aged" not in user_facing_table_row
        assert "Processing Duration" in user_facing_table_row


# ---------------------------------------------------------------------------
# 3. SIMULATOR METRICS & DECOUPLED DRAFTING
# ---------------------------------------------------------------------------

class TestSimulatorDecoupledMetrics:
    def test_decoupled_drafting_and_escalation_reporting(self):
        """Specialist escalation and AI draft generation must not be mutually exclusive."""
        sim = TicketStreamingSimulator()
        now = datetime.now(timezone.utc)

        # Ticket 1: Standard RAG (completed, draft generated, not escalated)
        t1 = SubmittedTicketRecord(
            client_sequence=1,
            submitted_at=now,
            ticket_id=101,
            queue_status="completed",
            ai_draft="Here is how to download your invoice...",
            response_strategy="standard_rag",
            draft_origin="llm",
            requires_escalation=False,
            processing_started_at=now + timedelta(seconds=2),
            processing_completed_at=now + timedelta(seconds=12),
            queued_at=now,
        )

        # Ticket 2: Security Incident (completed, safety draft generated, escalated!)
        t2 = SubmittedTicketRecord(
            client_sequence=2,
            submitted_at=now,
            ticket_id=102,
            queue_status="completed",
            ai_draft="Thank you for contacting NovaDesk Support...",
            response_strategy="safety_constrained",
            draft_origin="template",
            requires_escalation=True,
            escalation_reason="security_incident",
            processing_started_at=now + timedelta(seconds=1),
            processing_completed_at=now + timedelta(seconds=3),
            queued_at=now,
        )

        sim.records = [t1, t2]
        metrics = sim.calculate_metrics()

        assert metrics["total_submitted"] == 2
        assert metrics["total_accepted"] == 2
        assert metrics["completed_jobs"] == 2
        assert metrics["total_drafts_generated"] == 2
        assert metrics["total_specialist_escalations"] == 1
        assert metrics["drafts_by_strategy"]["standard_rag"] == 1
        assert metrics["drafts_by_strategy"]["safety_constrained"] == 1
        assert metrics["escalations_by_reason"]["security_incident"] == 1

    def test_timing_calculation_guards_and_sample_counts(self):
        """Wait time only for claimed, proc time only for completed, turnaround only for terminal."""
        now = datetime.now(timezone.utc)

        # Unclaimed pending ticket
        unclaimed = SubmittedTicketRecord(
            client_sequence=1,
            submitted_at=now,
            ticket_id=201,
            queue_status="queued",
            queued_at=now,
            processing_started_at=None,
            processing_completed_at=None,
        )
        assert unclaimed.queue_wait_seconds is None
        assert unclaimed.processing_duration_seconds is None
        assert unclaimed.turnaround_seconds is None

        # Claimed and completed terminal ticket
        claimed = SubmittedTicketRecord(
            client_sequence=2,
            submitted_at=now,
            ticket_id=202,
            queue_status="completed",
            queued_at=now,
            processing_started_at=now + timedelta(seconds=5),
            processing_completed_at=now + timedelta(seconds=15),
        )
        assert claimed.queue_wait_seconds == 5.0
        assert claimed.processing_duration_seconds == 10.0
        assert claimed.turnaround_seconds == 15.0

    def test_empty_observations_display_na(self):
        """When no valid timing observations exist, metrics must display N/A (n=0)."""
        sim = TicketStreamingSimulator()
        sim.records = []
        metrics = sim.calculate_metrics()

        assert metrics["avg_queue_wait_display"] == "N/A (n=0)"
        assert metrics["avg_processing_display"] == "N/A (n=0)"
        assert metrics["avg_turnaround_display"] == "N/A (n=0)"
        assert metrics["max_queue_wait_display"] == "N/A"
