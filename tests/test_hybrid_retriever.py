import pytest
from rag.retrieval_adapter import HybridRetrievalAdapter


def test_adapter_requires_list():
    adapter = HybridRetrievalAdapter(max_distance=0.45)
    with pytest.raises(TypeError):
        adapter.adapt("not a list")


def test_adapter_validates_max_distance():
    with pytest.raises(ValueError):
        HybridRetrievalAdapter(max_distance=3.0)


def test_adapter_filters_by_distance_and_formats():
    adapter = HybridRetrievalAdapter(max_distance=0.45)

    sample_results = [
        {
            "id": "billing_1",
            "content": "Payment failed information.",
            "metadata": {"source": "billing_faq.md", "category": "billing"},
            "distance": 0.20,
            "rrf_score": 0.032,
            "sources": ["semantic", "bm25"],
        },
        {
            "id": "billing_2",
            "content": "Irrelevant high distance chunk.",
            "metadata": {"source": "billing_faq.md", "category": "billing"},
            "distance": 0.75,
            "rrf_score": 0.015,
            "sources": ["semantic"],
        },
        {
            "id": "bm25_only_chunk",
            "content": "Chunk with no semantic distance.",
            "metadata": {"source": "other.md"},
            "distance": None,
            "rrf_score": 0.016,
            "sources": ["bm25"],
        },
    ]

    adapted = adapter.adapt(sample_results)

    # Verifies generator-compatible nested lists
    assert adapted["ids"] == [["billing_1"]]
    assert adapted["documents"] == [["Payment failed information."]]
    assert adapted["metadatas"] == [[{"source": "billing_faq.md", "category": "billing"}]]
    assert adapted["distances"] == [[0.20]]


def test_adapter_empty_input():
    adapter = HybridRetrievalAdapter(max_distance=0.45)
    adapted = adapter.adapt([])
    assert adapted == {"ids": [[]], "documents": [[]], "metadatas": [[]], "distances": [[]]}
