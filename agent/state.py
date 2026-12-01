"""Состояние LangGraph-графа разбора инцидента."""

import operator
from typing import Annotated, Any, TypedDict


class SpecialistOpinion(TypedDict, total=False):
    specialist: str  # database | network | compute
    team: str
    root_cause: str
    confidence: float
    evidence: list[str]
    actions: list[str]
    error: str


class IncidentState(TypedDict, total=False):
    incident_id: str
    alerts: list[dict[str, Any]]  # нормализованные firing-алерты инцидента
    window: dict[str, float]  # {"start": unix, "end": unix} окно телеметрии
    passport: str  # текстовый паспорт инцидента (intake)
    context_findings: str  # выжимка context_agent по метрикам
    context_table: str  # сырая таблица метрик (для транскрипта)
    log_findings: str  # выжимка log_agent по логам
    log_samples: list[str]  # строки логов, показанные модели
    rag_context: str  # контекст ретривера (пусто при RAG_ENABLED=false)
    opinions: Annotated[list[SpecialistOpinion], operator.add]
    verdict: dict[str, Any]  # финальный вердикт (routing)
    errors: Annotated[list[str], operator.add]
