"""build_graph(checkpointer) and the run helpers every caller (Celery, demo, tests) uses."""

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.config import get_settings
from app.graph.nodes import (
    ESCALATION,
    FINALIZE,
    HUMAN_REVIEW,
    INTAKE,
    KNOWLEDGE,
    SCHEDULING,
    SUPERVISOR,
    TRIAGE,
)
from app.graph.nodes.escalation import escalation
from app.graph.nodes.finalize import finalize
from app.graph.nodes.human_review import human_review
from app.graph.nodes.intake import intake
from app.graph.nodes.knowledge import knowledge
from app.graph.nodes.scheduling import scheduling
from app.graph.nodes.supervisor import ROUTE_MAP, route_after_supervisor, supervisor
from app.graph.nodes.triage import triage
from app.graph.state import AgentState


def build_graph(checkpointer: BaseCheckpointSaver) -> CompiledStateGraph:
    """Production passes the Postgres saver (CLAUDE.md rule 1); only unit tests use InMemorySaver."""
    g = StateGraph(AgentState)
    g.add_node(SUPERVISOR, supervisor)
    g.add_node(INTAKE, intake)
    g.add_node(TRIAGE, triage)
    g.add_node(KNOWLEDGE, knowledge)
    g.add_node(SCHEDULING, scheduling)
    g.add_node(ESCALATION, escalation)
    g.add_node(HUMAN_REVIEW, human_review)
    g.add_node(FINALIZE, finalize)
    g.add_edge(START, SUPERVISOR)
    g.add_conditional_edges(SUPERVISOR, route_after_supervisor, ROUTE_MAP)
    g.add_edge(FINALIZE, END)
    # workers route themselves with Command(goto=...): back to supervisor, to human_review, or END
    return g.compile(checkpointer=checkpointer)


def run_config(thread_id: str) -> dict:
    return {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": get_settings().MAX_GRAPH_STEPS,
    }


def new_message_input(thread_id: str, patient_id: str | None, text: str) -> dict:
    """Input for a run that starts with a patient message. step_count is per run."""
    return {
        "messages": [HumanMessage(text)],
        "thread_id": thread_id,
        "patient_id": patient_id,
        "step_count": 0,
        "status": "running",
    }
