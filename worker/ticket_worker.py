"""
Dedicated Priority Ticket Background Worker.

Features:
- Non-preemptive priority queue consumer with discrete aging.
- Atomic job claiming with PostgreSQL FOR UPDATE SKIP LOCKED.
- Background heartbeat thread to protect long-running RAG inference leases.
- Watchdog crash recovery for abandoned jobs.
- Bounded exponential retry backoff without blocking other queue items.
- Strict job ownership verification on persistence.
- Graceful shutdown on SIGINT and SIGTERM.
"""

from datetime import datetime, timedelta, timezone
import logging
import os
import signal
import sys
import threading
import time
from typing import Any
import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

from database import engine
from services.ticket_service import (
    JobOwnershipLostError,
    get_hybrid_retriever,
    get_response_generator,
    get_retrieval_adapter,
    process_claimed_ticket,
)
from worker.scheduler import (
    SchedulerConfig,
    claim_next_ticket,
    release_failed_ticket,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
)
logger = logging.getLogger("ticket_worker")


# ---------------------------------------------------------------------------
# HEARTBEAT THREAD FOR LEASE RENEWAL DURING BLOCKING LLM INFERENCE
# ---------------------------------------------------------------------------

class HeartbeatThread(threading.Thread):
    """
    Background daemon thread that periodically refreshes locked_at for a
    claimed ticket while long-running hybrid retrieval or LLM inference executes.
    Uses its own independent database session to avoid interfering with worker state.
    """

    def __init__(
        self,
        ticket_id: int,
        worker_id: str,
        claimed_attempts: int,
        interval_seconds: int = 15,
    ):
        super().__init__(daemon=True, name=f"heartbeat-{ticket_id}")
        self.ticket_id = ticket_id
        self.worker_id = worker_id
        self.claimed_attempts = claimed_attempts
        self.interval_seconds = interval_seconds
        self.stop_event = threading.Event()

    def run(self) -> None:
        while not self.stop_event.wait(self.interval_seconds):
            try:
                with Session(engine) as db:
                    db.execute(
                        text("""
                            UPDATE tickets
                            SET locked_at = NOW()
                            WHERE id = :ticket_id
                              AND locked_by = :worker_id
                              AND attempts = :claimed_attempts
                              AND queue_status = 'processing'
                        """),
                        {
                            "ticket_id": self.ticket_id,
                            "worker_id": self.worker_id,
                            "claimed_attempts": self.claimed_attempts,
                        },
                    )
                    db.commit()
            except Exception as exc:
                logger.debug(
                    f"Transient error updating heartbeat for Ticket #{self.ticket_id}: {exc}"
                )

    def stop(self) -> None:
        self.stop_event.set()


# ---------------------------------------------------------------------------
# CRASH RECOVERY WATCHDOG
# ---------------------------------------------------------------------------

