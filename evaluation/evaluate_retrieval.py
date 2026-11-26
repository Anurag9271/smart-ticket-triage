
import json
import sys
import time
from pathlib import Path

# Add project root to path for standalone execution
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rag.retriever import FAQRetriever
from rag.hybrid_retriever import HybridFAQRetriever
from rag.retrieval_adapter import HybridRetrievalAdapter
from evaluation.metrics import (
    precision_at_k,
    recall_at_k,
    calculate_f1,
    hit_rate_at_k,
)


DATASET_PATH = Path("evaluation/datasets/retrieval_eval.json")
TOP_K = 3
MAX_DISTANCE = 0.45


def normalize_faq_id(metadata: dict) -> str:
    """Convert ChromaDB metadata into our evaluation FAQ ID."""

    source = Path(metadata["source"]).stem
    faq_number = metadata["faq_number"]

    return f"{source}_{faq_number}"


def reciprocal_rank_at_k(retrieved_ids, relevant_ids, k=TOP_K):
    relevant = set(relevant_ids)
    for rank, doc_id in enumerate(retrieved_ids[:k], start=1):
        if doc_id in relevant:
            return 1.0 / rank
    return 0.0


def evaluate_retrieval():
    # Step 1: Load labelled evaluation queries
    with DATASET_PATH.open("r", encoding="utf-8") as file:
        dataset = json.load(file)

    # Step 2: Initialize the existing RAG retriever
    retriever = FAQRetriever()

    precision_scores = []
    recall_scores = []
    failed_queries = []
    evaluated_queries = 0
    hit_at_1_scores = []
    hit_at_3_scores = []
    accepted_chunks = 0
    relevant_accepted_chunks = 0
    irrelevant_accepted_chunks = 0
    relevant_rejected_chunks = 0

    unanswerable_queries = 0
    unanswerable_with_accepted_evidence = 0

    # Step 3: Evaluate each customer query
    for record in dataset:
        ticket = record["ticket"]
        expected_ids = record["relevant_faq_ids"]

        # Retrieve the top K FAQs
        results = retriever.retrieve(
            query=ticket,
            top_k=TOP_K,
        )

        # Convert ChromaDB metadata to canonical FAQ IDs
        metadata_list = results["metadatas"][0]

        retrieved_ids = [
            normalize_faq_id(metadata)
            for metadata in metadata_list
        ]

        distances = results["distances"][0]
        expected_set = set(expected_ids)

        accepted_ids = [
            faq_id
            for faq_id, distance in zip(retrieved_ids, distances)
            if distance <= MAX_DISTANCE
        ]

        accepted_chunks += len(accepted_ids)

        relevant_accepted_chunks += sum(
            faq_id in expected_set
            for faq_id in accepted_ids
        )

        irrelevant_accepted_chunks += sum(
            faq_id not in expected_set
            for faq_id in accepted_ids
        )

        relevant_rejected_chunks += sum(
            faq_id in expected_set and distance > MAX_DISTANCE
            for faq_id, distance in zip(retrieved_ids, distances)
        )

        if not record["answerable"]:
            unanswerable_queries += 1

            if accepted_ids:
                unanswerable_with_accepted_evidence += 1

        if record["answerable"]:
            hit_at_1_scores.append(
                hit_rate_at_k(retrieved_ids, expected_ids, 1)
            )

            hit_at_3_scores.append(
                hit_rate_at_k(retrieved_ids, expected_ids, 3)
            )

        # Step 4: Calculate retrieval metrics
        # Queries with no labelled relevant FAQs are
        # evaluated separately for answerability.
        if not expected_ids:
            continue

        precision = precision_at_k(
            retrieved_ids, expected_ids, TOP_K
        )

        recall = recall_at_k(
            retrieved_ids, expected_ids, TOP_K
        )

        precision_scores.append(precision)
        recall_scores.append(recall)
        evaluated_queries += 1

        # Record cases where relevant FAQs were missed
        if recall < 1.0:
            failed_queries.append({
                "id": record["id"],
                "ticket": ticket,
                "expected": expected_ids,
                "retrieved": retrieved_ids,
                "recall": recall,
            })

    # Step 5: Aggregate metrics
    avg_precision = sum(precision_scores) / evaluated_queries
    avg_recall = sum(recall_scores) / evaluated_queries

    f1 = calculate_f1(avg_precision, avg_recall)

    avg_hit_at_1 = sum(hit_at_1_scores) / len(hit_at_1_scores)
    avg_hit_at_3 = sum(hit_at_3_scores) / len(hit_at_3_scores)

    print("\n========== ANSWERABLE QUERY RANKING ==========")
    print(f"Answerable queries: {len(hit_at_1_scores)}")
    print(f"Hit Rate@1: {avg_hit_at_1:.4f}")
    print(f"Hit Rate@3: {avg_hit_at_3:.4f}")

    # Step 6: Display results
    print("\n========== RAG RETRIEVAL EVALUATION ==========")
    print(f"Total dataset queries: {len(dataset)}")
    print(f"Queries with relevant FAQ labels: {evaluated_queries}")
    print(f"Queries without relevant FAQ labels: {len(dataset) - evaluated_queries}")

    print(f"\nPrecision@{TOP_K}: {avg_precision:.4f}")
    print(f"Recall@{TOP_K}:    {avg_recall:.4f}")
    print(f"F1-score:         {f1:.4f}")

    print(f"\nQueries with incomplete retrieval: {len(failed_queries)}")

    for failure in failed_queries:
        print(f"\nID: {failure['id']}")
        print(f"Ticket: {failure['ticket']}")
        print(f"Expected: {failure['expected']}")
        print(f"Retrieved: {failure['retrieved']}")
        print(f"Recall: {failure['recall']:.4f}")

    print("\n========== EVIDENCE FILTERING ==========")

    print(f"Distance threshold: {MAX_DISTANCE}")
    print(f"Accepted chunks: {accepted_chunks}")
    print(f"Relevant accepted: {relevant_accepted_chunks}")
    print(f"Irrelevant accepted: {irrelevant_accepted_chunks}")
    print(f"Relevant rejected: {relevant_rejected_chunks}")

    if accepted_chunks:
        precision = relevant_accepted_chunks / accepted_chunks
        print(f"Accepted evidence precision: {precision:.4f}")

    print(f"\nUnanswerable queries: {unanswerable_queries}")
    print(
        "Unanswerable queries with accepted evidence: "
        f"{unanswerable_with_accepted_evidence}"
    )


