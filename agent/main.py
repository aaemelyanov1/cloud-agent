"""Главный цикл агента: pull-модель поверх sink.

Опрашивает GET /alerts, копит новые firing-алерты в «дело инцидента»,
по истечении окна сбора запускает граф и пишет транскрипт в logs/incidents.jsonl.

Запуск: python -m agent.main
"""

import json
import logging
import sys
import time
import uuid
from pathlib import Path

from agent.clients.sink import SinkClient
from agent.config import get_settings
from agent.events import emit, init_bus
from agent.graph import build_graph
from agent.web import start_web

logger = logging.getLogger("agent.main")


def alert_key(alert: dict) -> str:
    labels = alert.get("labels") or {}
    return f"{labels.get('alertname')}|{alert.get('startsAt')}|{alert.get('status')}"


class IncidentLoop:
    def __init__(self):
        self.settings = get_settings()
        self.sink = SinkClient(self.settings)
        self.graph = build_graph(self.settings)
        self.seen: set[str] = set()
        self.pending: list[dict] = []
        self.pending_since: float | None = None
        self.last_verdict_at: float | None = None
        self.transcript_path = Path(self.settings.log_dir) / "incidents.jsonl"

    def mark_baseline(self) -> None:
        """Все алерты, пришедшие до старта агента, не считаем новыми."""
        for alert in self.sink.get_alerts(self.settings.alerts_page_limit):
            self.seen.add(alert_key(alert))
        logger.info("baseline: помечено %d старых алертов", len(self.seen))

    def poll_once(self) -> None:
        alerts = self.sink.get_alerts(self.settings.alerts_page_limit)
        latest: dict[str, dict] = {}  # (alertname|startsAt) -> последняя запись
        for alert in alerts:
            labels = alert.get("labels") or {}
            base = f"{labels.get('alertname')}|{alert.get('startsAt')}"
            latest[base] = alert  # записи идут по времени — последняя побеждает
            key = alert_key(alert)
            if key in self.seen:
                continue
            self.seen.add(key)
            if alert.get("status") != "firing":
                continue
            if not self.pending:
                self.pending_since = time.time()
            self.pending.append(alert)
            name = labels.get("alertname")
            logger.info("новый firing-алерт: %s (в деле: %d)", name, len(self.pending))

        if (self.pending and self.pending_since is not None
                and time.time() - self.pending_since >= self.settings.incident_collect_s):
            self.run_pipeline()
            return

        # Алерты всё ещё firing спустя cooldown после вердикта — под непрерывно
        # горящим алертом мог начаться новый инцидент: расследуем заново.
        # «Горящий» = ПОСЛЕДНЯЯ запись по (alertname, startsAt) имеет status
        # firing; иначе старые firing-записи (давно resolved) собирались бы
        # в гигантское фантомное досье.
        firing_now = {k: a for k, a in latest.items()
                      if a.get("status") == "firing"}
        if (not self.pending and firing_now
                and self.last_verdict_at is not None
                and time.time() - self.last_verdict_at
                >= self.settings.reinvestigate_cooldown_s):
            names = [(a.get("labels") or {}).get("alertname")
                     for a in firing_now.values()]
            logger.info("cooldown истёк, всё ещё firing: %s — повторное расследование",
                        names)
            self.pending = list(firing_now.values())
            self.run_pipeline()

    def run_pipeline(self) -> None:
        alerts, self.pending = self.pending, []
        self.pending_since = None
        self.last_verdict_at = time.time()  # и при сбое — чтобы не было шторма ретраев
        incident_id = uuid.uuid4().hex[:8]
        started = time.time()
        logger.info("инцидент %s: запуск графа по %d алертам", incident_id, len(alerts))
        emit("incident_opened", incident_id=incident_id,
             alerts=[(a.get("labels") or {}).get("alertname") for a in alerts])
        try:
            final = self.graph.invoke(
                {"incident_id": incident_id, "alerts": alerts})
        except Exception as exc:
            logger.exception("инцидент %s: граф упал", incident_id)
            emit("incident_closed", incident_id=incident_id,
                 elapsed_s=round(time.time() - started, 1), error=str(exc))
            return
        elapsed = time.time() - started
        verdict = final.get("verdict", {})
        logger.info("инцидент %s: вердикт за %.1fс: team=%s confidence=%s",
                    incident_id, elapsed, verdict.get("team"),
                    verdict.get("confidence"))
        emit("incident_closed", incident_id=incident_id,
             elapsed_s=round(elapsed, 1), errors=final.get("errors"))
        self._write_transcript(incident_id, started, elapsed, final)

    def _write_transcript(self, incident_id: str, started: float,
                          elapsed: float, final: dict) -> None:
        record = {
            "incident_id": incident_id,
            "started": started,
            "elapsed_s": round(elapsed, 1),
            "alerts": [(a.get("labels") or {}).get("alertname")
                       for a in final.get("alerts", [])],
            "passport": final.get("passport"),
            "context_table": final.get("context_table"),
            "context_findings": final.get("context_findings"),
            "log_findings": final.get("log_findings"),
            "opinions": final.get("opinions"),
            "verdict": final.get("verdict"),
            "errors": final.get("errors"),
        }
        self.transcript_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.transcript_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def run(self) -> None:
        logger.info("агент запущен: sink=%s, poll=%.0fс, окно сбора=%.0fс, RAG=%s",
                    self.settings.sink_url, self.settings.poll_interval_s,
                    self.settings.incident_collect_s, self.settings.rag_enabled)
        init_bus()
        if self.settings.ui_enabled:
            start_web(self.settings)
        self.mark_baseline()
        self.last_verdict_at = time.time()  # старт — точка отсчёта cooldown
        while True:
            try:
                self.poll_once()
            except KeyboardInterrupt:
                raise
            except Exception:
                logger.exception("ошибка итерации поллинга")
            time.sleep(self.settings.poll_interval_s)


def main() -> int:
    settings = get_settings()
    Path(settings.log_dir).mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    try:
        IncidentLoop().run()
    except KeyboardInterrupt:
        logger.info("остановлено пользователем")
    return 0


if __name__ == "__main__":
    sys.exit(main())
