"""
Controlled Priority Aging Experiment for Smart Ticket Triage.

Demonstrates:
1. Low-priority ticket starts with base priority 10.
2. Effective priority increases by 5 points after each completed 30-second interval:
   - 0s:   effective = 10
   - 30s+: effective = 15
   - 60s+: effective = 20
   - 90s+: effective = 25
   - 120s+:effective = 30
3. When equal effective priorities occur (Aged Low @ 30 vs Newly Arrived High @ 30),
   FIFO ordering (queued_at ASC) claims the aged low-priority ticket FIRST.
4. Original urgency remains strictly unchanged ('low' vs 'high').
"""

from datetime import datetime, timezone
import json
import os
import sys
import time

from dotenv import load_dotenv
import httpx

load_dotenv()

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("API_KEY", "test_local_dev_key")

HEADERS = {
    "Content-Type": "application/json",
    "X-API-Key": API_KEY,
}


def submit_ticket(email: str) -> dict:
    with httpx.Client(timeout=10.0) as client:
        resp = client.post(
            f"{API_URL}/tickets/classify",
            headers=HEADERS,
            json={"email": email},
        )
        resp.raise_for_status()
        return resp.json()


def get_queue_status() -> dict:
    with httpx.Client(timeout=5.0) as client:
        resp = client.get(
            f"{API_URL}/tickets/queue/status",
            headers=HEADERS,
        )
        resp.raise_for_status()
        return resp.json()


def get_ticket(ticket_id: int) -> dict:
    with httpx.Client(timeout=5.0) as client:
        resp = client.get(
            f"{API_URL}/tickets/{ticket_id}",
            headers=HEADERS,
        )
        resp.raise_for_status()
        return resp.json()


def run_experiment():
    print("=" * 80)
    print("CONTROLLED PRIORITY AGING EXPERIMENT")
    print("=" * 80)
    print(f"API URL: {API_URL}")
    print("Discrete Aging Configuration: +5 points every 30s completed waiting time.\n")

    # Step 1: Submit Low-Urgency Ticket
    print("[STEP 1] Submitting Low-Urgency Ticket (L1)...")
    l1 = submit_ticket("Where can I download my monthly invoice for my records?")
    l1_id = l1["id"]
    print(f"  -> Created Ticket #{l1_id} | Category: {l1['category']} | Urgency: {l1['urgency']} | Base Priority: {l1['base_priority']}")

    # Step 2: Track effective priority at 0s, 31s, 61s, 91s, 121s
    checkpoints = [
        ("T = 0s", 0),
        ("T = 32s (1st aging interval)", 32),
        ("T = 62s (2nd aging interval)", 30),
        ("T = 92s (3rd aging interval)", 30),
        ("T = 122s (4th aging interval -> reaches 30)", 30),
    ]

    print("\n[STEP 2] Monitoring discrete waiting-time priority aging while worker is paused...")
    t_start = time.time()
    for label, wait_duration in checkpoints:
        if wait_duration > 0:
            print(f"  Waiting {wait_duration}s for next aging threshold...")
            time.sleep(wait_duration)

        q_status = get_queue_status()
        active = {it["id"]: it for it in q_status.get("active_items", [])}
        l1_active = active.get(l1_id)

        elapsed = round(time.time() - t_start, 1)
        if l1_active:
            print(
                f"  [{label}] Elapsed: {elapsed}s | Ticket #{l1_id} | Base: {l1_active['base_priority']} | "
                f"Effective Priority: {l1_active['effective_priority']} (Wait: {l1_active['wait_time_seconds']}s)"
            )
        else:
            print(f"  [{label}] Elapsed: {elapsed}s | Ticket #{l1_id} not active in queue.")

    # Step 3: Submit newly arrived High-Urgency Ticket (H1) and Medium-Urgency Ticket (M1)
    print("\n[STEP 3] Submitting newly arrived High-Urgency Ticket (H1) at T = 122s...")
    h1 = submit_ticket("CRITICAL: Our entire production service is completely down.")
    h1_id = h1["id"]
    print(f"  -> Created Ticket #{h1_id} | Category: {h1['category']} | Urgency: {h1['urgency']} | Base Priority: {h1['base_priority']}")

    print("\n[STEP 4] Submitting newly arrived Medium-Urgency Ticket (M1)...")
    m1 = submit_ticket("I was charged twice for my subscription this morning.")
    m1_id = m1["id"]
    print(f"  -> Created Ticket #{m1_id} | Category: {m1['category']} | Urgency: {m1['urgency']} | Base Priority: {m1['base_priority']}")

    # Step 5: Check queue before worker resumes
    q_pre = get_queue_status()
    print("\n[STEP 5] Active Queue Prioritization Before Worker Processing:")
    for it in q_pre.get("active_items", []):
        if it["id"] in (l1_id, h1_id, m1_id):
            print(
                f"  - Ticket #{it['id']} | Urgency: {it['urgency']:<6} | Base: {it['base_priority']} | "
                f"Effective: {it['effective_priority']} | Wait: {it['wait_time_seconds']}s"
            )

    print("\nTie-breaking expectation:")
    print(f"  Ticket #{l1_id} (Effective: 30, Wait: ~122s) vs Ticket #{h1_id} (Effective: 30, Wait: ~0s)")
    print("  FIFO tie-breaking (queued_at ASC) dictates Ticket #{l1_id} MUST be claimed before Ticket #{h1_id}!\n")

    return {
        "l1_id": l1_id,
        "h1_id": h1_id,
        "m1_id": m1_id,
    }


if __name__ == "__main__":
    run_experiment()
