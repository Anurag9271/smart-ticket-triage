"""
Targeted tests for Phase 1: Persistent Priority Queue Foundation.

Covers:
1. Urgency-to-priority mapping.
2. Configuration validation.
3. Discrete aging math and boundary conditions.
4. Low-priority ticket aged 120+ seconds competing against newly queued high-priority ticket.
5. PostgreSQL integration tests for:
   - High-priority selection.
   - FIFO ordering for equal effective priorities.
   - Deterministic ticket ID tie-breaking.
   - Retry eligibility (future next_retry_at excluded).
   - Maximum attempt enforcement (attempts >= max_attempts excluded).
   - Atomic claiming using FOR UPDATE SKIP LOCKED and duplicate claim prevention.
   - Incrementing attempts exactly once.
   - Preservation of historical records in the database.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from database import engine
from models import Ticket
from worker.scheduler import (
    SchedulerConfig,
    calculate_effective_priority,
    claim_next_ticket,
    get_base_priority_for_urgency,
    enqueue_ticket,
    complete_ticket_processing,
    escalate_ticket_processing,
    release_failed_ticket,
)


# ===========================================================================
# 1. UNIT TESTS: MAPPING & CONFIGURATION
# ===========================================================================

def test_urgency_to_priority_mapping():
    """Verify that customer urgency strings map to correct base priority points."""
    assert get_base_priority_for_urgency("high") == 30
    assert get_base_priority_for_urgency("HIGH") == 30
    assert get_base_priority_for_urgency("medium") == 20
    assert get_base_priority_for_urgency("low") == 10
    assert get_base_priority_for_urgency("unknown") == 10
    assert get_base_priority_for_urgency(None) == 10


def test_scheduler_config_validation():
    """Verify scheduler configuration validates input bounds."""
    # Valid default config
    cfg = SchedulerConfig()
    assert cfg.aging_interval_seconds == 30
    assert cfg.aging_step_points == 5
    assert cfg.default_max_attempts == 3

    # Invalid aging interval (must be > 0)
    with pytest.raises(ValueError, match="aging_interval_seconds"):
        SchedulerConfig(aging_interval_seconds=0)
    with pytest.raises(ValueError, match="aging_interval_seconds"):
        SchedulerConfig(aging_interval_seconds=-10)

    # Invalid aging step (cannot be negative)
    with pytest.raises(ValueError, match="aging_step_points"):
        SchedulerConfig(aging_step_points=-1)

    # Invalid max attempts (must be > 0)
    with pytest.raises(ValueError, match="default_max_attempts"):
        SchedulerConfig(default_max_attempts=0)


# ===========================================================================
# 2. UNIT TESTS: AGING BOUNDARY CONDITIONS & MATHEMATICAL SPECIFICATION
# ===========================================================================

def test_calculate_effective_priority_boundaries():
    """
    Verify discrete stepped aging formula:
    Effective Priority = base_priority + floor(waiting_seconds / aging_interval) * aging_step
    """
    cfg = SchedulerConfig(aging_interval_seconds=30, aging_step_points=5)
    now = datetime(2026, 11, 27, 12, 0, 0, tzinfo=timezone.utc)
    base = 10

    # 0s wait -> 0 bonus -> 10
    t0 = now
    assert calculate_effective_priority(base, t0, now, cfg) == 10

    # 29.9s wait -> floor(29.9 / 30) = 0 -> 10
    t29_9 = now - timedelta(seconds=29.9)
    assert calculate_effective_priority(base, t29_9, now, cfg) == 10

    # 30.0s wait -> floor(30.0 / 30) = 1 -> 1 * 5 = 5 -> 15
    t30 = now - timedelta(seconds=30.0)
    assert calculate_effective_priority(base, t30, now, cfg) == 15

    # 59.9s wait -> floor(59.9 / 30) = 1 -> 15
    t59_9 = now - timedelta(seconds=59.9)
    assert calculate_effective_priority(base, t59_9, now, cfg) == 15

    # 60.0s wait -> floor(60.0 / 30) = 2 -> 2 * 5 = 10 -> 20
    t60 = now - timedelta(seconds=60.0)
    assert calculate_effective_priority(base, t60, now, cfg) == 20

    # 120.0s wait -> floor(120.0 / 30) = 4 -> 4 * 5 = 20 -> 30
    t120 = now - timedelta(seconds=120.0)
    assert calculate_effective_priority(base, t120, now, cfg) == 30

    # Negative wait time (clock skew) -> clamped to 0 wait -> 10
    t_future = now + timedelta(seconds=10)
    assert calculate_effective_priority(base, t_future, now, cfg) == 10

    # None queued_at -> returns base priority
    assert calculate_effective_priority(base, None, now, cfg) == 10


def test_aging_low_priority_competes_with_new_high_priority():
    """
    Scenario:
    Low-priority ticket (base 10) waiting for 120 seconds:
    floor(120 / 30) * 5 = 20 bonus -> effective priority = 30.
    Newly queued High-priority ticket (base 30) waiting for 0 seconds:
    floor(0 / 30) * 5 = 0 bonus -> effective priority = 30.

    When effective priorities are equal (30 vs 30), FIFO tie-breaking (queued_at ASC)
    ensures the aged low ticket is selected first.
    At 150 seconds, Low ticket reaches 35, strictly exceeding High ticket (30).
    """
    cfg = SchedulerConfig(aging_interval_seconds=30, aging_step_points=5)
    now = datetime(2026, 11, 27, 12, 0, 0, tzinfo=timezone.utc)

    low_queued_at = now - timedelta(seconds=120)
    high_queued_at = now

    p_low = calculate_effective_priority(10, low_queued_at, now, cfg)
    p_high = calculate_effective_priority(30, high_queued_at, now, cfg)

    assert p_low == 30
    assert p_high == 30
    # Equal effective priority; FIFO tie-break: low_queued_at < high_queued_at
    assert low_queued_at < high_queued_at

    # At 150 seconds wait:
    low_queued_at_150 = now - timedelta(seconds=150)
    p_low_150 = calculate_effective_priority(10, low_queued_at_150, now, cfg)
    assert p_low_150 == 35
    assert p_low_150 > p_high


# ===========================================================================
# 3. POSTGRESQL INTEGRATION TESTS (REAL DB & FOR UPDATE SKIP LOCKED)
# ===========================================================================

@pytest.fixture
def isolated_db_session():
    """
    Yields an active PostgreSQL session and guarantees that any test tickets
    created during the test are strictly cleaned up without affecting existing tickets.
    """
    session = Session(engine)
    session.execute(text("SET statement_timeout = '5000ms'"))
    session.execute(text("SET lock_timeout = '5000ms'"))
    session.commit()
    created_ids = []

    def create_test_ticket(
        email: str,
        urgency: str = "low",
        category: str = "technical",
        base_priority: int | None = None,
        queued_at: datetime | None = None,
        queue_status: str = "queued",
        attempts: int = 0,
        max_attempts: int = 3,
        next_retry_at: datetime | None = None,
    ) -> Ticket:
        p = base_priority if base_priority is not None else get_base_priority_for_urgency(urgency)
        t = Ticket(
            email=f"[TEST_QUEUE_ISO] {email}",
            category=category,
            urgency=urgency,
            sentiment="neutral",
            status="new",
            review_status="pending",
            queue_status=queue_status,
            base_priority=p,
            queued_at=queued_at,
            attempts=attempts,
            max_attempts=max_attempts,
            next_retry_at=next_retry_at,
        )
        session.add(t)
        session.commit()
        session.refresh(t)
        created_ids.append(t.id)
        return t

    yield session, create_test_ticket

    # Strict cleanup: Only delete tickets created during this fixture
    if created_ids:
        session.execute(
            text("DELETE FROM tickets WHERE id = ANY(:ids)"),
            {"ids": created_ids},
        )
        session.commit()
    session.close()


def test_pg_high_priority_claimed_first(isolated_db_session):
    """Verify that when High, Medium, and Low tickets arrive together, High is claimed first."""
    session, create_ticket = isolated_db_session
    now = datetime.now(timezone.utc)

    # Insert Low, Medium, High at the same time
    t_low = create_ticket("Low ticket", urgency="low", queued_at=now)
    t_med = create_ticket("Medium ticket", urgency="medium", queued_at=now)
    t_high = create_ticket("High ticket", urgency="high", queued_at=now)

    claimed = claim_next_ticket(session, worker_id="worker-1")
    assert claimed is not None
    assert claimed["id"] == t_high.id
    assert claimed["urgency"] == "high"
    assert claimed["base_priority"] == 30
    assert claimed["attempts"] == 1
    assert claimed["locked_by"] == "worker-1"


def test_pg_fifo_ordering_for_equal_priority(isolated_db_session):
    """Verify that tickets with equal priority are claimed strictly in FIFO order (queued_at ASC)."""
    session, create_ticket = isolated_db_session
    now = datetime.now(timezone.utc)

    # Both Medium (base 20), but First was queued 20s earlier than Second
    t_first = create_ticket("Medium first", urgency="medium", queued_at=now - timedelta(seconds=20))
    t_second = create_ticket("Medium second", urgency="medium", queued_at=now - timedelta(seconds=5))

    claimed_1 = claim_next_ticket(session, worker_id="worker-fifo")
    assert claimed_1 is not None
    assert claimed_1["id"] == t_first.id

    claimed_2 = claim_next_ticket(session, worker_id="worker-fifo")
    assert claimed_2 is not None
    assert claimed_2["id"] == t_second.id


def test_pg_deterministic_ticket_id_tie_breaking(isolated_db_session):
    """Verify that identical priority and identical timestamp tie-break by ID ASC."""
    session, create_ticket = isolated_db_session
    exact_time = datetime.now(timezone.utc)

    t1 = create_ticket("Tie 1", urgency="medium", queued_at=exact_time)
    t2 = create_ticket("Tie 2", urgency="medium", queued_at=exact_time)
    assert t1.id < t2.id

    claimed = claim_next_ticket(session, worker_id="worker-tie")
    assert claimed is not None
    assert claimed["id"] == t1.id


def test_pg_aged_low_priority_competing_with_new_high_priority(isolated_db_session):
    """
    Real PostgreSQL execution of the 120s aging scenario:
    - Low-priority ticket queued 130s ago (aged by 4 completed 30s intervals: 10 + 20 = 30 effective).
    - High-priority ticket queued 2s ago (30 effective).
    Because both reach effective priority 30, the Low-priority ticket was queued earlier (queued_at ASC),
    so PostgreSQL claims the Low-priority ticket first!
    """
    session, create_ticket = isolated_db_session
    now = datetime.now(timezone.utc)
    config = SchedulerConfig(aging_interval_seconds=30, aging_step_points=5)

    # Low ticket queued 130s ago (effective priority = 10 + 4*5 = 30)
    t_low_aged = create_ticket("Low aged", urgency="low", queued_at=now - timedelta(seconds=130))

    # High ticket queued 2s ago (effective priority = 30)
    t_high_fresh = create_ticket("High fresh", urgency="high", queued_at=now - timedelta(seconds=2))

    claimed_1 = claim_next_ticket(session, worker_id="worker-aging", config=config)
    assert claimed_1 is not None
    # Low aged ticket must win due to earlier queued_at!
    assert claimed_1["id"] == t_low_aged.id

    claimed_2 = claim_next_ticket(session, worker_id="worker-aging", config=config)
    assert claimed_2 is not None
    assert claimed_2["id"] == t_high_fresh.id


def test_pg_retry_eligibility(isolated_db_session):
    """Verify tickets with future next_retry_at are excluded from claiming."""
    session, create_ticket = isolated_db_session
    now = datetime.now(timezone.utc)

    # Future retry (e.g. backed off by 10 minutes)
    t_future = create_ticket(
        "Future retry ticket",
        urgency="high",
        queued_at=now,
        next_retry_at=now + timedelta(minutes=10),
    )

    # Past retry (eligible now)
    t_eligible = create_ticket(
        "Past retry ticket",
        urgency="low",
        queued_at=now - timedelta(seconds=5),
        next_retry_at=now - timedelta(seconds=2),
    )

    claimed = claim_next_ticket(session, worker_id="worker-retry")
    assert claimed is not None
    # Must claim t_eligible, completely skipping t_future even though t_future is higher urgency!
    assert claimed["id"] == t_eligible.id


def test_pg_max_attempts_exclusion(isolated_db_session):
    """Verify tickets that reached max_attempts are excluded from claiming."""
    session, create_ticket = isolated_db_session
    now = datetime.now(timezone.utc)

    t_exhausted = create_ticket(
        "Exhausted attempts ticket",
        urgency="high",
        queued_at=now,
        attempts=3,
        max_attempts=3,
    )

    claimed = claim_next_ticket(session, worker_id="worker-max")
    assert claimed is None or claimed["id"] != t_exhausted.id


def test_pg_atomic_claiming_and_skip_locked(isolated_db_session):
    """
    Verify PostgreSQL FOR UPDATE SKIP LOCKED prevents duplicate claims under concurrent workers.
    Spawns two concurrent threads claiming from 2 available queued tickets.
    """
    session, create_ticket = isolated_db_session
    now = datetime.now(timezone.utc)

    t1 = create_ticket("Concurrent 1", urgency="medium", queued_at=now - timedelta(seconds=10))
    t2 = create_ticket("Concurrent 2", urgency="medium", queued_at=now - timedelta(seconds=5))

    def worker_claim_task(worker_name: str):
        worker_session = Session(engine)
        try:
            worker_session.execute(text("SET statement_timeout = '5000ms'"))
            worker_session.execute(text("SET lock_timeout = '5000ms'"))
            worker_session.commit()
            return claim_next_ticket(worker_session, worker_id=worker_name)
        finally:
            worker_session.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(worker_claim_task, "worker-A")
        f2 = executor.submit(worker_claim_task, "worker-B")

        res1 = f1.result()
        res2 = f2.result()

    assert res1 is not None
    assert res2 is not None
    # Both workers must claim distinct tickets; zero duplicates!
    assert res1["id"] != res2["id"]
    claimed_ids = {res1["id"], res2["id"]}
    assert claimed_ids == {t1.id, t2.id}


def test_pg_single_attempt_increment_and_lock_lifecycle(isolated_db_session):
    """Verify that claim increments attempts by exactly 1 and sets queue_status='processing'."""
    session, create_ticket = isolated_db_session
    now = datetime.now(timezone.utc)

    t = create_ticket("Attempt lifecycle test", urgency="medium", queued_at=now, attempts=0)

    claimed = claim_next_ticket(session, worker_id="worker-lifecycle")
    assert claimed is not None
    assert claimed["id"] == t.id
    assert claimed["attempts"] == 1

    # Verify in DB that status is processing and attempts is 1
    session.expire_all()
    db_ticket = session.get(Ticket, t.id)
    assert db_ticket.queue_status == "processing"
    assert db_ticket.attempts == 1
    assert db_ticket.locked_by == "worker-lifecycle"
    assert db_ticket.locked_at is not None
    assert db_ticket.processing_started_at is not None

    # Complete lifecycle helper
    completed = complete_ticket_processing(
        session,
        t.id,
        ai_draft="Grounded draft response",
        rag_status="draft_generated",
        rag_evidence=[{"source": "faq.md"}],
    )
    assert completed.queue_status == "completed"
    assert completed.ai_draft == "Grounded draft response"
    assert completed.locked_by is None
    assert completed.processing_completed_at is not None


def test_pg_preservation_of_historical_records(isolated_db_session):
    """Verify all historical database records exist and have valid queue_status."""
    session, _ = isolated_db_session

    total_tickets = session.execute(text("SELECT count(*) FROM tickets")).scalar()
    assert total_tickets >= 18, "Expected at least 18 historical records to be preserved."

    # Verify historical records (IDs 1, 2, 21-36)
    historical_statuses = session.execute(
        text("SELECT DISTINCT queue_status FROM tickets WHERE id <= 36")
    ).scalars().all()

    # Allowed historical statuses: only 'not_queued' or 'completed' or 'escalated'
    # NONE should be 'queued' or 'processing'
    assert "queued" not in historical_statuses
    assert "processing" not in historical_statuses
    for s in historical_statuses:
        assert s in ("not_queued", "completed", "escalated")
