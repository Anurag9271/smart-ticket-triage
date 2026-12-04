"""
Focused Verification of Low-Priority (Base 10 -> Effective 30) Aging & FIFO Tie-Breaking.
"""

from datetime import datetime, timezone
import json
import os
import subprocess
import time
import httpx
from dotenv import load_dotenv

load_dotenv()

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("API_KEY", "test_local_dev_key")

HEADERS = {
    "Content-Type": "application/json",
    "X-API-Key": API_KEY,
}

def main():
    print("=" * 80)
    print("DEMONSTRATION: LOW-PRIORITY (BASE 10 -> EFFECTIVE 30) AGING & FIFO TIE-BREAKING")
    print("=" * 80)

    # 1. Submit Low-Urgency Ticket (L)
    with httpx.Client(timeout=10.0) as client:
        r_l = client.post(
            f"{API_URL}/tickets/classify",
            headers=HEADERS,
            json={"email": "How can I update my profile display name and avatar in account settings?"},
        )
        t_low = r_l.json()
        low_id = t_low["id"]
        print(f"[T = 0s] Submitted Low-Urgency Ticket #{low_id}")
        print(f"       Category: {t_low['category']} | Urgency: {t_low['urgency']} | Base Priority: {t_low['base_priority']}")

    # 2. Track effective priority progression across 4 intervals (30s each = 120s)
    checkpoints = [
        ("Checkpoint 0 (T = 0s)", 0),
        ("Checkpoint 1 (T = 31s)", 31),
        ("Checkpoint 2 (T = 61s)", 30),
        ("Checkpoint 3 (T = 91s)", 30),
        ("Checkpoint 4 (T = 121s)", 30),
    ]

    t_start = time.time()
    for label, sleep_time in checkpoints:
        if sleep_time > 0:
            time.sleep(sleep_time)

        with httpx.Client(timeout=5.0) as client:
            q = client.get(f"{API_URL}/tickets/queue/status", headers=HEADERS).json()
            active = {it["id"]: it for it in q.get("active_items", [])}
            item = active.get(low_id)
            elapsed = round(time.time() - t_start, 1)
            if item:
                print(
                    f"  {label:<24} | Elapsed: {elapsed:5.1f}s | Wait: {item['wait_time_seconds']:3d}s | "
                    f"Base: {item['base_priority']} -> Effective Priority: {item['effective_priority']}"
                )

    # 3. Submit High-Urgency Ticket (H) at 121s
    with httpx.Client(timeout=10.0) as client:
        r_h = client.post(
            f"{API_URL}/tickets/classify",
            headers=HEADERS,
            json={"email": "CRITICAL: Someone accessed my account without permission and changed my password."},
        )
        t_high = r_h.json()
        high_id = t_high["id"]
        print(f"\n[T = 121s] Submitted Newly Arriving High-Urgency Ticket #{high_id}")
        print(f"         Category: {t_high['category']} | Urgency: {t_high['urgency']} | Base Priority: {t_high['base_priority']}")

        # Read queue status showing equal effective priorities
        q_both = client.get(f"{API_URL}/tickets/queue/status", headers=HEADERS).json()
        print("\nActive Queue State Prior to Worker Start:")
        for it in q_both.get("active_items", []):
            if it["id"] in (low_id, high_id):
                print(
                    f"  - Ticket #{it['id']} | Urgency: {it['urgency']:<6} | Base: {it['base_priority']} | "
                    f"Effective Priority: {it['effective_priority']} | Wait: {it['wait_time_seconds']}s"
                )

    print("\nExpected FIFO Claim Order:")
    print(f"  Ticket #{low_id} (Effective: 30, Wait: 121s, Queued At: earlier)")
    print(f"  Ticket #{high_id} (Effective: 30, Wait: 0s, Queued At: later)")
    print("  -> Worker MUST claim Ticket #{low_id} FIRST due to FIFO tie-breaking!\n")

if __name__ == "__main__":
    main()
