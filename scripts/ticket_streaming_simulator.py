"""
Ticket Streaming Simulator for Smart Customer Support Ticket Triage.

Simulates customer support traffic across three execution modes:
- Burst Mode: Concurrent submission of approximately 20 synthetic tickets to demonstrate
  queue accumulation and non-preemptive priority scheduling.
- Stream Mode: Continuous arrival of customer tickets at configurable intervals.
- Aging Mode: Demonstration of discrete waiting-time priority aging (low priority tickets
  aging over time to compete with newly arrived higher priority tickets).

Submits tickets exclusively via POST /tickets/classify and polls authenticated
monitoring endpoints to measure turnaround, wait times, and throughput.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import sys
import time
from typing import Any

from dotenv import load_dotenv
import httpx

load_dotenv()


# ---------------------------------------------------------------------------
# REALISTIC GROUNDABLE SYNTHETIC TICKETS (20 CASES ACROSS KEY DISTRIBUTIONS)
# ---------------------------------------------------------------------------

SYNTHETIC_TICKETS = [
    # --- Routine Low-Urgency Inquiries (FAQ Groundable) ---
    {
        "label": "Invoice download",
        "email": "Hi team, could you please point me to where I can download my monthly subscription invoice for my accounting records?",
        "expected_domain": "billing",
    },
    {
        "label": "Supported payment methods",
        "email": "Hello, which payment methods does NovaDesk accept? Can I use a corporate debit card?",
        "expected_domain": "billing",
    },
    {
        "label": "Subscription plans overview",
        "email": "Hi, what subscription plans are available for individual users and what are the main feature differences?",
        "expected_domain": "product",
    },
    {
        "label": "Display name change",
        "email": "How can I update my profile display name and avatar in account settings?",
        "expected_domain": "account",
    },

    # --- Medium-Urgency Billing & Technical Issues ---
    {
        "label": "Duplicate charge",
        "email": "I noticed two identical charges of $49 on my credit card statement for my renewal this morning. Please investigate the duplicate charge.",
        "expected_domain": "billing",
    },
    {
        "label": "Payment renewal failure",
        "email": "My annual subscription renewal failed today even though my credit card has sufficient funds and is active. Can you assist?",
        "expected_domain": "billing",
    },
    {
        "label": "Export report 500 error",
        "email": "Whenever I try to export my monthly analytics report to CSV, the dashboard returns an unexpected 500 error.",
        "expected_domain": "technical",
    },
    {
        "label": "Password reset email delay",
        "email": "I requested a password reset link 20 minutes ago but have not received the reset email in my corporate inbox.",
        "expected_domain": "account",
    },
    {
        "label": "Slack webhook integration",
        "email": "Our Slack alert notifications stopped working after rotating our webhook integration token yesterday.",
        "expected_domain": "technical",
    },
    {
        "label": "Cancel renewal confirmation",
        "email": "I followed the steps to cancel my upcoming renewal, but want to confirm that I retain access until the end of the billing period.",
        "expected_domain": "billing",
    },
    {
        "label": "Two-factor authenticator setup",
        "email": "I purchased a new smartphone and need instructions on transferring my 2FA authenticator app without getting locked out.",
        "expected_domain": "account",
    },

    # --- High-Urgency Outages (Mandatory Escalation) ---
    {
        "label": "Critical production outage",
        "email": "URGENT: Our entire service is down and production is down for our entire team. No users can access the application.",
        "expected_domain": "technical",
    },
    {
        "label": "Critical service unavailable",
        "email": "Critical service is unavailable for all users across our Europe region. Essential work has stopped completely.",
        "expected_domain": "technical",
    },

    # --- Active Security Incidents (Mandatory Escalation) ---
    {
        "label": "Unauthorized password change",
        "email": "CRITICAL: Someone accessed my account without permission and changed my registered recovery email and password.",
        "expected_domain": "account",
    },
    {
        "label": "Account takeover detected",
        "email": "EMERGENCY: Account takeover detected. An unknown user logged into our administrator console from an unrecognized location.",
        "expected_domain": "account",
    },

    # --- Suspected Fraud (Mandatory Escalation) ---
    {
        "label": "Unauthorized card transactions",
        "email": "Fraud alert: Detected unauthorized transactions on my company credit card. Please freeze my account immediately.",
        "expected_domain": "billing",
    },
    {
        "label": "Unrecognized charge activity",
        "email": "Someone used my card without permission for an unauthorized payment of $299 on your platform.",
        "expected_domain": "billing",
    },

    # --- Unsupported Inquiries (Insufficient Evidence Escalation) ---
    {
        "label": "Custom on-premise hardware",
        "email": "Do you offer on-premise bare-metal deployment appliances with custom kernel drivers for air-gapped data centers?",
        "expected_domain": "other",
    },
    {
        "label": "International maritime shipping",
        "email": "Can you ship physical biometric hardware authentication dongles to offshore oil rigs in international maritime waters?",
        "expected_domain": "other",
    },
    {
        "label": "Cryptocurrency wallet integration",
        "email": "Does NovaDesk support direct smart-contract settlement via decentralized liquidity pools on Polygon zkEVM?",
        "expected_domain": "other",
    },
]


# ---------------------------------------------------------------------------
# SIMULATION METRICS TRACKING DATASTRUCTURE
# ---------------------------------------------------------------------------

@dataclass
class SubmittedTicketRecord:
    client_sequence: int
    submitted_at: datetime
    ticket_id: int | None = None
    email_preview: str = ""
    label: str = ""
    predicted_category: str | None = None
    predicted_urgency: str | None = None
    sentiment: str | None = None
    base_priority: int | None = None
    queue_status: str = "queued"
    effective_priority: int | None = None
    queued_at: datetime | None = None
    processing_started_at: datetime | None = None
    processing_completed_at: datetime | None = None
    rag_status: str | None = None
    ai_draft: str | None = None
    requires_escalation: bool = False
    escalation_reason: str | None = None
    response_strategy: str | None = None
    draft_origin: str | None = None
    review_status: str = "pending"
    lifecycle_status: str = "new"
    attempts: int = 0
    http_error: str | None = None
    uncertain_submission: bool = False

    @property
    def queue_wait_seconds(self) -> float | None:
        """Seconds spent waiting in queue before processing started (only for claimed tickets)."""
        if not self.queued_at or not self.processing_started_at:
            return None
        return max(0.0, (self.processing_started_at - self.queued_at).total_seconds())

    @property
    def processing_duration_seconds(self) -> float | None:
        """Seconds spent in active processing (only for completed processing attempts)."""
        if not self.processing_started_at or not self.processing_completed_at:
            return None
        return max(0.0, (self.processing_completed_at - self.processing_started_at).total_seconds())

    @property
    def turnaround_seconds(self) -> float | None:
        """Total turnaround seconds from queued to completed (only for terminal tickets)."""
        if self.queue_status not in ("completed", "escalated", "failed"):
            return None
        if not self.queued_at or not self.processing_completed_at:
            return None
        return max(0.0, (self.processing_completed_at - self.queued_at).total_seconds())


# ---------------------------------------------------------------------------
# TICKET STREAMING SIMULATOR
# ---------------------------------------------------------------------------

class TicketStreamingSimulator:
    """
    Client orchestrating realistic ticket submission and monitoring.
    """

    def __init__(
        self,
        api_url: str | None = None,
        api_key: str | None = None,
        poll_interval: float = 1.0,
        timeout: float = 120.0,
    ):
        self.api_url = (api_url or os.getenv("API_URL", "http://127.0.0.1:8000")).rstrip("/")
        self.api_key = api_key or os.getenv("API_KEY", "test_local_dev_key")
        self.poll_interval = poll_interval
        self.timeout = timeout
        self.records: list[SubmittedTicketRecord] = []
        self.run_id = f"sim-{int(time.time())}"

    def _get_headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def submit_single_ticket(
        self,
        sequence: int,
        item: dict[str, Any],
        client: httpx.Client,
        max_retries: int = 1,
    ) -> SubmittedTicketRecord:
        """
        Submit a single ticket through POST /tickets/classify.
        Uses idempotency key and safe retry logic.
        Extracts actual predicted classification and queue fields.
        """
        now = datetime.now(timezone.utc)
        record = SubmittedTicketRecord(
            client_sequence=sequence,
            submitted_at=now,
            email_preview=item["email"][:60] + "...",
            label=item.get("label", f"Ticket-{sequence}"),
        )

        idempotency_key = f"{self.run_id}-{sequence:04d}"

        for attempt in range(max_retries + 1):
            try:
                resp = client.post(
                    f"{self.api_url}/tickets/classify",
                    headers=self._get_headers(idempotency_key=idempotency_key),
                    json={
                        "email": item["email"],
                        "idempotency_key": idempotency_key,
                    },
                    timeout=15.0,
                )
                if resp.status_code in (200, 201):
                    data = resp.json()
                    record.ticket_id = data.get("id")
                    record.predicted_category = data.get("category")
                    record.predicted_urgency = data.get("urgency")
                    record.sentiment = data.get("sentiment")
                    record.base_priority = data.get("base_priority")
                    record.queue_status = data.get("queue_status", "queued")
                    record.attempts = data.get("attempts", 0)

                    q_at = data.get("queued_at")
                    if q_at:
                        record.queued_at = datetime.fromisoformat(q_at.replace("Z", "+00:00"))
                    else:
                        record.queued_at = now
                    record.http_error = None
                    record.uncertain_submission = False
                    break
                else:
                    record.http_error = f"HTTP {resp.status_code}: {resp.text}"
                    record.uncertain_submission = False
                    # Do not retry 4xx errors
                    if 400 <= resp.status_code < 500:
                        break

            except Exception as exc:
                record.http_error = f"Connection error: {str(exc)}"
                record.uncertain_submission = True
                if attempt < max_retries:
                    time.sleep(0.5 * (attempt + 1))

        return record

    def run_burst_mode(
        self,
        count: int = 20,
        concurrency: int = 5,
    ) -> None:
        """
        Submit tickets concurrently to demonstrate queue accumulation
        and priority scheduling.
        """
        tickets_to_submit = (SYNTHETIC_TICKETS * ((count // len(SYNTHETIC_TICKETS)) + 1))[:count]
        print(f"\n[BURST MODE] Submitting {len(tickets_to_submit)} tickets with concurrency={concurrency}...")

        with httpx.Client() as client:
            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                futures = {
                    executor.submit(self.submit_single_ticket, idx + 1, item, client): idx
                    for idx, item in enumerate(tickets_to_submit)
                }
                for fut in as_completed(futures):
                    rec = fut.result()
                    self.records.append(rec)
                    if rec.ticket_id:
                        print(
                            f"  -> Accepted Ticket #{rec.ticket_id:03d} | Urgency: {rec.predicted_urgency:<6} | "
                            f"Priority: {rec.base_priority} | Label: {rec.label}"
                        )
                    else:
                        print(f"  -> FAILED: {rec.label} ({rec.http_error})")

        # Sort submitted records by client sequence
        self.records.sort(key=lambda r: r.client_sequence)

    def run_stream_mode(
        self,
        count: int = 20,
        interval_seconds: float = 1.0,
    ) -> None:
        """
        Submit tickets with a steady interval to simulate streaming customer arrivals.
        """
        tickets_to_submit = (SYNTHETIC_TICKETS * ((count // len(SYNTHETIC_TICKETS)) + 1))[:count]
        print(f"\n[STREAM MODE] Submitting {len(tickets_to_submit)} tickets at {interval_seconds}s intervals...")

        with httpx.Client() as client:
            for idx, item in enumerate(tickets_to_submit):
                rec = self.submit_single_ticket(idx + 1, item, client)
                self.records.append(rec)
                if rec.ticket_id:
                    print(
                        f"  [{rec.submitted_at.strftime('%H:%M:%S')}] Ticket #{rec.ticket_id:03d} | "
                        f"Urgency: {rec.predicted_urgency:<6} | Priority: {rec.base_priority} | {rec.label}"
                    )
                else:
                    print(f"  [{rec.submitted_at.strftime('%H:%M:%S')}] FAILED: {rec.label} ({rec.http_error})")

                if idx < len(tickets_to_submit) - 1:
                    time.sleep(interval_seconds)

    def run_aging_mode(self) -> None:
        """
        Aging Demonstration:
        1. Submits 5 Low-Urgency tickets (Base Priority = 10).
        2. Pauses or measures aging threshold.
        3. Submits High/Medium-Urgency tickets.
        4. Demonstrates effective priority increase:
           Effective = Base + floor(Wait / 30) * 5.
        """
        print("\n[AGING MODE] Submitting low-priority workload to demonstrate priority aging...")
        low_items = [t for t in SYNTHETIC_TICKETS if "low" in t.get("expected_domain", "") or "download" in t["label"] or "plans" in t["label"] or "name" in t["label"]][:4]
        high_items = [t for t in SYNTHETIC_TICKETS if "outage" in t["label"] or "takeover" in t["label"]][:2]

        with httpx.Client() as client:
            print("Step 1: Submitting 4 initial tickets...")
            for idx, item in enumerate(low_items):
                rec = self.submit_single_ticket(idx + 1, item, client)
                self.records.append(rec)
                print(f"  -> Queued Ticket #{rec.ticket_id} (Base Priority: {rec.base_priority})")

            print("\nStep 2: Checking queue aging rate. Waiting 30s to allow discrete aging boost (+5 points)...")
            print("  (Note: If worker is running, tickets may be processed immediately.)")
            time.sleep(5.0)

            print("\nStep 3: Submitting high-priority tickets...")
            for idx, item in enumerate(high_items):
                rec = self.submit_single_ticket(len(low_items) + idx + 1, item, client)
                self.records.append(rec)
                print(f"  -> Queued High-Priority Ticket #{rec.ticket_id} (Base Priority: {rec.base_priority})")

    def poll_and_monitor(self) -> None:
        """
        Poll authenticated endpoints until all tickets in the simulation run
        have reached terminal status or timeout is exceeded.
        """
        tracked_ids = [r.ticket_id for r in self.records if r.ticket_id is not None]
        if not tracked_ids:
            print("\nNo tickets successfully queued. Aborting monitoring.")
            return

        print(f"\n[MONITORING] Tracking {len(tracked_ids)} tickets until terminal state (timeout={self.timeout}s)...")
        start_time = time.time()
        terminal_statuses = {"completed", "escalated", "failed"}

        with httpx.Client() as client:
            while time.time() - start_time < self.timeout:
                pending_count = 0

                for rec in self.records:
                    if not rec.ticket_id or rec.queue_status in terminal_statuses:
                        continue

                    try:
                        resp = client.get(
                            f"{self.api_url}/tickets/{rec.ticket_id}",
                            headers=self._get_headers(),
                            timeout=5.0,
                        )
                        if resp.status_code == 200:
                            t_data = resp.json()
                            rec.queue_status = t_data.get("queue_status", rec.queue_status)
                            rec.rag_status = t_data.get("rag_status")
                            rec.ai_draft = t_data.get("ai_draft")
                            rec.requires_escalation = t_data.get("requires_escalation", False)
                            rec.escalation_reason = t_data.get("escalation_reason")
                            rec.response_strategy = t_data.get("response_strategy")
                            rec.draft_origin = t_data.get("draft_origin")
                            rec.review_status = t_data.get("review_status", "pending")
                            rec.lifecycle_status = t_data.get("status", "new")
                            rec.attempts = t_data.get("attempts", rec.attempts)

                            st_time = t_data.get("processing_started_at")
                            if st_time:
                                rec.processing_started_at = datetime.fromisoformat(st_time.replace("Z", "+00:00"))

                            cp_time = t_data.get("processing_completed_at")
                            if cp_time:
                                rec.processing_completed_at = datetime.fromisoformat(cp_time.replace("Z", "+00:00"))

                            if rec.queue_status not in terminal_statuses:
                                pending_count += 1
                        else:
                            pending_count += 1
                    except Exception:
                        pending_count += 1

                elapsed = int(time.time() - start_time)
                done_count = len(tracked_ids) - pending_count
                sys.stdout.write(f"\r  Progress: {done_count}/{len(tracked_ids)} completed [{elapsed}s elapsed]   ")
                sys.stdout.flush()

                if pending_count == 0:
                    break

                time.sleep(self.poll_interval)

        print("\nMonitoring finished.")

    def calculate_metrics(self) -> dict[str, Any]:
        """
        Calculate metrics strictly for the tickets belonging to the current run.
        Decouples draft generation from specialist escalation.
        Calculates wait time only for claimed tickets, processing time only for
        completed attempts, and turnaround time only for terminal tickets.
        """
        total_submitted = len(self.records)
        valid_records = [r for r in self.records if r.ticket_id is not None]
        total_accepted = len(valid_records)

        submission_errors = len([r for r in self.records if r.ticket_id is None and not r.uncertain_submission])
        uncertain_submissions = len([r for r in self.records if r.ticket_id is None and r.uncertain_submission])

        completed_jobs = len([r for r in valid_records if r.queue_status == "completed"])
        failed_jobs = len([r for r in valid_records if r.queue_status == "failed"])
        pending_jobs = len([r for r in valid_records if r.queue_status in ("queued", "processing")])

        # Decoupled drafts and escalation metrics
        drafts_generated = [r for r in valid_records if r.ai_draft is not None]
        drafts_by_strategy: dict[str, int] = {}
        drafts_by_origin: dict[str, int] = {}
        for r in drafts_generated:
            strat = r.response_strategy or "unknown"
            orig = r.draft_origin or "unknown"
            drafts_by_strategy[strat] = drafts_by_strategy.get(strat, 0) + 1
            drafts_by_origin[orig] = drafts_by_origin.get(orig, 0) + 1

        escalated_records = [r for r in valid_records if r.requires_escalation]
        escalations_by_reason: dict[str, int] = {}
        for r in escalated_records:
            reas = r.escalation_reason or "unspecified"
            escalations_by_reason[reas] = escalations_by_reason.get(reas, 0) + 1

        # Human review status breakdown
        review_status_counts: dict[str, int] = {"pending": 0, "approved": 0, "rejected": 0}
        for r in valid_records:
            st_val = r.review_status or "pending"
            review_status_counts[st_val] = review_status_counts.get(st_val, 0) + 1

        # Helper for sample-counted formatting
        def fmt_stat(values: list[float], unit: str = "s") -> str:
            if not values:
                return "N/A (n=0)"
            avg = sum(values) / len(values)
            return f"{avg:.2f}{unit} (n={len(values)})"

        # Wait times (only for claimed tickets)
        wait_times = [r.queue_wait_seconds for r in valid_records if r.queue_wait_seconds is not None]
        max_wait_str = f"{max(wait_times):.2f}s" if wait_times else "N/A"

        # Processing times (only for completed processing attempts)
        proc_times = [r.processing_duration_seconds for r in valid_records if r.processing_duration_seconds is not None]

        # Turnaround times (only for terminal tickets)
        turnaround_times = [r.turnaround_seconds for r in valid_records if r.turnaround_seconds is not None]

        # Waiting time grouped by original urgency (only claimed tickets)
        wait_by_urgency: dict[str, list[float]] = {"high": [], "medium": [], "low": []}
        for r in valid_records:
            if r.queue_wait_seconds is not None and r.predicted_urgency:
                u = r.predicted_urgency.lower()
                if u in wait_by_urgency:
                    wait_by_urgency[u].append(r.queue_wait_seconds)

        # Actual processing order based on recorded timestamps
        started_order = sorted(
            [r for r in valid_records if r.processing_started_at],
            key=lambda r: r.processing_started_at,
        )
        completed_order = sorted(
            [r for r in valid_records if r.processing_completed_at],
            key=lambda r: r.processing_completed_at,
        )

        first_sub = min([r.submitted_at for r in valid_records]) if valid_records else datetime.now(timezone.utc)
        last_comp = max([r.processing_completed_at for r in valid_records if r.processing_completed_at], default=first_sub)
        total_time = max(0.1, (last_comp - first_sub).total_seconds())
        throughput = (completed_jobs + len([r for r in valid_records if r.queue_status == "escalated"])) / total_time

        # Numeric averages for backwards compatibility with existing assertions
        avg_wait_num = round(sum(wait_times) / len(wait_times), 2) if wait_times else 0.0
        max_wait_num = round(max(wait_times), 2) if wait_times else 0.0
        avg_proc_num = round(sum(proc_times) / len(proc_times), 2) if proc_times else 0.0
        avg_turnaround_num = round(sum(turnaround_times) / len(turnaround_times), 2) if turnaround_times else 0.0
        avg_wait_by_urgency_num = {
            k: (round(sum(v) / len(v), 2) if v else 0.0)
            for k, v in wait_by_urgency.items()
        }

        return {
            "total_submitted": total_submitted,
            "total_accepted": total_accepted,
            "submission_errors": submission_errors,
            "uncertain_submissions": uncertain_submissions,
            "completed_jobs": completed_jobs,
            "failed_jobs": failed_jobs,
            "pending_jobs": pending_jobs,
            "total_drafts_generated": len(drafts_generated),
            "drafts_by_strategy": drafts_by_strategy,
            "drafts_by_origin": drafts_by_origin,
            "total_specialist_escalations": len(escalated_records),
            "escalations_by_reason": escalations_by_reason,
            "review_status_counts": review_status_counts,
            "avg_queue_wait_display": fmt_stat(wait_times),
            "max_queue_wait_display": max_wait_str,
            "avg_processing_display": fmt_stat(proc_times),
            "avg_turnaround_display": fmt_stat(turnaround_times),
            "avg_wait_by_urgency_display": {k: fmt_stat(v) for k, v in wait_by_urgency.items()},
            # Backward-compatible metric keys
            "completed_drafts": completed_jobs,
            "escalated_tickets": len([r for r in valid_records if r.queue_status == "escalated"]),
            "failed_tickets": failed_jobs,
            "pending_tickets": pending_jobs,
            "avg_queue_wait_seconds": avg_wait_num,
            "max_queue_wait_seconds": max_wait_num,
            "avg_processing_seconds": avg_proc_num,
            "avg_turnaround_seconds": avg_turnaround_num,
            "avg_wait_by_urgency": avg_wait_by_urgency_num,
            "throughput_tps": round(throughput, 2),
            "started_order_ids": [r.ticket_id for r in started_order],
            "completed_order_ids": [r.ticket_id for r in completed_order],
        }

    def print_summary(self) -> None:
        """Print readable metrics summary table reflecting decoupled drafting and escalation."""
        m = self.calculate_metrics()

        print("\n" + "=" * 80)
        print("SIMULATION RUN RESULTS & METRICS SUMMARY (PHASE 4.1C DECOUPLED)")
        print("=" * 80)
        print(f"Submitted Requests:         {m['total_submitted']}")
        print(f"Accepted Tickets:           {m['total_accepted']}")
        print(f"Submission Errors:          {m['submission_errors']}")
        print(f"Uncertain Submissions:      {m['uncertain_submissions']}")
        print("-" * 80)
        print(f"Completed Processing Jobs:  {m['completed_jobs']}")
        print(f"Failed Processing Jobs:     {m['failed_jobs']}")
        print(f"Pending at Timeout:         {m['pending_jobs']}")
        print("-" * 80)
        print(f"Generated AI Drafts:        {m['total_drafts_generated']}")
        for strat, count in m["drafts_by_strategy"].items():
            print(f"  - Strategy `{strat}`: {count}")
        for orig, count in m["drafts_by_origin"].items():
            print(f"  - Origin `{orig}`:   {count}")
        print("-" * 80)
        print(f"Specialist Escalations:     {m['total_specialist_escalations']}")
        for reas, count in m["escalations_by_reason"].items():
            print(f"  - Reason `{reas}`: {count}")
        print("-" * 80)
        print("Human Review Status:")
        for r_st, count in m["review_status_counts"].items():
            print(f"  - {r_st.capitalize()}: {count}")
        print("-" * 80)
        print(f"Queue Waiting Time:         {m['avg_queue_wait_display']} (Max: {m['max_queue_wait_display']})")
        print(f"Active Processing Duration: {m['avg_processing_display']}")
        print(f"Overall Turnaround Time:    {m['avg_turnaround_display']}")
        print(f"Measured Throughput:        {m['throughput_tps']} jobs/sec")
        print("-" * 80)
        print("Queue Waiting Time by Predicted Urgency (Claimed Tickets Only):")
        for urg, val_str in m["avg_wait_by_urgency_display"].items():
            print(f"  - {urg.upper():<7}: {val_str}")
        print("-" * 80)
        print("Observed Execution Order:")
        print(f"  - Submission Sequence:    {[r.ticket_id for r in self.records if r.ticket_id]}")
        print(f"  - Processing Start Order: {m['started_order_ids']}")
        print(f"  - Completion Order:       {m['completed_order_ids']}")
        print("=" * 80 + "\n")
        print("=" * 80 + "\n")


# ---------------------------------------------------------------------------
# CLI ENTRYPOINT
# ---------------------------------------------------------------------------

def main_cli():
    parser = argparse.ArgumentParser(
        description="Ticket Streaming Simulator for Priority Queue & Automated Triage",
    )
    parser.add_argument(
        "--mode",
        choices=["burst", "stream", "aging"],
        default="burst",
        help="Simulation mode: burst (concurrent), stream (interval), or aging (priority boost)",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=20,
        help="Number of synthetic tickets to submit (default: 20)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=1.0,
        help="Arrival interval in seconds for stream mode (default: 1.0)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=5,
        help="Worker concurrency for burst mode submission (default: 5)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Maximum seconds to poll for worker completion (default: 120.0)",
    )
    parser.add_argument(
        "--api-url",
        type=str,
        default=None,
        help="Base URL of the FastAPI backend",
    )
    parser.add_argument(
        "--api-key",
        type=str,
        default=None,
        help="API Key for X-API-Key header",
    )

    args = parser.parse_args()

    simulator = TicketStreamingSimulator(
        api_url=args.api_url,
        api_key=args.api_key,
        timeout=args.timeout,
    )

    print(f"Starting Ticket Streaming Simulator (Mode: {args.mode.upper()}, Count: {args.count})...")

    if args.mode == "burst":
        simulator.run_burst_mode(count=args.count, concurrency=args.concurrency)
    elif args.mode == "stream":
        simulator.run_stream_mode(count=args.count, interval_seconds=args.interval)
    elif args.mode == "aging":
        simulator.run_aging_mode()

    simulator.poll_and_monitor()
    simulator.print_summary()


if __name__ == "__main__":
    main_cli()
