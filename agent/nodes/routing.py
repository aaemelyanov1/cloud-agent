"""Routing: финальная валидация вердикта и отправка в sink.

Без LLM — формальная корректность и доставка должны быть детерминированными.
"""

import logging
import time

from agent.events import emit
from agent.nodes.common import sink_client
from agent.state import IncidentState

logger = logging.getLogger(__name__)


def routing(state: IncidentState) -> dict:
    verdict = dict(state.get("verdict") or {})
    verdict.setdefault("team", "platform")
    verdict.setdefault("root_cause", "вердикт не сформирован")
    verdict.setdefault("confidence", 0.0)
    verdict.setdefault("evidence", [])
    verdict.setdefault("actions", [])
    payload = {
        "incident_id": state.get("incident_id", "unknown"),
        "team": verdict["team"],
        "root_cause": verdict["root_cause"],
        "confidence": verdict["confidence"],
        "evidence": verdict["evidence"],
        "actions": verdict["actions"],
    }
    try:
        sink_client().post_decision(payload)
        logger.info("вердикт %s отправлен: team=%s confidence=%.2f",
                    payload["incident_id"], payload["team"], payload["confidence"])
    except Exception as exc:
        logger.error("не удалось отправить вердикт: %s", exc)
        emit("stage", incident_id=state.get("incident_id"), stage="routing",
             status="finished", detail=f"ошибка доставки: {exc}")
        return {"verdict": payload, "errors": [f"routing: {exc}"]}
    payload["posted_at"] = time.time()
    emit("verdict", incident_id=payload["incident_id"], team=payload["team"],
         root_cause=payload["root_cause"], confidence=payload["confidence"],
         evidence=payload["evidence"], actions=payload["actions"])
    return {"verdict": payload}
