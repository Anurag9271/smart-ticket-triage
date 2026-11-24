
import json
from pathlib import Path

from sentence_transformers import CrossEncoder

from rag.retriever import FAQRetriever
from evaluation.evaluate_retrieval import normalize_faq_id


DATASET_PATH = Path("evaluation/datasets/retrieval_eval.json")
MODEL_NAME = "cross-encoder/ms-marco-MiniLM-L-6-v2"

CANDIDATE_K = 5
FINAL_K = 3


def main():
    with DATASET_PATH.open(encoding="utf-8") as file:
        dataset = json.load(file)

    retriever = FAQRetriever()
    reranker = CrossEncoder(MODEL_NAME, device="cpu")

    baseline_hits = 0
    reranked_hits = 0
    answerable_count = 0

    for record in dataset:
        if not record["answerable"]:
            continue

        query = record["ticket"]
        expected = set(record["relevant_faq_ids"])

        results = retriever.retrieve(
            query=query,
            top_k=CANDIDATE_K
        )

        documents = results["documents"][0]
        metadatas = results["metadatas"][0]

        candidates = [
            {
                "id": normalize_faq_id(metadata),
                "content": document
            }
            for document, metadata in zip(documents, metadatas)
        ]

        if not candidates:
            continue

        # Original ChromaDB ranking (top 3)
        baseline_top3 = [
            candidate["id"]
            for candidate in candidates[:FINAL_K]
        ]

        # Cross-encoder scores each query-document pair.
        pairs = [
            (query, candidate["content"])
            for candidate in candidates
        ]

        scores = reranker.predict(pairs)

        for candidate, score in zip(candidates, scores):
            candidate["rerank_score"] = float(score)

        reranked = sorted(
            candidates,
            key=lambda item: item["rerank_score"],
            reverse=True
        )

        reranked_top3 = [
            candidate["id"]
            for candidate in reranked[:FINAL_K]
        ]

        baseline_hits += int(
            bool(expected.intersection(baseline_top3))
        )

        reranked_hits += int(
            bool(expected.intersection(reranked_top3))
        )

        answerable_count += 1

        if not expected.intersection(reranked_top3):
            print(f"\nMissed query: {record['id']}")
            print(f"Ticket: {query}")
            print(f"Expected: {sorted(expected)}")
            print(f"Baseline: {baseline_top3}")
            print(f"Reranked: {reranked_top3}")

    print("\n========== RERANKING COMPARISON ==========")
    print(f"Answerable queries: {answerable_count}")

    if answerable_count:
        print(
            f"Baseline Hit@3: "
            f"{baseline_hits / answerable_count:.4f}"
        )
        print(
            f"Reranked Hit@3: "
            f"{reranked_hits / answerable_count:.4f}"
        )


if __name__ == "__main__":
    main()
