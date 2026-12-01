"""Клиент sink (IRP-lite): чтение алертов, отправка вердиктов."""

from typing import Any, Optional

import httpx

from agent.config import Settings, get_settings


class SinkClient:
    def __init__(self, settings: Optional[Settings] = None):
        self._settings = settings or get_settings()
        self._client = httpx.Client(
            base_url=self._settings.sink_url.rstrip("/"),
            timeout=self._settings.http_timeout_s,
        )

    def get_alerts(self, limit: Optional[int] = None) -> list[dict[str, Any]]:
        """Последние алерты из alerts.jsonl стенда (новые в конце)."""
        response = self._client.get(
            "/alerts",
            params={"limit": limit or self._settings.alerts_page_limit},
        )
        response.raise_for_status()
        return response.json()

    def post_decision(self, verdict: dict[str, Any]) -> None:
        """Вердикт в формате стенда: incident_id, team, root_cause, confidence,
        evidence, actions."""
        response = self._client.post("/decisions", json=verdict)
        response.raise_for_status()

    def healthz(self) -> bool:
        try:
            return self._client.get("/healthz").status_code == 200
        except httpx.HTTPError:
            return False

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "SinkClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
