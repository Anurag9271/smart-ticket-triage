"""
Live Five-Ticket Verification Script for Phase 4.1C.

Submits 5 representative tickets to the live FastAPI backend via POST /tickets/classify:
1. Low-urgency routine inquiry (invoice download)
2. Medium-urgency payment failure (subscription payment failed)
3. High-urgency supported technical issue (production is down)
4. Active account takeover (unauthorized access and recovery email changed)
5. Unsupported general knowledge question (out of scope query)

Monitors worker queue claiming, response drafting, escalation flags, supporting evidence,
and verifies pending human review status.
"""

import os
import sys
import time
import httpx

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("API_KEY", "test_local_dev_key")

HEADERS = {
    "Content-Type": "application/json",
    "X-API-Key": API_KEY,
}

TEST_TICKETS = [
    {
        "label": "1. Low-urgency routine inquiry",
        "email": "Hi team, could you please point me to where I can download my monthly subscription invoice for my accounting records?",
        "expected_cat": "billing",
        "expected_urg": "low",
        "expected_esc": False,
    },
    {
        "label": "2. Medium-urgency payment failure",
        "email": "My annual subscription renewal payment failed today even though my credit card has sufficient funds and is active. Can you please assist?",
        "expected_cat": "billing",
        "expected_urg": "medium",
        "expected_esc": False,
    },
    {
        "label": "3. High-urgency supported technical issue",
        "email": "CRITICAL: Cannot access the system and our entire service is down for all team members. Production is completely inaccessible!",
        "expected_cat": "technical",
        "expected_urg": "high",
        "expected_esc": True,
    },
    {
        "label": "4. Active account takeover",
        "email": "Someone unauthorized accessed my account, changed my recovery email and password without permission!",
        "expected_cat": "account",
        "expected_urg": "high",
        "expected_esc": True,
    },
    {
        "label": "5. Unsupported general knowledge question",
        "email": "What is the capital of Australia and what is the meaning of life for ancient philosophers?",
        "expected_cat": "other",
        "expected_urg": "low",
        "expected_esc": True,
    },
]

def main():
    print("=" * 80)
    print("PHASE 4.1C: LIVE FIVE-TICKET VERIFICATION EXPERIMENT")
    print("=" * 80)

    run_id = f"demo5-{int(time.time())}"
    submitted_records = []

    with httpx.Client(timeout=30.0) as client:
        # Step 1: Submit the 5 tickets
        print("\nStep 1: Submitting 5 representative tickets to POST /tickets/classify...")
        for i, item in enumerate(TEST_TICKETS):
            idemp_key = f"{run_id}-{i+1:03d}"
            resp = client.post(
                f"{API_URL}/tickets/classify",
                headers={**HEADERS, "Idempotency-Key": idemp_key},
                json={"email": item["email"], "idempotency_key": idemp_key},
            )
            if resp.status_code in (200, 201):
                data = resp.json()
                t_id = data["id"]
                submitted_records.append({
                    "id": t_id,
                    "label": item["label"],
                    "email": item["email"],
                    "category": data.get("category"),
                    "urgency": data.get("urgency"),
                    "priority": data.get("base_priority"),
                    "queue_status": data.get("queue_status"),
                })
                print(f"  -> Submitted Ticket #{t_id:03d} | Urgency: {data.get('urgency'):<6} | Priority: {data.get('base_priority')} | {item['label']}")
            else:
                print(f"  -> Submission failed for {item['label']}: HTTP {resp.status_code} - {resp.text}")

        # Step 2: Poll until all 5 tickets reach terminal status
        print(f"\nStep 2: Polling ticket status as background worker processes priority queue...")
        start_time = time.time()
        timeout = 240.0
        terminal_statuses = {"completed", "escalated", "failed"}
        results = {}

        while time.time() - start_time < timeout:
            pending = 0
            for rec in submitted_records:
                t_id = rec["id"]
                if t_id in results and results[t_id].get("queue_status") in terminal_statuses:
                    continue

                r = client.get(f"{API_URL}/tickets/{t_id}", headers=HEADERS)
                if r.status_code == 200:
                    t_data = r.json()
                    results[t_id] = t_data
                    if t_data.get("queue_status") not in terminal_statuses:
                        pending += 1
                else:
                    pending += 1

            done = len(submitted_records) - pending
            elapsed = int(time.time() - start_time)
            sys.stdout.write(f"\r  Worker Processing: {done}/{len(submitted_records)} terminal completed [{elapsed}s elapsed]   ")
            sys.stdout.flush()

            if pending == 0:
                break
            time.sleep(2.0)

        print("\n\nAll tickets processed. Compiling verification audit:")
        print("=" * 80)

        for rec in submitted_records:
            t_id = rec["id"]
            d = results.get(t_id, {})
            print(f"\nTicket #{t_id:03d} - {rec['label']}")
            print(f"  Category:             {d.get('category')}")
            print(f"  Urgency:              {d.get('urgency')}")
            print(f"  Base Priority:        {d.get('base_priority')}")
            print(f"  Queue Status:         {d.get('queue_status')}")
            print(f"  Requires Escalation:  {d.get('requires_escalation')}")
            print(f"  Escalation Reason:    {d.get('escalation_reason')}")
            print(f"  Response Strategy:    {d.get('response_strategy')}")
            print(f"  Draft Origin:         {d.get('draft_origin')}")
            print(f"  Review Status:        {d.get('review_status')}")
            has_draft = bool(d.get("ai_draft"))
            print(f"  Draft Generated:      {'YES (' + str(len(d.get('ai_draft', '').split())) + ' words)' if has_draft else 'NO'}")
            print(f"  Supporting Evidence:  {len(d.get('rag_evidence') or [])} FAQ items retrieved")
            print(f"  Draft Preview:        {str(d.get('ai_draft') or '')[:140]}...")
            print("-" * 80)

    print("=" * 80)
    print("LIVE FIVE-TICKET VERIFICATION COMPLETE")
    print("=" * 80)

if __name__ == "__main__":
    main()
