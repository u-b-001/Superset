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
    from ai_integration.agents import BreakdownAgent, CatalogAgent, FilterAgent, QueryContext, RankingAgent, SchoolAgent, StaffAgent, TimelineAgent  # type: ignore
    from ai_integration.agents.base import BaseAgent  # type: ignore
    from ai_integration.chart_engine import normalize_query_text  # type: ignore
except ImportError:
    from agents import BreakdownAgent, CatalogAgent, FilterAgent, QueryContext, RankingAgent, SchoolAgent, StaffAgent, TimelineAgent  # type: ignore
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

# Order breaks score ties: dynamic catalog specialists run before legacy fallbacks.
PRIMARY_AGENTS: List[BaseAgent] = [TimelineAgent(), FilterAgent(), BreakdownAgent(), RankingAgent()]
FALLBACK_AGENTS: List[BaseAgent] = [StaffAgent(), SchoolAgent(), CatalogAgent()]
AGENTS: List[BaseAgent] = PRIMARY_AGENTS + FALLBACK_AGENTS


def build_context(question: str, raw_numeric: Optional[int] = None,
                  dashboard_context: Optional[Dict[str, Any]] = None,
                  today: Optional[date] = None,
                  history: Optional[List[Dict[str, Any]]] = None) -> QueryContext:
    text = normalize_query_text(question)
    return QueryContext(raw=question, text=text, lower=text.lower().strip(), raw_numeric=raw_numeric,
                        dashboard_context=dashboard_context or {}, today=today or date.today(),
                        history=history or [])


def rank_agents(ctx: QueryContext, agent_pool: Optional[List[BaseAgent]] = None) -> List[Tuple[BaseAgent, float]]:
    pool = agent_pool if agent_pool is not None else AGENTS
    scored = []
    for agent in pool:
        try:
            scored.append((agent, float(agent.score(ctx))))
        except Exception as e:  # a broken scorer must not take the router down
            logger.warning(f"[router] {agent.name}.score failed: {e}")
            scored.append((agent, 0.0))
    order = {a.name: i for i, a in enumerate(pool)}
    return sorted(scored, key=lambda p: (-p[1], order[p[0].name]))


def _run_pool(ctx: QueryContext, pool: List[BaseAgent], log_miss: bool = False) -> Optional[Dict[str, Any]]:
    ranked = rank_agents(ctx, agent_pool=pool)
    ranking = {a.name: round(s, 2) for a, s in ranked}

    # The filter interpreter found a value in the question that no chart can apply (for
    # example an instruction medium): an agent bound to chart dimensions would silently leave
    # it out, so only agents that apply any column filter may answer; otherwise n8n does.
    needs_sql = ctx.scratch.get("needs_sql")
    if needs_sql:
        ranked = [(a, s) for a, s in ranked if a.applies_column_filters]

    for agent, score in ranked:
        if score <= 0.0 and agent not in FALLBACK_AGENTS:
            continue
        try:
            result = agent.handle(ctx)
        except DatabaseQueryError:
            raise
        except Exception as e:
            logger.warning(f"[router] {agent.name} failed on {ctx.raw!r}: {e}")
            continue
        if result:
            result["agent"] = agent.name
            result["routing"] = ranking
            logger.info(f"[router] {ctx.raw!r} -> {agent.name} (scores {ranking})")
            return result

    if log_miss:
        why = f"{needs_sql}" if needs_sql else f"no agent matched (scores {ranking})"
        logger.info(f"[router] {ctx.raw!r} -> {why}; falling back to n8n")
    return None


def resolve_query(question: str, raw_numeric: Optional[int] = None,
                  dashboard_context: Optional[Dict[str, Any]] = None,
                  today: Optional[date] = None,
                  history: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    """Route the question to metadata-driven specialists first, then comparisons and domain fallbacks."""
    ctx = build_context(question, raw_numeric, dashboard_context, today, history=history)

    try:
        from ai_integration.schema_grounding import analyze_question_coverage, numeric_constraints_match_chart_buckets  # type: ignore
    except ImportError:
        try:
            from schema_grounding import analyze_question_coverage, numeric_constraints_match_chart_buckets  # type: ignore
        except ImportError:
            analyze_question_coverage = None
            numeric_constraints_match_chart_buckets = None

    # Shape of the question: rows, negations, text searches, and non-bucket numeric limits
    # cannot be answered by a chart number, so they go to SQL. Exact live chart buckets stay on charts.
    try:
        try:
            from ai_integration.question_intent import analyze_intent  # type: ignore
        except ImportError:
            from question_intent import analyze_intent  # type: ignore
        intent = analyze_intent(ctx.text)
        ctx.scratch["intent"] = intent
        bucket_ok = bool(
            intent.numeric
            and numeric_constraints_match_chart_buckets
            and numeric_constraints_match_chart_buckets(ctx.text, intent)
        )
        if intent.asks_for_rows or (intent.needs_sql_filter and not bucket_ok):
            logger.info(f"[router] {question!r} -> {intent.to_dict()}; charts cannot apply it, skipping")
            return None
    except Exception as e:
        logger.warning(f"[router] intent analysis failed: {e}")

    if analyze_question_coverage:
        cov = analyze_question_coverage(ctx.text)
        if cov.requests_list or (cov.residual_unknown and cov.db_values_loaded):
            why = (
                "row-level entity listing requested"
                if cov.requests_list
                else f"unmatched concepts: {cov.unknown_display_terms or cov.residual_unknown}"
            )
            logger.info(f"[router] {question!r} -> {why}; skipping aggregate charts")
            return None

    # 1. Dynamic Superset-catalog subagents (timeline, filter, breakdown, ranking)
    primary_hit = _run_pool(ctx, PRIMARY_AGENTS, log_miss=False)
    if primary_hit:
        return primary_hit

    # 2. Cross-slice comparison / ratio engine (e.g. regular vs non-regular slices)
    if resolve_comparison and not ctx.scratch.get("needs_sql"):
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

    # 3. Scalar KPI / fallback routes cannot answer ranking or average questions.
    intent = ctx.scratch.get("intent")
    if intent and intent.kind in ("ranking", "average"):
        logger.info(f"[router] {question!r} -> intent={intent.kind!r} unanswered by primary agents; skipping KPI fallbacks")
        return None

    # 4. Domain & Catalog fallbacks
    return _run_pool(ctx, FALLBACK_AGENTS, log_miss=True)


def _resolve_single(question: str, raw_numeric: Optional[int] = None,
                    dashboard_context: Optional[Dict[str, Any]] = None,
                    today: Optional[date] = None, log_miss: bool = True,
                    history: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    ctx = build_context(question, raw_numeric, dashboard_context, today, history=history)
    return _run_pool(ctx, AGENTS, log_miss=log_miss)


__all__ = ["resolve_query", "normalize_query_text", "rank_agents", "build_context", "AGENTS"]
