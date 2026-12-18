"""
Supervisor for the dashboard chatbot.

Splits question answering across specialist subagents instead of one long if-chain:

    TimelineAgent  - onboarding by date / range / trend      (slice 27, org_db)
    StaffAgent     - teachers & employees                    (employee_db)
    SchoolAgent    - school counts by management/type/level  (org_db)
    CatalogAgent   - any other Superset chart (fallback)

Every agent scores the question; agents are tried from the highest score down and the
first one that returns a result answers. Agents that scored 0 are still tried last, so
nothing the old single resolver could answer is lost.

``websocket_server.py`` imports ``resolve_query`` and ``normalize_query_text`` from here.
"""

import logging
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

try:
    from ai_integration.env_loader import DatabaseQueryError  # type: ignore
except ImportError:
    from env_loader import DatabaseQueryError  # type: ignore

try:
    from ai_integration.agents import CatalogAgent, FilterAgent, QueryContext, RankingAgent, SchoolAgent, StaffAgent, TimelineAgent  # type: ignore
    from ai_integration.agents.base import BaseAgent  # type: ignore
    from ai_integration.chart_engine import normalize_query_text  # type: ignore
except ImportError:
    from agents import CatalogAgent, FilterAgent, QueryContext, RankingAgent, SchoolAgent, StaffAgent, TimelineAgent  # type: ignore
    from agents.base import BaseAgent  # type: ignore
    from chart_engine import normalize_query_text  # type: ignore

try:
    from ai_integration.compare_engine import resolve_comparison  # type: ignore
except ImportError:
    try:
        from compare_engine import resolve_comparison  # type: ignore
    except ImportError:
        resolve_comparison = None

logger = logging.getLogger("samarthx.router")

# Order breaks score ties.
AGENTS: List[BaseAgent] = [TimelineAgent(), FilterAgent(), RankingAgent(), StaffAgent(), SchoolAgent(), CatalogAgent()]


def build_context(question: str, raw_numeric: Optional[int] = None,
                  dashboard_context: Optional[Dict[str, Any]] = None,
                  today: Optional[date] = None) -> QueryContext:
    text = normalize_query_text(question)
    return QueryContext(raw=question, text=text, lower=text.lower().strip(), raw_numeric=raw_numeric,
                        dashboard_context=dashboard_context or {}, today=today or date.today())


def rank_agents(ctx: QueryContext) -> List[Tuple[BaseAgent, float]]:
    scored = []
    for agent in AGENTS:
        try:
            scored.append((agent, float(agent.score(ctx))))
        except Exception as e:  # a broken scorer must not take the router down
            logger.warning(f"[router] {agent.name}.score failed: {e}")
            scored.append((agent, 0.0))
    order = {a.name: i for i, a in enumerate(AGENTS)}
    return sorted(scored, key=lambda p: (-p[1], order[p[0].name]))


def resolve_query(question: str, raw_numeric: Optional[int] = None,
                  dashboard_context: Optional[Dict[str, Any]] = None,
                  today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """Route the question to the best subagent and return its chart-aligned answer.

    Comparison questions ("male-female ratio", "aided vs unaided schools") are answered
    first by compare_engine, which asks the subagents for each group's count."""
    if resolve_comparison:
        try:
            compared = resolve_comparison(
                question, lambda q: _resolve_single(q, None, dashboard_context, today, log_miss=False))
        except DatabaseQueryError:
            raise
        except Exception as e:  # a comparison bug must never block normal answers
            logger.warning(f"[router] comparison failed on {question!r}: {e}")
            compared = None
        if compared:
            compared["agent"] = "compare"
            logger.info(f"[router] {question!r} -> compare ({compared.get('filter_tag')})")
            return compared
    return _resolve_single(question, raw_numeric, dashboard_context, today)


def _resolve_single(question: str, raw_numeric: Optional[int] = None,
                    dashboard_context: Optional[Dict[str, Any]] = None,
                    today: Optional[date] = None, log_miss: bool = True) -> Optional[Dict[str, Any]]:
    ctx = build_context(question, raw_numeric, dashboard_context, today)
    ranked = rank_agents(ctx)
    ranking = {a.name: round(s, 2) for a, s in ranked}

    # The filter interpreter found a value in the question that no chart can apply (for
    # example an instruction medium): an agent bound to chart dimensions would silently leave
    # it out, so only agents that apply any column filter may answer; otherwise n8n does.
    needs_sql = ctx.scratch.get("needs_sql")
    if needs_sql:
        ranked = [(a, s) for a, s in ranked if a.applies_column_filters]

    for agent, score in ranked:
        try:
            result = agent.handle(ctx)
        except DatabaseQueryError:
            raise
        except Exception as e:
            logger.warning(f"[router] {agent.name} failed on {question!r}: {e}")
            continue
        if result:
            result["agent"] = agent.name
            result["routing"] = ranking
            logger.info(f"[router] {question!r} -> {agent.name} (scores {ranking})")
            return result

    if log_miss:
        why = f"{needs_sql}" if needs_sql else f"no agent matched (scores {ranking})"
        logger.info(f"[router] {question!r} -> {why}; falling back to n8n")
    return None


__all__ = ["resolve_query", "normalize_query_text", "rank_agents", "build_context", "AGENTS"]
