"""LlamaIndex retrieval over the policy corpus, backed by Pinecone.

Policies are embedded with Gemini ``text-embedding-004`` and stored in a
Pinecone serverless index. The index is created on first run and
re-upserted only when empty or when ``PINECONE_REINDEX=true`` is set, so
restarts are cheap.

Retrieval is a two-stage pipeline: a wider vector recall (``fetch_k``)
followed by an LLM reranker that reorders by direct relevance to the
email under classification. The reranker uses the same Gemini model
already wired into ``Settings.llm`` — no extra dependency.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


log = logging.getLogger(__name__)


# Gemini gemini-embedding-001 produces 3072-dim vectors by default.
EMBED_DIM = 3072


@dataclass
class RetrievedPolicy:
    policy_id: str
    policy_title: str
    similarity_score: float
    excerpt: str


class PolicyIndex:
    def __init__(
        self,
        policies_dir: str | Path,
        *,
        top_k: int = 5,
        fetch_k: int | None = None,
        rerank: bool | None = None,
    ) -> None:
        self.policies_dir = Path(policies_dir)
        self.top_k = top_k

        env_fetch_k = os.environ.get("RERANK_FETCH_K")
        if fetch_k is not None:
            self.fetch_k = fetch_k
        elif env_fetch_k:
            self.fetch_k = max(top_k, int(env_fetch_k))
        else:
            self.fetch_k = top_k * 2

        if rerank is None:
            rerank = os.environ.get("RERANK_ENABLED", "true").lower() != "false"
        self.rerank = rerank

        self._index: Any = None
        self._titles: dict[str, str] = {}

    def build(self) -> None:
        # Heavy imports are deferred so importing this module is cheap and
        # safe in test environments without llama_index / pinecone installed.
        from llama_index.core import (
            Settings,
            SimpleDirectoryReader,
            StorageContext,
            VectorStoreIndex,
        )
        from llama_index.embeddings.gemini import GeminiEmbedding
        from llama_index.llms.gemini import Gemini
        from llama_index.vector_stores.pinecone import PineconeVectorStore
        from pinecone import Pinecone, ServerlessSpec

        gemini_key = os.environ["GEMINI_API_KEY"]
        pinecone_key = os.environ["PINECONE_API_KEY"]
        index_name = os.environ.get("PINECONE_INDEX_NAME", "dlp-policies")
        cloud = os.environ.get("PINECONE_CLOUD", "aws")
        region = os.environ.get("PINECONE_REGION", "us-east-1")
        force_reindex = os.environ.get("PINECONE_REINDEX", "").lower() == "true"

        Settings.embed_model = GeminiEmbedding(
            model_name="models/gemini-embedding-001", api_key=gemini_key
        )
        Settings.llm = Gemini(model="models/gemini-2.5-flash", api_key=gemini_key)

        if not self.policies_dir.exists():
            raise FileNotFoundError(f"Policies dir not found: {self.policies_dir}")

        for path in self.policies_dir.glob("*.md"):
            self._titles[path.stem] = self._extract_title(path)

        pc = Pinecone(api_key=pinecone_key)

        existing = {ix["name"] for ix in pc.list_indexes()}
        if index_name not in existing:
            log.info("pinecone_creating_index", extra={"index_name": index_name})
            pc.create_index(
                name=index_name,
                dimension=EMBED_DIM,
                metric="cosine",
                spec=ServerlessSpec(cloud=cloud, region=region),
            )

        pinecone_index = pc.Index(index_name)
        vector_store = PineconeVectorStore(pinecone_index=pinecone_index)

        stats = pinecone_index.describe_index_stats()
        vector_count = int(stats.get("total_vector_count", 0) or 0)
        needs_upsert = force_reindex or vector_count == 0

        if needs_upsert:
            log.info(
                "policy_index_upserting",
                extra={
                    "policies_dir": str(self.policies_dir),
                    "force_reindex": force_reindex,
                    "existing_vectors": vector_count,
                },
            )
            if force_reindex and vector_count > 0:
                pinecone_index.delete(delete_all=True)

            documents = SimpleDirectoryReader(str(self.policies_dir)).load_data()
            for doc in documents:
                file_name = doc.metadata.get("file_name", "")
                stem = Path(file_name).stem
                doc.metadata["policy_id"] = stem
                doc.metadata["policy_title"] = self._titles.get(stem, stem)

            storage_context = StorageContext.from_defaults(vector_store=vector_store)
            self._index = VectorStoreIndex.from_documents(
                documents, storage_context=storage_context
            )
            log.info("policy_index_ready", extra={"document_count": len(documents)})
        else:
            log.info(
                "policy_index_attached_existing",
                extra={"index_name": index_name, "vector_count": vector_count},
            )
            self._index = VectorStoreIndex.from_vector_store(vector_store)

    @staticmethod
    def _extract_title(path: Path) -> str:
        try:
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("#"):
                        return line.lstrip("#").strip()
        except OSError:
            pass
        return path.stem.replace("_", " ").title()

    def retrieve(self, query: str) -> list[RetrievedPolicy]:
        if self._index is None:
            raise RuntimeError("PolicyIndex.build() must be called first")

        recall_k = self.fetch_k if self.rerank else self.top_k
        retriever = self._index.as_retriever(similarity_top_k=recall_k)
        nodes = retriever.retrieve(query)

        if self.rerank and len(nodes) > self.top_k:
            nodes = self._rerank(query, nodes)
        elif len(nodes) > self.top_k:
            nodes = nodes[: self.top_k]

        out: list[RetrievedPolicy] = []
        for n in nodes:
            meta = n.node.metadata or {}
            policy_id = meta.get("policy_id") or Path(meta.get("file_name", "")).stem or "unknown"
            title = meta.get("policy_title") or self._titles.get(policy_id, policy_id)
            raw = float(n.score) if n.score is not None else 0.0
            # LLMRerank returns scores on a 1-10 scale; vector recall returns
            # cosine similarity in [0,1]. Normalize both into [0,1].
            score = raw / 10.0 if raw > 1.0 else raw
            score = max(0.0, min(1.0, score))
            out.append(
                RetrievedPolicy(
                    policy_id=policy_id,
                    policy_title=title,
                    similarity_score=score,
                    excerpt=n.node.get_content().strip()[:1000],
                )
            )
        return out

    def _rerank(self, query: str, nodes: list[Any]) -> list[Any]:
        try:
            from llama_index.core.postprocessor import LLMRerank
        except ImportError:
            log.warning("llm_rerank_unavailable_falling_back_to_vector_order")
            return nodes[: self.top_k]

        try:
            reranker = LLMRerank(
                top_n=self.top_k,
                choice_batch_size=max(self.fetch_k, self.top_k),
            )
            return reranker.postprocess_nodes(nodes, query_str=query)
        except Exception:  # noqa: BLE001
            # The LLM call can fail (rate limit, parse error). Falling back
            # to vector order is preferable to dropping the classification.
            log.exception("llm_rerank_failed_falling_back_to_vector_order")
            return nodes[: self.top_k]
