"""Phase 1: FAISS Semantic Cache.

Stores embedding vectors of previously graded student answers.
Given a new answer, checks if a sufficiently similar result (>0.96)
already exists, avoiding redundant LLM calls.

v3.0 async refactor: embedding API calls use shared httpx.AsyncClient.
"""

import hashlib
from typing import Optional

import numpy as np

from config_loader import get_config
from logger import sys_logger
from schemas import CacheEntry
from http_client import get_client, get_semaphore


class SemanticCache:
    """FAISS-backed semantic cache for graded student answers.

    Uses the same embedding model as the RAG engine via the shared httpx client.
    """

    def __init__(self, dim: int = 1024):
        self.dim = dim
        self._entries: dict[str, CacheEntry] = {}  # vector_id -> CacheEntry
        self._index = None  # Lazy-init FAISS index
        self._vectors: list[np.ndarray] = []
        self._ids: list[str] = []  # vector_id parallel to _vectors
        self._http = get_client()
        self._sem = get_semaphore()
        cfg = get_config()
        self._embedding_model = cfg.embedding_model

    @property
    def size(self) -> int:
        return len(self._entries)

    def _ensure_index(self):
        """Lazy-init FAISS index on first use."""
        if self._index is not None:
            return
        try:
            import faiss
            self._index = faiss.IndexFlatIP(self.dim)  # Inner product (cosine for normalized)
        except ImportError:
            sys_logger.warning("faiss-cpu 未安装，语义缓存功能不可用")
            self._index = False  # Sentinel for "not available"

    def _text_hash(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    async def embed(self, text: str) -> np.ndarray | None:
        """Embed text using the configured embedding model via shared httpx client."""
        payload = {
            "model": self._embedding_model,
            "input": [text],
        }
        async with self._sem:
            try:
                resp = await self._http.post("/embeddings", json=payload)
                resp.raise_for_status()
                data = resp.json()
                vec = np.array(data["data"][0]["embedding"], dtype=np.float32)
                norm = np.linalg.norm(vec)
                if norm > 0:
                    vec = vec / norm
                return vec
            except Exception as e:
                sys_logger.error(f"Embedding 失败: {e}")
                return None

    async def query(self, text: str, question_id: str, threshold: float | None = None) -> CacheEntry | None:
        """Check if a semantically similar answer has been cached.

        Returns the cached entry if similarity > threshold, else None.
        """
        if threshold is None:
            threshold = get_config().cache_similarity_threshold
        self._ensure_index()
        if self._index is False or self._index is None:
            return None
        if self.size == 0:
            return None

        vec = await self.embed(text)
        if vec is None:
            return None

        vec = vec.reshape(1, -1)
        scores, indices = self._index.search(vec, 1)
        if len(indices) == 0 or indices[0][0] < 0:
            return None

        best_score = float(scores[0][0])
        best_idx = int(indices[0][0])
        if best_score < threshold:
            return None

        vid = self._ids[best_idx]
        entry = self._entries.get(vid)
        if entry and entry.question_id == question_id:
            sys_logger.info(f"语义缓存命中 (similarity={best_score:.4f}), vector_id={vid}")
            return entry
        return None

    async def store(
        self,
        text: str,
        question_id: str,
        pipeline_result: dict,
    ) -> str | None:
        """Store a graded result in the cache. Returns vector_id."""
        self._ensure_index()
        if self._index is False or self._index is None:
            return None

        vec = await self.embed(text)
        if vec is None:
            return None

        vid = self._text_hash(text)
        entry = CacheEntry(
            vector_id=vid,
            question_id=question_id,
            pipeline_result=pipeline_result,
        )

        self._entries[vid] = entry
        self._vectors.append(vec)
        self._ids.append(vid)

        import faiss
        if self._vectors:
            stacked = np.stack(self._vectors).astype(np.float32)
            self._index = faiss.IndexFlatIP(self.dim)
            self._index.add(stacked)

        return vid

    def clear(self):
        self._entries.clear()
        self._vectors.clear()
        self._ids.clear()
        self._index = None
