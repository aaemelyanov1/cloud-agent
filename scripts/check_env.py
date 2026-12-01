"""Проверка среды агента: LLM-endpoint, sink, Prometheus, Grafana/Loki.

Запуск: python scripts/check_env.py
Выход: таблица статусов; код возврата 1, если хотя бы одна проверка упала.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import httpx  # noqa: E402

from agent.clients.loki import LokiClient  # noqa: E402
from agent.clients.prometheus import PrometheusClient  # noqa: E402
from agent.clients.sink import SinkClient  # noqa: E402
from agent.config import get_settings  # noqa: E402


def check_llm(settings) -> tuple[bool, str]:
    try:
        response = httpx.get(
            f"{settings.llm_base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            timeout=settings.http_timeout_s,
        )
        response.raise_for_status()
        models = [item["id"] for item in response.json().get("data", [])]
        if settings.llm_model in models:
            return True, f"модель {settings.llm_model} доступна"
        return False, f"модели {settings.llm_model} нет; есть: {', '.join(models)}"
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return False, f"{settings.llm_base_url}: {exc}"


def check_sink(settings) -> tuple[bool, str]:
    with SinkClient(settings) as sink:
        if sink.healthz():
            return True, f"{settings.sink_url} жив, алертов в ленте: " \
                         f"{len(sink.get_alerts(limit=100))}"
        return False, f"{settings.sink_url} недоступен (стенд поднят?)"


def check_prometheus(settings) -> tuple[bool, str]:
    with PrometheusClient(settings) as prom:
        if not prom.healthy():
            return False, f"{settings.prometheus_url} не ready"
        up = prom.query("up")
        targets = {s["metric"].get("job", "?"): s["value"][1] for s in up}
        down = [job for job, value in targets.items() if value != "1"]
        if down:
            return False, f"ready, но цели down: {', '.join(sorted(down))}"
        return True, f"ready, целей up: {len(targets)}"


def check_loki(settings) -> tuple[bool, str]:
    with LokiClient(settings) as loki:
        if loki.healthy():
            return True, (f"Grafana {settings.grafana_url}, datasource "
                          f"'{settings.loki_datasource_name}' резолвится")
        return False, (f"datasource '{settings.loki_datasource_name}' недоступен "
                       f"(профили logs/ui подняты?)")


def main() -> int:
    settings = get_settings()
    checks = [
        ("LLM", check_llm),
        ("sink", check_sink),
        ("Prometheus", check_prometheus),
        ("Grafana/Loki", check_loki),
    ]
    failed = 0
    for name, check in checks:
        ok, detail = check(settings)
        print(f"{'OK ' if ok else 'FAIL'}  {name:14s} {detail}")
        failed += 0 if ok else 1
    if failed:
        print(f"\n{failed} из {len(checks)} проверок не прошло")
        return 1
    print("\nСреда готова")
    return 0


if __name__ == "__main__":
    sys.exit(main())
