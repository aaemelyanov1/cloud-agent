"""LangGraph-граф разбора инцидента.

intake → (log_agent ∥ context_agent ∥ rag_retriever) → специалисты (Send-веер)
→ coordinator → routing → END
"""

import logging

from langgraph.graph import END, StateGraph

from agent.config import Settings, get_settings
from agent.events import emit
from agent.nodes.coordinator import coordinator
from agent.nodes.intake import intake
from agent.nodes.routing import routing
from agent.nodes.specialists import dispatch_specialists, run_specialist
from agent.nodes.telemetry import context_agent, log_agent
from agent.rag import get_retriever
from agent.state import IncidentState

logger = logging.getLogger(__name__)


def _make_rag_node(settings: Settings):
    retriever = get_retriever(settings)

    def rag_retriever(state: IncidentState) -> dict:
        if not settings.rag_enabled:
            return {"rag_context": ""}
        iid = state.get("incident_id")
        emit("stage", incident_id=iid, stage="rag_retriever", status="started")
        query = state.get("passport", "")
        try:
            chunks = retriever.search(query, settings.rag_top_k)
        except Exception as exc:  # RAG — усиление, а не точка отказа пайплайна
            logger.warning("rag_retriever: поиск недоступен: %s", exc)
            emit("stage", incident_id=iid, stage="rag_retriever",
                 status="finished", detail=f"ошибка поиска: {exc}")
            return {"rag_context": "", "errors": [f"rag_retriever: {exc}"]}
        emit("stage", incident_id=iid, stage="rag_retriever", status="finished",
             detail=f"найдено чанков: {len(chunks)}")
        return {"rag_context": "\n\n".join(chunks)}

    return rag_retriever


def _join(state: IncidentState) -> dict:
    """Точка схождения веток перед веером специалистов."""
    return {}


def build_graph(settings: Settings | None = None):
    settings = settings or get_settings()
    graph = StateGraph(IncidentState)

    graph.add_node("intake", intake)
    graph.add_node("log_agent", log_agent)
    graph.add_node("context_agent", context_agent)
    graph.add_node("rag_retriever", _make_rag_node(settings))
    graph.add_node("join", _join)
    graph.add_node("run_specialist", run_specialist)
    graph.add_node("coordinator", coordinator)
    graph.add_node("routing", routing)

    graph.set_entry_point("intake")
    graph.add_edge("intake", "log_agent")
    graph.add_edge("intake", "context_agent")
    graph.add_edge("intake", "rag_retriever")
    graph.add_edge("log_agent", "join")
    graph.add_edge("context_agent", "join")
    graph.add_edge("rag_retriever", "join")
    graph.add_conditional_edges("join", dispatch_specialists, ["run_specialist"])
    graph.add_edge("run_specialist", "coordinator")
    graph.add_edge("coordinator", "routing")
    graph.add_edge("routing", END)

    return graph.compile()
