"""Intake: детерминированная нормализация алертов и паспорт инцидента.

Без LLM — нормализация и дедупликация должны быть воспроизводимыми.
"""

import datetime
import time

from agent.events import emit
from agent.state import IncidentState

PRE_WINDOW_S = 240  # телеметрию берём с запасом до первого алерта
MAX_CASE_ALERTS = 20  # защита от фантомных досье: промпт должен влезать в контекст
MAX_WINDOW_S = 3600   # окно телеметрии не шире часа


def _parse_ts(value: str) -> float:
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def intake(state: IncidentState) -> dict:
    alerts = state["alerts"]

    # дедупликация: один и тот же алерт мог прийти несколько раз (флап, повторы)
    unique: dict[tuple, dict] = {}
    for alert in alerts:
        labels = alert.get("labels") or {}
        key = (labels.get("alertname"), alert.get("startsAt"))
        unique.setdefault(key, alert)
    deduped = sorted(unique.values(), key=lambda a: a.get("startsAt") or "")
    if len(deduped) > MAX_CASE_ALERTS:  # оставляем самые свежие
        deduped = deduped[-MAX_CASE_ALERTS:]

    starts = [_parse_ts(a["startsAt"]) for a in deduped if a.get("startsAt")]
    now = time.time()
    window = {
        "start": max((min(starts) if starts else now) - PRE_WINDOW_S,
                     now - MAX_WINDOW_S),
        "end": now,
        "first_alert": min(starts) if starts else now,
    }

    lines = [f"Окно инцидента: {time.strftime('%H:%M:%S', time.gmtime(window['start']))}"
             f" — {time.strftime('%H:%M:%S', time.gmtime(window['end']))} UTC"]
    for alert in deduped:
        labels = alert.get("labels") or {}
        annotations = alert.get("annotations") or {}
        line = (f"- {labels.get('alertname', '?')} "
                f"[{labels.get('severity', '?')}, service={labels.get('service', '?')}] "
                f"с {alert.get('startsAt', '?')}")
        summary = annotations.get("summary")
        if summary:
            line += f": {summary}"
        lines.append(line)
    passport = "\n".join(lines)
    emit("stage", incident_id=state.get("incident_id"), stage="intake",
         status="finished", detail=passport)

    return {"alerts": deduped, "window": window, "passport": passport}