def recover_abandoned_jobs(
    db: Session,
    lease_timeout_seconds: int = 120,
) -> int:
    """
    Recover tickets left in 'processing' by crashed or non-responsive workers.
    - If attempts < max_attempts: re-enqueues ticket for subsequent claim.
    - If attempts >= max_attempts: marks ticket as 'failed'.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=lease_timeout_seconds)

    # 1. Requeue abandoned tickets with remaining attempts
    requeue_query = text("""
        UPDATE tickets
        SET queue_status = 'queued',
            locked_by = NULL,
            locked_at = NULL,
            last_error = 'Processing lease expired; re-queued by recovery watchdog'
        WHERE queue_status = 'processing'
          AND locked_at < :cutoff
          AND attempts < max_attempts
        RETURNING id;
    """)
    requeued_ids = db.execute(requeue_query, {"cutoff": cutoff}).scalars().all()

    # 2. Fail abandoned tickets with exhausted attempts
    fail_query = text("""
        UPDATE tickets
        SET queue_status = 'failed',
            locked_by = NULL,
            locked_at = NULL,
            processing_completed_at = NOW(),
            last_error = 'Processing lease expired; maximum attempts exhausted'
        WHERE queue_status = 'processing'
          AND locked_at < :cutoff
          AND attempts >= max_attempts
        RETURNING id;
    """)
    failed_ids = db.execute(fail_query, {"cutoff": cutoff}).scalars().all()

    total_recovered = len(requeued_ids) + len(failed_ids)
    if total_recovered > 0:
        db.commit()
        logger.warning(
            f"Watchdog recovered {total_recovered} abandoned jobs "
            f"(Requeued: {requeued_ids}, Failed: {failed_ids})"
        )
    else:
        db.rollback()

    return total_recovered


# ---------------------------------------------------------------------------
# TICKET BACKGROUND WORKER
# ---------------------------------------------------------------------------

class TicketWorker:
    """
    Dedicated background worker consuming tickets from the PostgreSQL priority queue.
    """

    def __init__(
        self,
        worker_id: str | None = None,
        config: SchedulerConfig | None = None,
        poll_interval: float = 1.0,
        lease_timeout_seconds: int = 120,
        heartbeat_interval_seconds: int = 15,
        base_retry_delay_seconds: int = 5,
        initialize_components: bool = True,
    ):
        self.worker_id = worker_id or f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.config = config or SchedulerConfig.from_env()
        self.poll_interval = poll_interval
        self.lease_timeout_seconds = lease_timeout_seconds
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self.base_retry_delay_seconds = base_retry_delay_seconds

        self.running = False
        self._last_recovery_time = 0.0

        # Pre-initialize reusable RAG singletons once per worker process if requested
        if initialize_components:
            try:
                logger.info(f"[{self.worker_id}] Initializing AI & retrieval components...")
                retriever = get_hybrid_retriever()
                if retriever.vector_store.count() == 0 and retriever.chunks:
                    logger.info(
                        f"[{self.worker_id}] ChromaDB collection is empty; indexing "
                        f"{len(retriever.chunks)} knowledge base chunks..."
                    )
                    embedded_chunks = retriever.embedder.embed_chunks(retriever.chunks)
                    indexed_count = retriever.vector_store.add_chunks(embedded_chunks)
                    logger.info(
                        f"[{self.worker_id}] Indexed {indexed_count} knowledge base chunks into ChromaDB."
                    )
                get_retrieval_adapter()
                get_response_generator()
                logger.info(f"[{self.worker_id}] Components initialized successfully.")
            except Exception as exc:
                logger.warning(f"[{self.worker_id}] AI component pre-initialization notice: {exc}")

    def _handle_signal(self, signum: int, frame: Any) -> None:
        logger.info(f"[{self.worker_id}] Received termination signal ({signum}). Initiating graceful shutdown...")
        self.running = False

    def process_single_ticket(self, ticket_info: dict[str, Any]) -> bool:
        """
        Execute RAG processing on a claimed ticket with heartbeat protection
        and bounded retry backoff.
        """
        ticket_id = ticket_info["id"]
        claimed_attempts = ticket_info["attempts"]
        max_attempts = ticket_info.get("max_attempts", 3)

        logger.info(
            f"[{self.worker_id}] Processing Ticket #{ticket_id} "
            f"(Category: {ticket_info['category']}, Urgency: {ticket_info['urgency']}, "
            f"Priority: {ticket_info['base_priority']}, Attempt: {claimed_attempts}/{max_attempts})"
        )

        heartbeat = HeartbeatThread(
            ticket_id=ticket_id,
            worker_id=self.worker_id,
            claimed_attempts=claimed_attempts,
            interval_seconds=self.heartbeat_interval_seconds,
        )
        heartbeat.start()

        try:
            with Session(engine) as db:
                result = process_claimed_ticket(
                    db=db,
                    ticket_id=ticket_id,
                    worker_id=self.worker_id,
                    claimed_attempts=claimed_attempts,
                )

            logger.info(
                f"[{self.worker_id}] Ticket #{ticket_id} processed successfully "
                f"(Queue Status: '{result['queue_status']}', Strategy: '{result.get('response_strategy')}', "
                f"Origin: '{result.get('draft_origin')}', Requires Escalation: {result.get('requires_escalation')})"
            )
            return True

        except JobOwnershipLostError as exc:
            logger.warning(f"[{self.worker_id}] {str(exc)}")
            return False

        except Exception as exc:
            logger.error(
                f"[{self.worker_id}] Failure processing Ticket #{ticket_id}: {str(exc)}"
            )

            with Session(engine) as db:
                if claimed_attempts < max_attempts:
                    delay = self.base_retry_delay_seconds * (2 ** (claimed_attempts - 1))
                    next_retry = datetime.now(timezone.utc) + timedelta(seconds=delay)
                    logger.info(
                        f"[{self.worker_id}] Scheduling retry for Ticket #{ticket_id} "
                        f"in {delay}s (at {next_retry.isoformat()})"
                    )
                    release_failed_ticket(
                        db=db,
                        ticket_id=ticket_id,
                        error_message=f"Processing error: {str(exc)}",
                        next_retry_at=next_retry,
                    )
                else:
                    logger.warning(
                        f"[{self.worker_id}] Maximum attempts ({max_attempts}) exhausted for Ticket #{ticket_id}. "
                        "Marking as 'failed'."
                    )
                    release_failed_ticket(
                        db=db,
                        ticket_id=ticket_id,
                        error_message=f"Max attempts ({max_attempts}) exhausted. Error: {str(exc)}",
                        next_retry_at=None,
                    )
            return False

        finally:
            heartbeat.stop()

    def run(self) -> None:
        """
        Main worker execution loop.
        """
        self.running = True

        # Register termination signals
        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)

        logger.info(f"[{self.worker_id}] Priority background worker started. Entering claim loop...")

        # Run recovery on startup
        try:
            with Session(engine) as db:
                recover_abandoned_jobs(db, self.lease_timeout_seconds)
                self._last_recovery_time = time.time()
        except Exception as exc:
            logger.error(f"[{self.worker_id}] Startup watchdog recovery error: {exc}")

        while self.running:
            # Periodic recovery watchdog check (every 60s)
            now_sec = time.time()
            if now_sec - self._last_recovery_time > 60.0:
                try:
                    with Session(engine) as db:
                        recover_abandoned_jobs(db, self.lease_timeout_seconds)
                        self._last_recovery_time = now_sec
                except Exception as exc:
                    logger.error(f"[{self.worker_id}] Periodic recovery error: {exc}")

            # Attempt atomic claim
            ticket_info = None
            try:
                with Session(engine) as db:
                    ticket_info = claim_next_ticket(
                        db=db,
                        worker_id=self.worker_id,
                        config=self.config,
                    )
            except Exception as exc:
                logger.error(f"[{self.worker_id}] Error claiming next ticket: {exc}")
                time.sleep(self.poll_interval)
                continue

            if ticket_info:
                # Ticket claimed: process immediately
                self.process_single_ticket(ticket_info)
                # Loop immediately to drain queue without sleep
            else:
                # No eligible ticket available: sleep briefly
                time.sleep(self.poll_interval)

        logger.info(f"[{self.worker_id}] Worker stopped cleanly.")


def start_worker() -> None:
    """CLI entrypoint to launch background ticket worker."""
    worker = TicketWorker(
        config=SchedulerConfig.from_env(),
        poll_interval=float(os.getenv("WORKER_POLL_INTERVAL", "1.0")),
        lease_timeout_seconds=int(os.getenv("WORKER_LEASE_TIMEOUT", "120")),
        heartbeat_interval_seconds=int(os.getenv("WORKER_HEARTBEAT_INTERVAL", "15")),
        base_retry_delay_seconds=int(os.getenv("WORKER_BASE_RETRY_DELAY", "5")),
    )
    worker.run()


if __name__ == "__main__":
    start_worker()
