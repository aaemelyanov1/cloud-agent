"""Клиент Loki через Grafana datasource proxy (прямого порта Loki нет).

UID datasource резолвится по имени (по умолчанию "Loki") один раз и кэшируется.
Анонимный viewer в Grafana стенда включён, авторизация не требуется.
"""

from typing import Any, Optional

import httpx

from agent.config import Settings, get_settings


class LokiClient:
    def __init__(self, settings: Optional[Settings] = None):
        self._settings = settings or get_settings()
        self._client = httpx.Client(
            base_url=self._settings.grafana_url.rstrip("/"),
            timeout=self._settings.http_timeout_s,
        )
        self._datasource_uid: Optional[str] = None

    def query_range(
        self,
        query: str,
        start_ns: int,
        end_ns: int,
        limit: int = 200,
        direction: str = "backward",
    ) -> list[dict[str, Any]]:
        """LogQL range-запрос; возвращает уплощённый список записей
        {ts_ns, line, labels}."""
        data = self._get(
            "/loki/api/v1/query_range",
            {
                "query": query,
                "start": str(start_ns),
                "end": str(end_ns),
                "limit": str(limit),
                "direction": direction,
            },
        )
        return self._flatten(data)

    def healthy(self) -> bool:
        try:
            self._resolve_uid()
            return True
        except (httpx.HTTPError, RuntimeError, KeyError):
            return False

    def _resolve_uid(self) -> str:
        if self._datasource_uid is None:
            response = self._client.get(
                f"/api/datasources/name/{self._settings.loki_datasource_name}"
            )
            response.raise_for_status()
            self._datasource_uid = response.json()["uid"]
        return self._datasource_uid

    def _get(self, loki_path: str, params: dict[str, str]) -> dict[str, Any]:
        uid = self._resolve_uid()
        response = self._client.get(
            f"/api/datasources/proxy/uid/{uid}{loki_path}", params=params
        )
        response.raise_for_status()
        data = response.json()
        if data.get("status") != "success":
            raise RuntimeError(f"Loki error: {data}")
        return data

    @staticmethod
    def _flatten(data: dict[str, Any]) -> list[dict[str, Any]]:
        records = []
        for stream in data.get("data", {}).get("result", []):
            labels = stream.get("stream", {})
            for ts_ns, line in stream.get("values", []):
                records.append({"ts_ns": int(ts_ns), "line": line, "labels": labels})
        records.sort(key=lambda record: record["ts_ns"])
        return records

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "LokiClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
