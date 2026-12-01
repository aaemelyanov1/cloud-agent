"""LLM-клиент: только OpenAI-compatible HTTP API, без SDK провайдеров.

Каждый вызов логируется в logs/llm_calls.jsonl — это метрики стоимости
(токены, латентность) и основа воспроизводимости, не привязанная к провайдеру.
"""

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import httpx

from agent.config import Settings, get_settings

logger = logging.getLogger(__name__)


@dataclass
class ChatResult:
    content: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0
    request_id: str = ""
    raw: dict = field(default_factory=dict)


class LLMError(RuntimeError):
    pass


class LLMClient:
    """Тонкий клиент над POST {base_url}/chat/completions и /embeddings."""

    def __init__(self, settings: Optional[Settings] = None):
        self._settings = settings or get_settings()
        self._client = httpx.Client(
            base_url=self._settings.llm_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {self._settings.llm_api_key}"},
            timeout=self._settings.llm_timeout_s,
        )
        log_dir = Path(self._settings.log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._log_path = log_dir / "llm_calls.jsonl"
        self._log_lock = threading.Lock()

    def chat(
        self,
        role: str,
        messages: list[dict[str, str]],
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        response_format: Optional[dict[str, Any]] = None,
        reasoning_effort: Optional[str] = None,
    ) -> ChatResult:
        """Один вызов chat completions с ретраями и протоколированием."""
        request_id = uuid.uuid4().hex[:12]
        payload: dict[str, Any] = {
            "model": self._settings.llm_model,
            "messages": messages,
            "temperature": (
                self._settings.llm_temperature if temperature is None else temperature
            ),
            "stream": False,
        }
        effort = (
            self._settings.llm_reasoning_effort
            if reasoning_effort is None
            else reasoning_effort
        )
        if effort:
            payload["reasoning_effort"] = effort
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if response_format is not None:
            payload["response_format"] = response_format

        last_error: Optional[Exception] = None
        for attempt in range(self._settings.llm_max_retries + 1):
            started = time.monotonic()
            try:
                response = self._client.post("/chat/completions", json=payload)
                response.raise_for_status()
                data = response.json()
                result = self._parse(data, request_id, started)
                self._log_call(role, request_id, result, attempt, error=None)
                return result
            except (httpx.HTTPError, KeyError, IndexError, json.JSONDecodeError) as exc:
                last_error = exc
                logger.warning(
                    "LLM %s: попытка %d не удалась: %s", role, attempt + 1, exc
                )
        self._log_call(role, request_id, None, self._settings.llm_max_retries,
                       error=str(last_error))
        raise LLMError(f"LLM call failed after retries: {last_error}")

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embeddings через тот же провайдер-слой (для RAG)."""
        response = self._client.post(
            "/embeddings",
            json={"model": self._settings.llm_embed_model, "input": texts},
        )
        response.raise_for_status()
        data = response.json()
        return [item["embedding"] for item in data["data"]]

    def _parse(self, data: dict, request_id: str, started: float) -> ChatResult:
        choice = data["choices"][0]
        usage = data.get("usage") or {}
        return ChatResult(
            content=choice["message"]["content"] or "",
            model=data.get("model", self._settings.llm_model),
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            latency_s=round(time.monotonic() - started, 3),
            request_id=request_id,
            raw=data,
        )

    def _log_call(
        self,
        role: str,
        request_id: str,
        result: Optional[ChatResult],
        attempt: int,
        error: Optional[str],
    ) -> None:
        record = {
            "ts": time.time(),
            "request_id": request_id,
            "role": role,
            "model": self._settings.llm_model,
            "provider": self._settings.llm_provider,
            "attempt": attempt,
            "prompt_tokens": result.prompt_tokens if result else None,
            "completion_tokens": result.completion_tokens if result else None,
            "latency_s": result.latency_s if result else None,
            "error": error,
        }
        with self._log_lock:
            with open(self._log_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "LLMClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
