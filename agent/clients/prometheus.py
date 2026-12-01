"""Клиент Prometheus HTTP API: instant/range запросы и активные алерты."""

from typing import Any, Optional

import httpx

from agent.config import Settings, get_settings


class PrometheusClient:
    def __init__(self, settings: Optional[Settings] = None):
        self._settings = settings or get_settings()
        self._client = httpx.Client(
            base_url=self._settings.prometheus_url.rstrip("/"),
            timeout=self._settings.http_timeout_s,
        )

    def query(self, expr: str, time: Optional[float] = None) -> list[dict[str, Any]]:
        """Instant-запрос; возвращает список series из data.result."""
        params: dict[str, Any] = {"query": expr}
        if time is not None:
            params["time"] = time
        data = self._get("/api/v1/query", params)
        return data["data"]["result"]

    def query_range(
        self, expr: str, start: float, end: float, step: str = "15s"
    ) -> list[dict[str, Any]]:
        """Range-запрос за окно [start, end] (unix seconds)."""
        data = self._get(
            "/api/v1/query_range",
            {"query": expr, "start": start, "end": end, "step": step},
        )
        return data["data"]["result"]

    def alerts(self) -> list[dict[str, Any]]:
        """Активные (pending/firing) алерты Prometheus."""
        data = self._get("/api/v1/alerts", {})
        return data["data"]["alerts"]

    def healthy(self) -> bool:
        try:
            response = self._client.get("/-/ready")
            return response.status_code == 200
        except httpx.HTTPError:
            return False

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        response = self._client.get(path, params=params)
        response.raise_for_status()
        data = response.json()
        if data.get("status") != "success":
            raise RuntimeError(f"Prometheus error: {data.get('error', data)}")
        return data

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "PrometheusClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
