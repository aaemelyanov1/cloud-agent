"""Сбор телеметрии: log_agent (Loki) и context_agent (Prometheus).

Данные собираются детерминированно, LLM только суммаризирует — так evidence
остаются привязанными к реальной телеметрии окна инцидента.
"""

import logging

from agent.events import emit
from agent.nodes.common import llm_client, loki_client, prom_client
from agent.prompts import CONTEXT_AGENT_SYSTEM, LOG_AGENT_SYSTEM
from agent.state import IncidentState

logger = logging.getLogger(__name__)

MAX_LOG_LINES = 40
MAX_LINE_LEN = 300

# (название, PromQL, порог, направление, норма текстом) — срез метрик,
# покрывающий все четыре команды. Проверка порогов — код, а не LLM:
# слабая модель склонна «подгонять» нормы под увиденные числа.
METRIC_QUERIES = [
    ("error_rate_api_5xx", 'sum(rate(http_requests_total{status=~"5.."}[2m])) / sum(rate(http_requests_total[2m]))', 0.05, "above", "норма < 0.05"),
    ("p95_checkout_s", 'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{path="/checkout"}[2m])) by (le))', 1.0, "above", "норма < 1с"),
    ("db_pool_usage", "max(db_pool_in_use / db_pool_size)", 0.5, "above", "норма < 0.5"),
    ("db_pool_waiting", "max(db_pool_requests_waiting)", 0, "above", "норма = 0"),
    ("pg_backends", 'sum(pg_stat_database_numbackends{datname="shop"})', 40, "above", "норма < 40"),
    ("orders_queue_length", "max(orders_queue_length)", 50, "above", "норма < 50"),
    ("worker_cpu_cores", 'max(rate(process_cpu_seconds_total{job="worker"}[1m]))', 0.5, "above", "норма < 0.5"),
    ("worker_rss_bytes", 'max(process_resident_memory_bytes{job="worker"})', 300_000_000, "above", "норма < 300МБ"),
    ("cache_p95_s", "histogram_quantile(0.95, sum(rate(cache_operation_duration_seconds_bucket[2m])) by (le))", 0.2, "above", "норма < 0.2с"),
    ("up_min_by_job", "min by (job) (up)", 1, "below", "норма = 1"),
]


def _violation(value: float, threshold: float, direction: str) -> bool:
    return value > threshold if direction == "above" else value < threshold


def log_agent(state: IncidentState) -> dict:
    iid = state.get("incident_id")
    emit("stage", incident_id=iid, stage="log_agent", status="started")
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
        emit("stage", incident_id=iid, stage="log_agent", status="finished",
             detail="Loki недоступен")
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
        emit("stage", incident_id=iid, stage="log_agent", status="finished",
             detail="Ошибок в логах нет")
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
    emit("stage", incident_id=iid, stage="log_agent", status="finished",
         detail=result.content, extra={"log_samples": samples[:10]})
    return {"log_findings": result.content, "log_samples": samples}


def context_agent(state: IncidentState) -> dict:
    iid = state.get("incident_id")
    emit("stage", incident_id=iid, stage="context_agent", status="started")
    window = state["window"]
    first_alert = window.get("first_alert", window["start"])
    rows = []
    anomalous = []
    for name, expr, threshold, direction, norm in METRIC_QUERIES:
        try:
            series = prom_client().query_range(
                expr, window["start"], window["end"], step="30s"
            )
        except Exception as exc:
            logger.warning("context_agent: запрос %s упал: %s", name, exc)
            rows.append(f"{name}: ошибка запроса")
            continue
        points = [(float(t), float(v)) for s in series for t, v in s["values"]
                  if v != "NaN"]
        if not points:
            rows.append(f"{name}: нет данных")
            continue
        # Алерты срабатывают на 1-3 мин позже начала поломки, поэтому честный
        # формат — динамика: значение в начале окна, пик с меткой времени
        # относительно первого алерта, значение в конце.
        first_t, first_v = points[0]
        peak_t, peak_v = max(points, key=lambda p: p[1])
        last_v = points[-1][1]
        offset = int(peak_t - first_alert)
        when = (f"за {-offset}с до алерта" if offset < 0
                else f"+{offset}с после алерта")
        flags = []
        if _violation(peak_v, threshold, direction):
            flags.append(f"АНОМАЛИЯ на пике ({norm})")
        if _violation(last_v, threshold, direction):
            flags.append("аномалия в конце окна")
        if flags:
            anomalous.append(name)
        suffix = f"  <<< {', '.join(flags)}" if flags else ""
        rows.append(f"{name}: старт {first_v:.4g} | пик {peak_v:.4g} ({when}) | "
                    f"конец {last_v:.4g}{suffix}")
    header = ("Аномальные метрики (проверено кодом по порогам): "
              + (", ".join(anomalous) if anomalous else "нет"))
    table = header + "\n" + "\n".join(rows)

    result = llm_client().chat(
        role="context_agent",
        messages=[
            {"role": "system", "content": CONTEXT_AGENT_SYSTEM},
            {"role": "user", "content": "Метрики за окно инцидента:\n" + table},
        ],
        max_tokens=800,
    )
    emit("stage", incident_id=iid, stage="context_agent", status="finished",
         detail=result.content, extra={"context_table": table})
    return {"context_findings": result.content, "context_table": table}
