"""Координатор: сопоставление версий специалистов, итоговый вердикт."""

import logging

from agent.events import emit
from agent.nodes.common import extract_json, llm_client
from agent.nodes.specialists import build_evidence_pack, opinions_as_text
from agent.prompts import TEAM_NAMES, coordinator_prompt
from agent.state import IncidentState

logger = logging.getLogger(__name__)


def coordinator(state: IncidentState) -> dict:
    iid = state.get("incident_id")
    emit("stage", incident_id=iid, stage="coordinator", status="started")
    user = (f"{build_evidence_pack(state)}\n\n"
            f"## Мнения специалистов (JSON)\n{opinions_as_text(state.get('opinions', []))}")
    try:
        result = llm_client().chat(
            role="coordinator",
            messages=[
                {"role": "system", "content": coordinator_prompt()},
                {"role": "user", "content": user},
            ],
            max_tokens=1500,
        )
        parsed = extract_json(result.content)
    except Exception as exc:
        logger.warning("coordinator: %s", exc)
        parsed = None

    if parsed is None:
        # fallback: детерминированный выбор лучшего специалиста по confidence
        verdict = _fallback_verdict(state)
    else:
        team = str(parsed.get("team", ""))
        if team not in TEAM_NAMES:
            verdict = _fallback_verdict(state)
            verdict["root_cause"] += f" (координатор вернул некорректную команду: {team!r})"
        else:
            verdict = {
                "team": team,
                "root_cause": str(parsed.get("root_cause", "")),
                "confidence": _clamp01(parsed.get("confidence", 0.0)),
                "evidence": [str(e) for e in parsed.get("evidence", [])][:10],
                "actions": [str(a) for a in parsed.get("actions", [])][:10],
            }
    emit("stage", incident_id=iid, stage="coordinator", status="finished",
         detail=f"team={verdict['team']}, confidence={verdict['confidence']}")
    return {"verdict": verdict}


def _fallback_verdict(state: IncidentState) -> dict:
    opinions = [o for o in state.get("opinions", []) if not o.get("error")]
    if not opinions:
        return {"team": "platform",
                "root_cause": "Не удалось сформировать версию: все специалисты и "
                              "координатор завершились с ошибкой",
                "confidence": 0.0, "evidence": [], "actions": ["эскалация: ручной разбор"]}
    best = max(opinions, key=lambda o: o.get("confidence", 0.0))
    return {
        "team": best.get("team") if best.get("team") in TEAM_NAMES else best["specialist"],
        "root_cause": best.get("root_cause", ""),
        "confidence": min(0.5, best.get("confidence", 0.0)),  # без координатора — не выше 0.5
        "evidence": best.get("evidence", []),
        "actions": best.get("actions", []),
    }


def _clamp01(value) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0
