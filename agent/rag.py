"""RAG-ретривер: интерфейс + заглушка. Клетка E1 — RAG_ENABLED=false.

Реализация на Qdrant/Chroma (узел ВМ-4) появится в клетке E2; переключение —
только конфигом, узел графа при rag_enabled=false возвращает пустой контекст.
"""

from typing import Protocol

from agent.config import Settings


class Retriever(Protocol):
    def search(self, query: str, top_k: int) -> list[str]: ...


class NullRetriever:
    def search(self, query: str, top_k: int) -> list[str]:
        return []


def get_retriever(settings: Settings) -> Retriever:
    if settings.rag_enabled:
        raise NotImplementedError(
            "RAG_ENABLED=true, но реализация ретривера (E2) ещё не добавлена"
        )
    return NullRetriever()
