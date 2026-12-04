
import inspect
import logging
import os
from pathlib import Path

from sentence_transformers import SentenceTransformer

logger = logging.getLogger("rag.embeddings")


def _get_hf_hub_cache_dir(cache_dir: str | None = None) -> Path:
    """Resolve the Hugging Face Hub cache directory."""
    if cache_dir:
        return Path(cache_dir)
    hf_hub_cache = os.getenv("HF_HUB_CACHE")
    if hf_hub_cache:
        return Path(hf_hub_cache)
    hf_home = os.getenv("HF_HOME")
    if hf_home:
        return Path(hf_home) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def is_model_cached_locally(model_name: str, cache_dir: str | None = None) -> bool:
    """
    Check whether a Hugging Face SentenceTransformer model is completely cached
    on disk without requiring external network requests.

    Returns True only when:
    - model_name is an existing local directory, OR
    - the corresponding HF Hub cache folder has no incomplete blobs and contains
      a snapshot with config/modules metadata and model weight files.
    """
    if not model_name:
        return False

    local_path = Path(model_name)
    if local_path.is_dir():
        return True

    hub_cache = _get_hf_hub_cache_dir(cache_dir)
    repo_folder = hub_cache / f"models--{model_name.replace('/', '--')}"
    if not repo_folder.is_dir():
        return False

    blobs_dir = repo_folder / "blobs"
    if blobs_dir.is_dir():
        for blob in blobs_dir.iterdir():
            if blob.name.endswith(".incomplete"):
                return False

    snapshots_dir = repo_folder / "snapshots"
    if not snapshots_dir.is_dir():
        return False

    # Prefer the revision named in refs/main if present
    candidate_snapshots: list[Path] = []
    ref_main = repo_folder / "refs" / "main"
    if ref_main.is_file():
        try:
            rev = ref_main.read_text(encoding="utf-8").strip()
            if rev and (snapshots_dir / rev).is_dir():
                candidate_snapshots.append(snapshots_dir / rev)
        except OSError:
            pass

    for child in snapshots_dir.iterdir():
        if child.is_dir() and child not in candidate_snapshots:
            candidate_snapshots.append(child)

    weight_filenames = ("model.safetensors", "pytorch_model.bin", "tf_model.h5")
    for snap in candidate_snapshots:
        has_config = (snap / "config.json").exists() or (snap / "modules.json").exists()
        has_weights = any((snap / w).exists() for w in weight_filenames)
        if has_config and has_weights:
            return True

    return False


class FAQEmbedder:
    """
    Converts FAQ chunks into numerical embeddings
    using a Sentence Transformers model.
    """

    def __init__(
        self,
        model_name: str = "sentence-transformers/all-MiniLM-L6-v2",
        device: str = "cpu"
    ):
        offline_env = os.getenv("HF_HUB_OFFLINE")
        use_local_only = (offline_env == "1") or (
            offline_env != "0" and is_model_cached_locally(model_name)
        )

        supports_local_arg = False
        try:
            sig = inspect.signature(SentenceTransformer)
            supports_local_arg = "local_files_only" in sig.parameters
        except (TypeError, ValueError):
            supports_local_arg = False

        if use_local_only and supports_local_arg:
            try:
                self.model = SentenceTransformer(
                    model_name,
                    device=device,
                    local_files_only=True,
                )
                return
            except Exception as exc:
                if offline_env == "1":
                    raise
                logger.warning(
                    "Local embedding cache load failed (%s); falling back to online download.",
                    type(exc).__name__,
                )

        self.model = SentenceTransformer(
            model_name,
            device=device,
        )

    def embed_chunks(self, chunks: list[dict]) -> list[dict]:
        """
        Generate embeddings for FAQ chunks and
        attach them to their corresponding records.
        """

        if not chunks:
            return []

        texts = []

        for chunk in chunks:
            content = chunk.get("content", "")

            if not isinstance(content, str) or not content.strip():
                raise ValueError(
                    "Every chunk must contain non-empty text."
                )

            texts.append(content)

        embeddings = self.model.encode(
            texts,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False
        )

        if len(embeddings) != len(chunks):
            raise ValueError(
                "Number of embeddings does not match number of chunks."
            )

        embedded_chunks = []

        for chunk, embedding in zip(chunks, embeddings):
            embedded_chunks.append({
                **chunk,
                "embedding": embedding.tolist()
            })

        return embedded_chunks


    def embed_query(self, query: str) -> list[float]:
        """
        Convert a user query into a numerical embedding.
        """

        if not isinstance(query, str) or not query.strip():
            raise ValueError("Query must not be empty.")

        embedding = self.model.encode(
            query,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False
        )

        return embedding.tolist()

    
