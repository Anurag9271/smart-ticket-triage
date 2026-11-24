
import re
from rank_bm25 import BM25Okapi

from rag.ingestion import DocumentIngestion
from rag.embeddings import FAQEmbedder
from rag.vector_store import FAQVectorStore


class HybridFAQRetriever:
    """
    Hybrid FAQ retrieval using:
    1. ChromaDB semantic search
    2. BM25 keyword search
    3. Reciprocal Rank Fusion (RRF)
    """

    def __init__(
        self,
        documents_dir="knowledge_base/documents",
        persist_directory="data/chroma_db",
        rrf_k=60
    ):
        self.embedder = FAQEmbedder()
        self.vector_store = FAQVectorStore(
            persist_directory=persist_directory
        )

        self.rrf_k = rrf_k

        # Build BM25 index from the same documents
        # used by our existing ingestion pipeline.
        ingestion = DocumentIngestion(documents_dir)
        self.chunks = ingestion.ingest()

        self.documents = {}

        for chunk in self.chunks:
            metadata = chunk["metadata"]

            doc_id = (
                f"{metadata['source']}_"
                f"{metadata['faq_number']}"
            )

            if doc_id in self.documents:
                raise ValueError(
                    f"Duplicate FAQ document ID: {doc_id}"
                )

            self.documents[doc_id] = {
                "id": doc_id,
                "content": chunk["content"],
                "metadata": metadata
            }

        self.doc_ids = list(self.documents.keys())

        self.tokenized_corpus = [
            self._tokenize(self.documents[doc_id]["content"])
            for doc_id in self.doc_ids
        ]

        self.bm25 = (
            BM25Okapi(self.tokenized_corpus)
            if self.tokenized_corpus else None
        )

    @staticmethod
    def _tokenize(text):
        """Simple lowercase tokenization."""
        return re.findall(r"\b\w+\b", text.lower())

    def _bm25_search(self, query, top_k, category=None):
        """Retrieve keyword-matching FAQs."""

        if self.bm25 is None:
            return []

        query_tokens = self._tokenize(query)
        scores = self.bm25.get_scores(query_tokens)

        candidates = []

        for index, score in enumerate(scores):
            doc_id = self.doc_ids[index]
            document = self.documents[doc_id]

            if (
                category is not None
                and document["metadata"]["category"] != category
            ):
                continue

            # Ignore documents without positive keyword relevance.
            if score <= 0:
                continue

            candidates.append({
                **document,
                "bm25_score": float(score)
            })

        candidates.sort(
            key=lambda item: item["bm25_score"],
            reverse=True
        )

        return candidates[:top_k]

    def _semantic_search(self, query, top_k, category=None):
        """Retrieve FAQs using existing ChromaDB search."""

        query_embedding = self.embedder.embed_query(query)

        results = self.vector_store.search(
            query_embedding=query_embedding,
            n_results=top_k,
            category=category
        )

        candidates = []

        for doc_id, content, metadata, distance in zip(
            results["ids"][0],
            results["documents"][0],
            results["metadatas"][0],
            results["distances"][0]
        ):
            candidates.append({
                "id": doc_id,
                "content": content,
                "metadata": metadata,
                "distance": float(distance)
            })

        return candidates

    def retrieve(
        self,
        query,
        top_k=3,
        category=None,
        candidate_k=10
    ):
        """Combine semantic and BM25 rankings using RRF."""

        if not isinstance(query, str) or not query.strip():
            raise ValueError("Query must not be empty.")

        if top_k < 1 or candidate_k < 1:
            raise ValueError(
                "top_k and candidate_k must be at least 1."
            )

        candidate_k = max(candidate_k, top_k)

        semantic_results = self._semantic_search(
            query, candidate_k, category
        )

        bm25_results = self._bm25_search(
            query, candidate_k, category
        )

        fused = {}

        for source_name, results in (
            ("semantic", semantic_results),
            ("bm25", bm25_results)
        ):
            for rank, document in enumerate(results, start=1):
                doc_id = document["id"]

                if doc_id not in fused:
                    fused[doc_id] = {
                        "id": doc_id,
                        "content": document["content"],
                        "metadata": document["metadata"],
                        "rrf_score": 0.0,
                        "distance": None,
                        "bm25_score": None,
                        "sources": []
                    }

                fused[doc_id]["rrf_score"] += (
                    1.0 / (self.rrf_k + rank)
                )

                fused[doc_id]["sources"].append(source_name)

                if source_name == "semantic":
                    fused[doc_id]["distance"] = (
                        document["distance"]
                    )
                else:
                    fused[doc_id]["bm25_score"] = (
                        document["bm25_score"]
                    )

        ranked = sorted(
            fused.values(),
            key=lambda item: (
                -item["rrf_score"],
                item["id"]
            )
        )

        return ranked[:top_k]
