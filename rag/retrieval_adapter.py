class HybridRetrievalAdapter:
    """
    Convert hybrid retrieval results into the
    format expected by SupportResponseGenerator.

    Conservative initial policy:
    Only semantic candidates with acceptable
    distances are passed to generation.
    """

    def __init__(self, max_distance=0.45):
        if not 0 <= max_distance <= 2:
            raise ValueError(
                "max_distance must be between 0 and 2."
            )

        self.max_distance = max_distance

    def adapt(self, hybrid_results):
        if not isinstance(hybrid_results, list):
            raise TypeError(
                "Hybrid results must be a list."
            )

        documents = []
        metadatas = []
        distances = []
        ids = []

        for result in hybrid_results:
            distance = result.get("distance")

            # Do not treat RRF or BM25 scores
            # as semantic distances.
            if distance is None:
                continue

            if not 0 <= distance <= self.max_distance:
                continue

            documents.append(result["content"])
            metadatas.append(result["metadata"])
            distances.append(distance)
            ids.append(result["id"])

        return {
            "ids": [ids],
            "documents": [documents],
            "metadatas": [metadatas],
            "distances": [distances],
        }