"""RAG-ретривер: Qdrant (клетка E2) или Null-заглушка (клетка E1).

Qdrant опрашивается по REST через httpx (конвенция проекта), embeddings —
через тот же LLM-провайдер-слой (LLMClient.embed), поэтому переезд на
другую модель/LiteLLM затрагивает и RAG автоматически.
"""

import logging
from typing import Optional, Protocol

import httpx

from agent.config import Settings, get_settings

logger = logging.getLogger(__name__)


class Retriever(Protocol):
    def search(self, query: str, top_k: int) -> list[str]: ...


class NullRetriever:
    """Клетка E1: RAG выключен, контекст пуст."""

    def search(self, query: str, top_k: int) -> list[str]:
        return []


class QdrantRetriever:
    """Семантический поиск по корпусу runbooks/постмортемов в Qdrant."""

    def __init__(self, settings: Optional[Settings] = None):
        self._settings = settings or get_settings()
        self._http = httpx.Client(
            base_url=self._settings.rag_qdrant_url.rstrip("/"),
            timeout=self._settings.http_timeout_s,
        )
        self._llm = None  # лениво: LLMClient нужен только для embeddings

    def _embed(self, text: str) -> list[float]:
        if self._llm is None:
            from agent.llm import LLMClient
            self._llm = LLMClient(self._settings)
        return self._llm.embed([text])[0]

    def search(self, query: str, top_k: int) -> list[str]:
        vector = self._embed(query)
        response = self._http.post(
            f"/collections/{self._settings.rag_collection}/points/search",
            json={"vector": vector, "limit": top_k, "with_payload": True},
        )
        response.raise_for_status()
        results = response.json().get("result", [])
        chunks = []
        for item in results:
            payload = item.get("payload") or {}
            text = payload.get("text", "")
            source = payload.get("source", "?")
            if text:
                chunks.append(f"[{source}, score={item.get('score', 0):.2f}]\n{text}")
        logger.info("RAG: %d чанков по запросу (%d символов)",
                    len(chunks), len(query))
        return chunks


def get_retriever(settings: Settings) -> Retriever:
    if settings.rag_enabled:
        return QdrantRetriever(settings)
    return NullRetriever()
