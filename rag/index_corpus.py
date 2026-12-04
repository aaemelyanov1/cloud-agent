"""Индексация корпуса rag/corpus/ в Qdrant.

Чанкинг — по заголовкам markdown (## ...), каждый чанк получает префикс
с именем документа. Embeddings — через LLM-провайдер (LLMClient.embed),
коллекция пересоздаётся целиком: индексация идемпотентна.

Запуск: python rag/index_corpus.py [--corpus-dir rag/corpus]
Перед запуском: docker compose -f docker-compose.rag.yml up -d
"""

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import httpx  # noqa: E402

from agent.config import get_settings  # noqa: E402
from agent.llm import LLMClient  # noqa: E402

EMBED_BATCH = 8


def chunk_markdown(path: Path) -> list[dict]:
    """Режет документ по заголовкам ## / #; префикс — имя документа."""
    text = path.read_text(encoding="utf-8")
    title = path.stem
    sections = re.split(r"(?m)^(#{1,2} .+)$", text)
    chunks = []
    current_header = ""
    for part in sections:
        part = part.strip()
        if not part:
            continue
        if part.startswith("#"):
            current_header = part.lstrip("# ").strip()
            continue
        body = f"{title} — {current_header}\n{part}" if current_header else part
        chunks.append({"source": path.name, "section": current_header, "text": body})
    return chunks


def recreate_collection(http: httpx.Client, name: str, vector_size: int) -> None:
    http.delete(f"/collections/{name}")  # 404 на отсутствующей — нормально
    response = http.put(
        f"/collections/{name}",
        json={"vectors": {"size": vector_size, "distance": "Cosine"}},
    )
    response.raise_for_status()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus-dir", default="rag/corpus")
    args = parser.parse_args()

    settings = get_settings()
    corpus_dir = Path(args.corpus_dir)
    files = sorted(corpus_dir.glob("*.md"))
    if not files:
        print(f"корпус пуст: {corpus_dir}")
        return 1

    chunks = [chunk for path in files for chunk in chunk_markdown(path)]
    print(f"документов: {len(files)}, чанков: {len(chunks)}")

    with LLMClient(settings) as llm, httpx.Client(
        base_url=settings.rag_qdrant_url.rstrip("/"), timeout=120
    ) as http:
        print(f"эмбеддинги через {settings.llm_embed_model}...")
        vectors: list[list[float]] = []
        for i in range(0, len(chunks), EMBED_BATCH):
            batch = [c["text"] for c in chunks[i : i + EMBED_BATCH]]
            vectors.extend(llm.embed(batch))
            print(f"  {min(i + EMBED_BATCH, len(chunks))}/{len(chunks)}")

        recreate_collection(http, settings.rag_collection, len(vectors[0]))
        points = [
            {"id": idx, "vector": vector,
             "payload": {"source": c["source"], "section": c["section"],
                         "text": c["text"]}}
            for idx, (c, vector) in enumerate(zip(chunks, vectors))
        ]
        response = http.put(
            f"/collections/{settings.rag_collection}/points",
            json={"points": points},
        )
        response.raise_for_status()

    print(f"коллекция '{settings.rag_collection}': {len(points)} точек, "
          f"размерность {len(vectors[0])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
