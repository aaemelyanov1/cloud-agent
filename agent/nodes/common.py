"""Общие зависимости узлов графа: ленивые синглтоны клиентов, парсинг JSON."""

import json
import re
from functools import lru_cache
from typing import Any, Optional

from agent.clients.loki import LokiClient
from agent.clients.prometheus import PrometheusClient
from agent.clients.sink import SinkClient
from agent.llm import LLMClient


@lru_cache
def llm_client() -> LLMClient:
    return LLMClient()


@lru_cache
def sink_client() -> SinkClient:
    return SinkClient()


@lru_cache
def prom_client() -> PrometheusClient:
    return PrometheusClient()


@lru_cache
def loki_client() -> LokiClient:
    return LokiClient()


def extract_json(text: str) -> Optional[dict[str, Any]]:
    """Достаёт первый JSON-объект из ответа LLM (с переживанием markdown-обёрток)."""
    candidate = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", candidate, re.DOTALL)
    if fence:
        candidate = fence.group(1)
    else:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end <= start:
            return None
        candidate = candidate[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None
