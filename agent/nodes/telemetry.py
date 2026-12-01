"""Сбор телеметрии: log_agent (Loki) и context_agent (Prometheus).

Данные собираются детерминированно, LLM только суммаризирует — так evidence
остаются привязанными к реальной телеметрии окна инцидента.
"""

import logging

from agent.nodes.common import llm_client, loki_client, prom_client
from agent.prompts import CONTEXT_AGENT_SYSTEM, LOG_AGENT_SYSTEM
from agent.state import IncidentState

logger = logging.getLogger(__name__)

MAX_LOG_LINES = 40
MAX_LINE_LEN = 300

# (название, PromQL) — срез метрик, покрывающий все четыре команды
METRIC_QUERIES = [
    ("error_rate_api_5xx", 'sum(rate(http_requests_total{status=~"5.."}[2m])) / sum(rate(http_requests_total[2m]))'),
    ("p95_checkout_s", 'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{path="/checkout"}[2m])) by (le))'),
    ("db_pool_usage", "max(db_pool_in_use / db_pool_size)"),
    ("db_pool_waiting", "max(db_pool_requests_waiting)"),
    ("pg_backends", 'sum(pg_stat_database_numbackends{datname="shop"})'),
    ("orders_queue_length", "max(orders_queue_length)"),
    ("worker_cpu_cores", 'max(rate(process_cpu_seconds_total{job="worker"}[1m]))'),
    ("worker_rss_bytes", 'max(process_resident_memory_bytes{job="worker"})'),
    ("cache_p95_s", "histogram_quantile(0.95, sum(rate(cache_operation_duration_seconds_bucket[2m])) by (le))"),
    ("up_min_by_job", "min by (job) (up)"),
]


def log_agent(state: IncidentState) -> dict:
    window = state["window"]
    start_ns, end_ns = int(window["start"] * 1e9), int(window["end"] * 1e9)
    try:
        records = loki_client().query_range(
            '{service=~"api|worker"} | json | level="ERROR"',
            start_ns, end_ns, limit=MAX_LOG_LINES * 3,
        )
        if not records:  # fallback: не-json или нестандартный level
            records = loki_client().query_range(
                '{service=~"api|worker"} |~ "(?i)error|exception|traceback|timeout"',
                start_ns, end_ns, limit=MAX_LOG_LINES * 3,
            )
    except Exception as exc:  # телеметрия недоступна — не роняем пайплайн
        logger.warning("log_agent: Loki недоступен: %s", exc)
        return {"log_findings": "Логи недоступны (ошибка запроса к Loki).",
                "log_samples": [], "errors": [f"log_agent: {exc}"]}

    # равномерно прореживаем, чтобы увидеть начало и конец окна
    if len(records) > MAX_LOG_LINES:
        step = len(records) / MAX_LOG_LINES
        records = [records[int(i * step)] for i in range(MAX_LOG_LINES)]
    samples = [
        f"[{r['labels'].get('service', '?')}] {r['line'][:MAX_LINE_LEN]}"
        for r in records
    ]

    if not samples:
        return {"log_findings": "Ошибок в логах api/worker за окно инцидента нет.",
                "log_samples": []}

    result = llm_client().chat(
        role="log_agent",
        messages=[
            {"role": "system", "content": LOG_AGENT_SYSTEM},
            {"role": "user", "content": "Строки логов за окно инцидента:\n" + "\n".join(samples)},
        ],
        max_tokens=800,
    )
    return {"log_findings": result.content, "log_samples": samples}


def context_agent(state: IncidentState) -> dict:
    window = state["window"]
    rows = []
    for name, expr in METRIC_QUERIES:
        try:
            series = prom_client().query_range(
                expr, window["start"], window["end"], step="30s"
            )
        except Exception as exc:
            logger.warning("context_agent: запрос %s упал: %s", name, exc)
            rows.append(f"{name}: ошибка запроса")
            continue
        values = [float(v) for s in series for _, v in s["values"] if v != "NaN"]
        if not values:
            rows.append(f"{name}: нет данных")
            continue
        rows.append(f"{name}: пик {max(values):.4g}, в конце окна {values[-1]:.4g}")
    table = "\n".join(rows)

    result = llm_client().chat(
        role="context_agent",
        messages=[
            {"role": "system", "content": CONTEXT_AGENT_SYSTEM},
            {"role": "user", "content": "Метрики за окно инцидента:\n" + table},
        ],
        max_tokens=800,
    )
    return {"context_findings": result.content, "context_table": table}
