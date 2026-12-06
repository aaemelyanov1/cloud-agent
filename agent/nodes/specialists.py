"""Специалисты: три роли (database/network/compute) над одним LLM-клиентом.

Каждый специалист получает паспорт инцидента + выжимки телеметрии (+ RAG-контекст,
когда включён) и возвращает свою версию в JSON. Параллелизм — через Send API.
"""

import json
import logging

from langgraph.types import Send

from agent.events import emit
from agent.nodes.common import extract_json, llm_client
from agent.prompts import TEAM_NAMES, specialist_prompt
from agent.state import IncidentState, SpecialistOpinion

logger = logging.getLogger(__name__)

SPECIALISTS = ["database", "network", "compute"]


def build_evidence_pack(state: IncidentState) -> str:
    """Единый срез данных инцидента для специалиста и координатора."""
    parts = [f"## Паспорт инцидента (алерты)\n{state.get('passport', '—')}"]
    if state.get("context_table"):  # сырые числа — сверка выжимки с фактами
        parts.append(f"## Метрики (Prometheus, сырые данные)\n{state['context_table']}")
    parts.append(f"## Интерпретация метрик\n{state.get('context_findings', '—')}")
    parts.append(f"## Логи (Loki)\n{state.get('log_findings', '—')}")
    if state.get("rag_context"):
        parts.append(f"## Релевантные runbooks (RAG)\n{state['rag_context']}")
    return "\n\n".join(parts)


def dispatch_specialists(state: IncidentState) -> list[Send]:
    return [
        Send("run_specialist", {**state, "specialist": team})
        for team in SPECIALISTS
    ]


def run_specialist(state: dict) -> dict:
    team = state["specialist"]
    iid = state.get("incident_id")
    emit("specialist", incident_id=iid, specialist=team, status="started")
    opinion: SpecialistOpinion = {"specialist": team}
    try:
        result = llm_client().chat(
            role=f"specialist_{team}",
            messages=[
                {"role": "system", "content": specialist_prompt(team)},
                {"role": "user", "content": build_evidence_pack(state)},
            ],
            max_tokens=1500,
        )
        parsed = extract_json(result.content)
        if parsed is None:
            opinion.update(error="ответ не распарсился как JSON",
                           raw=result.content[:500], confidence=0.0)
        else:
            opinion.update(
                team=str(parsed.get("team", team)),
                root_cause=str(parsed.get("root_cause", "")),
                confidence=_clamp01(parsed.get("confidence", 0.0)),
                evidence=[str(e) for e in parsed.get("evidence", [])][:10],
                actions=[str(a) for a in parsed.get("actions", [])][:10],
            )
    except Exception as exc:
        logger.warning("specialist %s: %s", team, exc)
        opinion.update(error=str(exc), confidence=0.0)
    emit("specialist", incident_id=iid, specialist=team, status="finished",
         team=opinion.get("team"), confidence=opinion.get("confidence"),
         root_cause=opinion.get("root_cause"), error=opinion.get("error"))
    return {"opinions": [opinion]}


def _clamp01(value) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def opinions_as_text(opinions: list[SpecialistOpinion]) -> str:
    return json.dumps(opinions, ensure_ascii=False, indent=2)


__all__ = ["SPECIALISTS", "TEAM_NAMES", "build_evidence_pack", "dispatch_specialists",
           "run_specialist", "opinions_as_text"]