def compare_retrieval_methods():
    with DATASET_PATH.open("r", encoding="utf-8") as file:
        dataset = json.load(file)

    semantic_retriever = FAQRetriever()
    hybrid_retriever = HybridFAQRetriever()
    adapter = HybridRetrievalAdapter(max_distance=MAX_DISTANCE)

    methods = ["BM25", "Semantic", "Hybrid (RRF)"]
    results = {
        m: {
            "hit1": [],
            "hit3": [],
            "recall3": [],
            "precision3": [],
            "mrr": [],
            "latencies": [],
            "accepted_chunks": 0,
            "relevant_accepted": 0,
            "irrelevant_accepted": 0,
            "unanswerable_total": 0,
            "unanswerable_rejected": 0,
            "unanswerable_accepted": 0,
        }
        for m in methods
    }

    for record in dataset:
        query = record["ticket"]
        expected_ids = record["relevant_faq_ids"]
        expected_set = set(expected_ids)
        is_answerable = record.get("answerable", bool(expected_ids))

        # 1. BM25
        t0 = time.perf_counter()
        bm25_raw = hybrid_retriever._bm25_search(query, top_k=TOP_K)
        t_bm25 = (time.perf_counter() - t0) * 1000
        bm25_ids = [normalize_faq_id(c["metadata"]) for c in bm25_raw]

        # 2. Semantic
        t0 = time.perf_counter()
        sem_raw = semantic_retriever.retrieve(query=query, top_k=TOP_K)
        t_sem = (time.perf_counter() - t0) * 1000
        sem_ids = [normalize_faq_id(m) for m in sem_raw["metadatas"][0]]
        sem_dists = sem_raw["distances"][0]

        # 3. Hybrid
        t0 = time.perf_counter()
        hyb_raw = hybrid_retriever.retrieve(query=query, top_k=TOP_K)
        t_hyb = (time.perf_counter() - t0) * 1000
        hyb_ids = [normalize_faq_id(c["metadata"]) for c in hyb_raw]
        hyb_adapted = adapter.adapt(hyb_raw)
        hyb_accepted_ids = [normalize_faq_id(m) for m in hyb_adapted["metadatas"][0]]

        method_runs = [
            ("BM25", bm25_ids, t_bm25, None),
            ("Semantic", sem_ids, t_sem, [
                faq_id for faq_id, d in zip(sem_ids, sem_dists) if d <= MAX_DISTANCE
            ]),
            ("Hybrid (RRF)", hyb_ids, t_hyb, hyb_accepted_ids),
        ]

        for name, retrieved, latency, accepted in method_runs:
            res = results[name]
            res["latencies"].append(latency)

            if is_answerable:
                res["hit1"].append(hit_rate_at_k(retrieved, expected_ids, 1))
                res["hit3"].append(hit_rate_at_k(retrieved, expected_ids, 3))
                res["recall3"].append(recall_at_k(retrieved, expected_ids, TOP_K))
                res["precision3"].append(precision_at_k(retrieved, expected_ids, TOP_K))
                res["mrr"].append(reciprocal_rank_at_k(retrieved, expected_ids, TOP_K))

            if accepted is not None:
                res["accepted_chunks"] += len(accepted)
                res["relevant_accepted"] += sum(fid in expected_set for fid in accepted)
                res["irrelevant_accepted"] += sum(fid not in expected_set for fid in accepted)

                if not is_answerable:
                    res["unanswerable_total"] += 1
                    if len(accepted) == 0:
                        res["unanswerable_rejected"] += 1
                    else:
                        res["unanswerable_accepted"] += 1

    print("\n" + "=" * 65)
    print("       RETRIEVAL METHODS COMPARISON (BM25 vs Semantic vs Hybrid)")
    print("=" * 65)
    header = f"{'Metric':<25} | {'BM25':<10} | {'Semantic':<10} | {'Hybrid (RRF)':<12}"
    print(header)
    print("-" * len(header))

    for metric_name, key in [
        ("Hit Rate@1", "hit1"),
        ("Hit Rate@3", "hit3"),
        ("Recall@3", "recall3"),
        ("Precision@3", "precision3"),
        ("MRR@3", "mrr"),
    ]:
        row = [f"{metric_name:<25}"]
        for m in methods:
            vals = results[m][key]
            avg = sum(vals) / len(vals) if vals else 0.0
            row.append(f"{avg:<10.4f}")
        print(" | ".join(row))

    lat_row = [f"{'Avg Latency (ms)':<25}"]
    for m in methods:
        avg_lat = sum(results[m]["latencies"]) / len(results[m]["latencies"])
        lat_row.append(f"{avg_lat:<10.2f}")
    print(" | ".join(lat_row))

    print("\n" + "=" * 65)
    print("                   EVIDENCE FILTERING & SAFETY")
    print("=" * 65)
    for m in ["Semantic", "Hybrid (RRF)"]:
        r = results[m]
        prec = (r["relevant_accepted"] / r["accepted_chunks"]) if r["accepted_chunks"] > 0 else 0.0
        print(f"\n--- {m} ---")
        print(f"Accepted chunks (distance <= {MAX_DISTANCE}): {r['accepted_chunks']}")
        print(f"Relevant accepted: {r['relevant_accepted']}")
        print(f"Irrelevant accepted: {r['irrelevant_accepted']}")
        print(f"Accepted evidence precision: {prec:.4f}")
        if r['unanswerable_total']:
            print(f"Unanswerable queries (total {r['unanswerable_total']}):")
            print(f"  - Correctly rejected: {r['unanswerable_rejected']} / {r['unanswerable_total']} ({r['unanswerable_rejected']/r['unanswerable_total']*100:.1f}%)")
            print(f"  - Falsely accepted:    {r['unanswerable_accepted']} / {r['unanswerable_total']} ({r['unanswerable_accepted']/r['unanswerable_total']*100:.1f}%)")


if __name__ == "__main__":
    compare_retrieval_methods()

