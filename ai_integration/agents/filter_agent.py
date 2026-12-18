"""
Interpreter + Filter subagents: the same question in any wording gets the same answer.

The older routes recognise filters with fixed word patterns. "government schools of primary
type" matched both government and primary, but "government primary schools" did not match the
government pattern (it expected "government" right before "schools"), so that filter was
dropped silently and the answer was the total for all primary schools.

This module splits the work in two:

    Interpreter (``interpret``)
        Reads the question as a set of word stems, so word order and sentence shape do not
        matter, and matches it against the real values of every dimension the dashboard charts
        break data down by (read live from Superset and the data; no values are listed here).
          - The most specific value wins: "State Govt" over "Govt School", "Upper Primary" over
            "Primary", "Non-Teaching Staff" over "Teaching Staff".
          - The dataset whose values explain the most question words is the one asked about
            ("primary" is a school level and a teacher designation; with "government" too, the
            schools dataset explains more).

    FilterAgent
        Takes the interpreter's filters, picks the chart whose dimensions cover all of them
        (School Type with Level for a school type + level), and runs that chart's own metric
        and base filters plus the requested values. Wordings that name the same values produce
        the same SQL and the same number, and the number matches the chart.

The agent answers only when it can apply every filter the question names. Otherwise it declines
and the other agents (and n8n) answer as before. It declines when:
  - the question has a word that is a value in the data but no filter uses it (for example a
    value of a column no chart shows, like an appointment type or instruction medium);
  - another dataset explains words this one cannot ("teachers" with a school filter);
  - the same words are a value in two dimensions (ambiguous);
  - no single chart shows all the filtered dimensions;
  - the question is not a plain count (breakdowns, rankings, shares, averages).
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

from .base import BaseAgent, QueryContext
from .text_match import content_stems, stems_of, words

try:
    from ai_integration.dynamic_catalog import dynamic_catalog as catalog  # type: ignore
except ImportError:
    from dynamic_catalog import dynamic_catalog as catalog  # type: ignore

logger = logging.getLogger("samarthx.filter_agent")

_MAX_VALUES = 50      # dimensions with more distinct values (names, ids) are not used as filters
_CACHE_TTL = 600.0

# Question shapes. These describe what kind of answer is wanted, not the data: the agent gives
# one number, so it answers "how many / number of / count / total" questions and leaves
# breakdowns, rankings, shares and averages to the agents built for them.
_COUNT_PHRASES = ("how many", "number of", "count of", "count the", "total")
_NOT_A_COUNT = {
    "which", "each", "per", "most", "least", "highest", "lowest", "top", "bottom", "rank", "ranking",
    "percent", "percentage", "share", "ratio", "proportion", "average", "avg", "mean", "median",
    "breakdown", "distribution", "split", "wise", "compare", "comparison", "versus", "vs", "list",
    "trend", "growth", "change",
}


@dataclass
class Dimension:
    key: str                                  # dataset id + normalised SQL expression
    dataset: Dict[str, Any]
    expr: str                                 # SQL the charts group by, e.g. TRIM(UPPER(gender))
    label: str                                # e.g. "school_type", "gender"
    charts: List[Dict[str, Any]] = field(default_factory=list)       # charts that show this dimension
    values: Dict[str, Tuple[FrozenSet[str], FrozenSet[str]]] = field(default_factory=dict)
    # raw value -> (words that must appear in the question, all meaningful words of the value)


@dataclass
class Match:
    dim: Dimension
    value: str
    required: FrozenSet[str]
    words: FrozenSet[str]

    @property
    def dataset_id(self) -> Any:
        return self.dim.dataset.get("id")


@dataclass
class Intent:
    """What the question filters on, in a form that does not depend on its wording."""
    question_stems: Set[str]
    dataset_id: Any = None
    matches: List[Match] = field(default_factory=list)
    problem: Optional[str] = None             # why the filters cannot all be applied, if so

    def by_dimension(self) -> Dict[str, List[Match]]:
        out: Dict[str, List[Match]] = {}
        for m in self.matches:
            out.setdefault(m.dim.key, []).append(m)
        return out


# ── Index of dimensions and their values (rebuilt when the catalog refreshes) ──

@dataclass
class _Index:
    built_for: float = -1.0
    dims: List[Dimension] = field(default_factory=list)
    value_words: Dict[Any, Set[str]] = field(default_factory=dict)   # dataset -> every value word
    structure: Dict[Any, Set[str]] = field(default_factory=dict)     # dataset -> name/column/chart words
    subject: Dict[Any, Set[str]] = field(default_factory=dict)       # dataset -> table-name words
    record_subjects: Set[str] = field(default_factory=set)            # "employee", "school"


_index = _Index()


def _chart_dimension_items(s: Dict[str, Any]) -> List[Any]:
    items = list(s.get("groupby") or [])
    params = s.get("params") or {}
    for key in ("x_axis", "series", "columns"):
        v = params.get(key)
        items += v if isinstance(v, list) else ([v] if v else [])
    return items


def _dimension_of(ds: Dict[str, Any], item: Any) -> Optional[Tuple[str, str]]:
    """(SQL expression, label) of a chart dimension, or None for temporal columns."""
    if isinstance(item, dict):
        expr = item.get("sqlExpression") or item.get("column_name")
        return (expr, item.get("label") or expr) if expr else None
    info = (ds.get("columns") or {}).get(item) or {}
    if info.get("is_dttm"):
        return None
    expr = catalog.column_expr(ds, item)
    return (expr, str(item)) if expr else None


def _dim_key(ds_id: Any, expr: str) -> str:
    return f"{ds_id}|{' '.join(expr.lower().split())}"


def _value_words(values: List[str], subjects: Set[str]) -> Dict[str, Tuple[FrozenSet[str], FrozenSet[str]]]:
    """For each value, the words that must all appear in the question for it to count as named.

    Record subjects ("school", "employee") are left out: "Govt School" is named by "government"
    alone, and a value that is only a subject ("SCHOOL") cannot be a filter.
    """
    out = {}
    for v in values:
        st = frozenset(content_stems(v.replace("_", " ")) - subjects)
        if st:
            out[v] = (st, st)
    return out


def _build_index() -> _Index:
    global _index
    if _index.dims and _index.built_for == catalog.last_refresh_time:
        return _index

    by_key: Dict[str, Dimension] = {}
    for s in catalog.slices.values():
        ds = s.get("dataset") or {}
        if not ds:
            continue
        for item in _chart_dimension_items(s):
            dim = _dimension_of(ds, item)
            if not dim:
                continue
            key = _dim_key(ds.get("id"), dim[0])
            d = by_key.setdefault(key, Dimension(key, ds, dim[0], dim[1]))
            if all(c.get("slice_id") != s.get("slice_id") for c in d.charts):
                d.charts.append(s)

    datasets = {d.dataset.get("id"): d.dataset for d in by_key.values()}

    # The record subjects ("employee", "school") are the tables of the data region's own
    # schemas; helper datasets in the public schema are not subjects.
    subjects: Set[str] = set()
    for ds in datasets.values():
        if str(ds.get("schema") or "public").lower() != "public":
            subjects |= stems_of([ds.get("table_name")])

    raw_values: Dict[str, List[str]] = {}
    # Columns no chart shows (e.g. nature_of_appointment) are indexed too, without charts, so a
    # question naming one of their values is recognised and declined instead of half answered.
    for ds_id, ds in datasets.items():
        shown = " ".join(d.expr.lower() for d in by_key.values() if d.dataset.get("id") == ds_id)
        for col, vals in catalog.categorical_values(ds).items():
            if col.lower() in shown:
                continue
            d = Dimension(_dim_key(ds_id, col), ds, catalog.column_expr(ds, col) or col, col)
            by_key[d.key] = d
            raw_values[d.key] = [str(v) for v in vals if v is not None]

    for d in by_key.values():
        if d.key not in raw_values:
            rows = catalog.run_sql(
                d.dataset,
                f"SELECT DISTINCT CAST({d.expr} AS TEXT) FROM {catalog.from_clause(d.dataset)} "
                f"WHERE {d.expr} IS NOT NULL LIMIT {_MAX_VALUES + 1};",
                ttl=_CACHE_TTL,
            ) or []
            raw_values[d.key] = [] if len(rows) > _MAX_VALUES else [str(r[0]) for r in rows if r[0] is not None]
        d.values = _value_words(raw_values[d.key], subjects)

    idx = _Index(built_for=catalog.last_refresh_time, dims=list(by_key.values()), record_subjects=subjects)
    for ds_id, ds in datasets.items():
        parts: List[Any] = [ds.get("table_name"), ds.get("schema")]
        for col, info in (ds.get("columns") or {}).items():
            parts += [col, info.get("verbose_name")]
        for s in catalog.slices.values():
            if (s.get("dataset") or {}).get("id") == ds_id:
                parts += [s.get("slice_name"), s.get("dashboard_title")]
        parts += [d.label for d in by_key.values() if d.dataset.get("id") == ds_id]
        idx.structure[ds_id] = stems_of(str(p) for p in parts if p)
        idx.value_words[ds_id] = {
            w for d in by_key.values() if d.dataset.get("id") == ds_id for _, full in d.values.values() for w in full
        }
        idx.subject[ds_id] = stems_of([ds.get("table_name")])
    _index = idx
    return idx


# ── Interpreter ──────────────────────────────────────────────────────────────

def _most_specific(found: List[Match], q: Set[str]) -> List[Match]:
    """Drop a match when another match says the same and more ("Govt School" vs "State Govt")."""
    def covers(n: Match, m: Match) -> bool:
        return m.required < n.required or (m.words & q) < (n.words & q)
    return [m for m in found if not any(covers(n, m) for n in found if n is not m)]


def interpret(question_text: str, dataset_id: Any = None) -> Intent:
    """Order-independent filters named in the question, on one dataset, most specific values only.

    ``dataset_id`` limits the search to one dataset when the caller already knows it (the
    ranking agent knows it from the dimension it ranks)."""
    catalog.refresh()
    idx = _build_index()
    q = content_stems(question_text)
    intent = Intent(q)

    found = [Match(d, v, req, full) for d in idx.dims for v, (req, full) in d.values.items()
             if req <= q and (dataset_id is None or d.dataset.get("id") == dataset_id)]
    found = _most_specific(found, q)
    if not found:
        return intent

    # Which dataset is the question about? The one whose matched values explain the most words.
    explained: Dict[Any, Set[str]] = {}
    for m in found:
        explained.setdefault(m.dataset_id, set()).update(m.words & q)

    def rank(ds_id: Any) -> Tuple[int, int, int]:
        return (len(explained[ds_id]), len(q & idx.subject.get(ds_id, set())),
                len(q & (idx.structure.get(ds_id, set()) | idx.value_words.get(ds_id, set()))))

    order = sorted(explained, key=rank, reverse=True)
    best = order[0]
    if len(order) > 1 and rank(order[1]) == rank(best):
        intent.problem = "the values fit more than one dataset equally"
        return intent
    intent.dataset_id = best
    # Words other datasets explain must be known to this one too (as a value, column or chart word).
    known = explained[best] | idx.structure.get(best, set())
    leftover = set().union(*(explained[k] for k in order[1:])) - known if len(order) > 1 else set()
    if leftover:
        intent.problem = f"words that belong to another dataset: {sorted(leftover)}"
        return intent
    intent.matches = [m for m in found if m.dataset_id == best]

    # The same words naming values in two dimensions: the dimension the charts show is meant
    # ("OBC" as social category, not as joining category); two charted ones is ambiguous
    # ("central govt" as a school type and as a management type).
    by_words: Dict[FrozenSet[str], List[Match]] = {}
    for m in intent.matches:
        by_words.setdefault(m.required, []).append(m)
    kept: List[Match] = []
    for ms in by_words.values():
        dims = {m.dim.key for m in ms}
        if len(dims) > 1:
            charted = {m.dim.key for m in ms if m.dim.charts}
            if len(charted) != 1:
                intent.problem = "the same words name values in two dimensions"
                return intent
            ms = [m for m in ms if m.dim.key in charted]
        kept += ms
    intent.matches = kept

    # Every value word in the question must be used by a filter, otherwise a filter would be
    # dropped silently. Words that name the dataset, its columns or charts are not filters.
    used = set().union(*(m.words for m in intent.matches))
    unused = (q & idx.value_words.get(best, set())) - used - idx.structure.get(best, set())
    if unused:
        intent.problem = f"value words no filter uses: {sorted(unused)}"
    return intent



# ── Shared by the filter and ranking agents ──────────────────────────────────

def _is_count_question(lower: str) -> bool:
    if not any(p in lower for p in _COUNT_PHRASES):
        return False
    return not any(w in _NOT_A_COUNT for w, _, _ in words(lower))


def _active_dashboard_id(ctx: QueryContext) -> Optional[int]:
    try:
        return int((ctx.dashboard_context or {}).get("dashboard_id"))
    except (TypeError, ValueError):
        return None


def _in_chart_filters(ms: List[Match]) -> bool:
    """True if some chart on the dataset filters this column on one of these values."""
    d = ms[0].dim
    col = d.label.lower()
    literals = {catalog.sql_literal(m.value).lower() for m in ms}
    for s in catalog.slices.values():
        if (s.get("dataset") or {}).get("id") != d.dataset.get("id"):
            continue
        for cond in catalog.where_conditions(s):
            low = cond.lower()
            if col in low and " not in " not in low and any(lit in low for lit in literals):
                return True
    return False


def _uncharted_ok(ctx: QueryContext, groups: Dict[str, List[Match]], agent: str) -> bool:
    """False if a filter is on a column no chart breaks down by.

    Some charts still apply such a value in their own filters (Regular Teacher filters on
    appointment type "Regular"); the other agents answer those. If no chart can apply it, a
    chart number would leave the filter out, so the question needs its own SQL (n8n).
    """
    uncharted = [ms for ms in groups.values() if not ms[0].dim.charts]
    if not uncharted:
        return True
    missing = [f"{ms[0].dim.label}={ms[0].value.strip()}" for ms in uncharted if not _in_chart_filters(ms)]
    if missing:
        ctx.scratch["needs_sql"] = f"no chart can filter on {missing}"
    logger.info(f"[{agent}] declined {ctx.raw!r}: {[ms[0].dim.label for ms in uncharted]} not on any chart")
    return False


def _chart_dims(chart: Dict[str, Any]) -> Set[str]:
    cds = chart.get("dataset") or {}
    return {_dim_key(cds.get("id"), dim[0])
            for dim in (_dimension_of(cds, i) for i in _chart_dimension_items(chart)) if dim}


def _choose_charts(dims: List[Dimension], active: Optional[int]) -> Optional[List[Dict[str, Any]]]:
    """Charts to answer from: one chart that shows every dimension (fewest other dimensions; a
    chart on the dashboard being viewed wins a tie), or else one chart per dimension if they all
    count the same way ("female OBC employees" uses Gender Distribution and Social Category
    Distribution together, with both charts' base filters)."""
    def pick(candidates: List[Dict[str, Any]], need: Set[str]) -> Optional[Dict[str, Any]]:
        ranked = [((len(_chart_dims(c) - need), 0 if active and c.get("dashboard_id") == active else 1,
                    c.get("slice_id") or 0), c) for c in candidates if need <= _chart_dims(c)]
        return min(ranked, key=lambda r: r[0])[1] if ranked else None

    every = list({c.get("slice_id"): c for d in dims for c in d.charts}.values())
    single = pick(every, {d.key for d in dims})
    if single:
        return [single]
    charts = [pick(d.charts, {d.key}) for d in sorted(dims, key=lambda d: d.label)]
    if None in charts or len({catalog.metric_sql(c)[0] for c in charts}) != 1:
        return None
    return list({c.get("slice_id"): c for c in charts}.values())


def _value_conditions(groups: Dict[str, List[Match]]) -> Tuple[List[str], List[str], List[str]]:
    """SQL conditions, short tags and readable labels for the filters, in a stable order."""
    conds, tags, labels = [], [], []
    for ms in sorted(groups.values(), key=lambda ms: ms[0].dim.label):
        d = ms[0].dim
        values = sorted({m.value for m in ms})
        conds.append(f"CAST({d.expr} AS TEXT) IN ({', '.join(catalog.sql_literal(v) for v in values)})")
        shown = " / ".join(v.strip() for v in values)
        tags.append(shown)
        labels.append(f"{d.label.replace('_', ' ')} \"{shown}\"")
    return conds, tags, labels


def _where(conds: List[str]) -> str:
    return " WHERE " + " AND ".join(f"({c})" for c in conds) if conds else ""


def _source(charts: List[Dict[str, Any]]) -> Tuple[str, str]:
    name = " + ".join(c.get("slice_name") or "chart" for c in charts)
    dash = charts[0].get("dashboard_title") or ""
    text = f"the **{name}** chart" + ("s" if len(charts) > 1 else "") + (f" on {dash}" if dash else "")
    return name, text


# ── Filter agent: "how many …" with any combination of values ────────────────

class FilterAgent(BaseAgent):
    name = "filter"
    description = "Counts for any combination of chart dimension values, in any wording (chart-aligned)"

    def _plan(self, ctx: QueryContext) -> Optional[Dict[str, Any]]:
        if "filter" not in ctx.scratch:
            ctx.scratch["filter"] = self._make_plan(ctx)
        return ctx.scratch["filter"]

    def _make_plan(self, ctx: QueryContext) -> Optional[Dict[str, Any]]:
        if not _is_count_question(ctx.lower):
            return None
        try:
            intent = interpret(ctx.text)
        except Exception as e:
            logger.warning(f"[filter] interpreter failed: {e}")
            return None
        if not intent.matches or intent.problem:
            if intent.problem:
                logger.info(f"[filter] declined {ctx.raw!r}: {intent.problem}")
            return None
        groups = intent.by_dimension()
        if not _uncharted_ok(ctx, groups, self.name):
            return None
        charts = _choose_charts([ms[0].dim for ms in groups.values()], _active_dashboard_id(ctx))
        if not charts:
            logger.info(f"[filter] declined {ctx.raw!r}: no chart or same-metric charts show the filters")
            return None
        return {"charts": charts, "groups": groups}

    def score(self, ctx: QueryContext) -> float:
        return 0.85 if self._plan(ctx) else 0.0

    def handle(self, ctx: QueryContext) -> Optional[Dict[str, Any]]:
        plan = self._plan(ctx)
        if not plan:
            return None
        charts, groups = plan["charts"], plan["groups"]
        chart = charts[0]
        ds = chart.get("dataset") or {}
        metric, _, _ = catalog.metric_sql(chart)
        base = list(dict.fromkeys(c for ch in charts for c in catalog.where_conditions(ch)))
        picked, tag_parts, labels = _value_conditions(groups)

        def count(conds: List[str]) -> Tuple[str, Optional[int]]:
            sql = " ".join(f"SELECT {metric} FROM {catalog.from_clause(ds)}{_where(conds)};".split())
            rows = catalog.run_sql(ds, sql, raise_on_error=True) or []
            try:
                return sql, int((rows[0][0] if rows else 0) or 0)
            except (TypeError, ValueError):
                return sql, None

        sql, value = count(base + picked)
        if value is None:
            return None
        if value == 0 and base and count(picked)[1]:
            # The records exist but the chart's own filters leave them out (the staff-type chart
            # counts only some staff types): the chart cannot answer this, so let others try.
            logger.info(f"[filter] declined {ctx.raw!r}: chart filters exclude {tag_parts}")
            return None

        subject = (ds.get("table_name") or "records").replace("_", " ")
        tag = " - ".join(tag_parts)
        name, source = _source(charts)
        text = f"There are **{value:,}** {subject} with {' and '.join(labels)} (from {source})."
        result = {
            "title": name,
            "value": f"{value:,}",
            "numeric_value": value,
            "category": name,
            "target_kpi": f"slice_{chart.get('slice_id')}",
            "filter_tag": tag,
            "matched_slices": {tag: value},
            "auth_text": text,
            "sql": sql,
            "slice_id": chart.get("slice_id"),
            "dashboard_id": chart.get("dashboard_id"),
            "db": catalog.db_label_for(ds),
            "intent_summary": f"Count of {subject} filtered by {' and '.join(labels)}.",
        }

        # Several values of one dimension ("primary and secondary schools"): the total, plus
        # each value's own count, from one GROUP BY on the same chart and filters.
        multi = [ms for ms in groups.values() if len({m.value for m in ms}) > 1]
        if len(multi) == 1 and value:
            d = multi[0][0].dim
            parts_sql = " ".join(
                f"SELECT CAST({d.expr} AS TEXT), {metric} FROM {catalog.from_clause(ds)}{_where(base + picked)} "
                f"GROUP BY 1 ORDER BY 2 DESC;".split())
            rows = catalog.run_sql(ds, parts_sql, raise_on_error=True) or []
            parts = [(str(g).strip(), int(v or 0)) for g, v in rows if g is not None]
            if len(parts) >= 2:
                shown = "; ".join(f"{g}: **{v:,}** ({v / value * 100:.1f}%)" for g, v in parts)
                result.update(
                    auth_text=f"{text} By {d.label.replace('_', ' ')}: {shown}.",
                    matched_slices={g: v for g, v in parts},
                    comparison=[{"label": g, "value": v, "pct": round(v / value * 100, 1)} for g, v in parts],
                    sql=f"{sql}\n\n{parts_sql}",
                )
        logger.info(f"[filter] {ctx.raw!r} -> {tag} on {name!r} = {value}")
        return result


# ── Ranking agent: "which <dimension> has the most …" ────────────────────────

# Words that ask for a ranking, and the words that end the "which <dimension>" phrase. Like the
# count phrases above these are question grammar, not data.
_MOST = {"most", "highest", "maximum", "max", "largest", "biggest", "top", "greatest", "majority"}
_LEAST = {"least", "lowest", "minimum", "min", "smallest", "fewest", "bottom"}
_ASKERS = {"which", "what"}
_PHRASE_LEAD = {"is", "are", "was", "were", "the", "a", "an"}
_PHRASE_END = {
    "has", "have", "had", "is", "are", "was", "were", "with", "get", "gets", "got", "does", "do", "did",
    "contain", "contains", "hold", "holds", "employ", "employs", "in", "of", "for", "by", "among", "having",
} | _MOST | _LEAST


def _group_phrase(lower: str) -> Set[str]:
    """Stems of the words after "which"/"what" ("which school type has …" -> school, type)."""
    toks = [w for w, _, _ in words(lower)]
    for i, w in enumerate(toks):
        if w in _ASKERS:
            rest = toks[i + 1:]
            while rest and rest[0] in _PHRASE_LEAD:
                rest = rest[1:]
            phrase = []
            for t in rest:
                if t in _PHRASE_END:
                    break
                phrase.append(t)
            if phrase:
                return content_stems(" ".join(phrase))
    return set()


class RankingAgent(BaseAgent):
    name = "ranking"
    description = "Which value of a chart dimension has the most/least records, with any filters (chart-aligned)"

    def _plan(self, ctx: QueryContext) -> Optional[Dict[str, Any]]:
        if "ranking" not in ctx.scratch:
            ctx.scratch["ranking"] = self._make_plan(ctx)
        return ctx.scratch["ranking"]

    def _make_plan(self, ctx: QueryContext) -> Optional[Dict[str, Any]]:
        toks = {w for w, _, _ in words(ctx.lower)}
        most, least = bool(toks & _MOST), bool(toks & _LEAST)
        if most == least:
            return None                                   # not a ranking, or both directions
        catalog.refresh()
        idx = _build_index()
        q = content_stems(ctx.text)
        phrase = _group_phrase(ctx.lower) or q
        subjects = idx.record_subjects

        # The dimension to rank: a charted one whose name the "which …" phrase gives
        # ("which school type" -> school type; "which school" -> associated school). Ties go to
        # the dimension whose dataset the rest of the question is about ("… the most staff").
        scored = []
        for d in idx.dims:
            if not d.charts:
                continue
            name_words = stems_of([d.label])
            own = name_words - subjects
            if not ((own & phrase) or (phrase and phrase <= name_words)):
                continue
            ds_id = d.dataset.get("id")
            about = len(q & (idx.structure.get(ds_id, set()) | idx.value_words.get(ds_id, set())))
            scored.append(((bool(own) and own <= phrase, len(name_words & q), about), d))
        if not scored:
            return None
        scored.sort(key=lambda s: s[0], reverse=True)
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            logger.info(f"[ranking] declined {ctx.raw!r}: dimension unclear "
                        f"({[d.label for _, d in scored[:2]]})")
            return None
        dim = scored[0][1]

        try:
            intent = interpret(ctx.text, dataset_id=dim.dataset.get("id"))
        except Exception as e:
            logger.warning(f"[ranking] interpreter failed: {e}")
            return None
        if intent.problem:
            logger.info(f"[ranking] declined {ctx.raw!r}: {intent.problem}")
            return None
        groups = {k: ms for k, ms in intent.by_dimension().items() if k != dim.key}
        if not _uncharted_ok(ctx, groups, self.name):
            return None
        charts = _choose_charts([dim] + [ms[0].dim for ms in groups.values()], _active_dashboard_id(ctx))
        if not charts:
            logger.info(f"[ranking] declined {ctx.raw!r}: no chart shows {dim.label} with the filters")
            return None
        return {"dim": dim, "groups": groups, "charts": charts, "descending": most}

    def score(self, ctx: QueryContext) -> float:
        return 0.85 if self._plan(ctx) else 0.0

    def handle(self, ctx: QueryContext) -> Optional[Dict[str, Any]]:
        plan = self._plan(ctx)
        if not plan:
            return None
        dim, groups, charts, descending = plan["dim"], plan["groups"], plan["charts"], plan["descending"]
        chart = next((c for c in charts if dim.key in _chart_dims(c)), charts[0])
        ds = chart.get("dataset") or {}
        metric, _, _ = catalog.metric_sql(chart)
        base = list(dict.fromkeys(c for ch in charts for c in catalog.where_conditions(ch)))
        picked, tag_parts, labels = _value_conditions(groups)

        sql = " ".join(
            f"SELECT CAST({dim.expr} AS TEXT), {metric} FROM {catalog.from_clause(ds)}"
            f"{_where(base + picked + [f'{dim.expr} IS NOT NULL'])} "
            f"GROUP BY 1 ORDER BY 2 {'DESC' if descending else 'ASC'};".split())
        rows = catalog.run_sql(ds, sql, raise_on_error=True) or []
        ranked = [(str(g).strip(), int(v or 0)) for g, v in rows if g is not None and str(g).strip()]
        if not ranked:
            return None
        total = sum(v for _, v in ranked)
        top_value = ranked[0][1]
        leaders = [g for g, v in ranked if v == top_value]
        leader = " and ".join(leaders)

        subject = (ds.get("table_name") or "records").replace("_", " ")
        scope = f" with {' and '.join(labels)}" if labels else ""
        word = "most" if descending else "fewest"
        pct = f" ({top_value / total * 100:.1f}% of {total:,})" if total else ""
        others = [f"{g} ({v:,})" for g, v in ranked[len(leaders):len(leaders) + 3]]
        name, source = _source(charts)
        text = (f"**{leader}** {'have' if len(leaders) > 1 else 'has'} the {word} {subject}{scope}: "
                f"**{top_value:,}**{pct}." + (f" Next: {', '.join(others)}." if others else "")
                + f" (By {dim.label.replace('_', ' ')}, from {source}.)")
        tag = " - ".join([leader] + tag_parts)
        logger.info(f"[ranking] {ctx.raw!r} -> {tag} on {name!r} = {top_value}")
        return {
            "title": name,
            "value": f"{top_value:,}",
            "numeric_value": top_value,
            "category": name,
            "target_kpi": f"slice_{chart.get('slice_id')}",
            "filter_tag": tag,
            "matched_slices": {g: v for g, v in ranked[:10]},
            "auth_text": text,
            "sql": sql,
            "slice_id": chart.get("slice_id"),
            "dashboard_id": chart.get("dashboard_id"),
            "db": catalog.db_label_for(ds),
            "intent_summary": f"{dim.label.replace('_', ' ').title()} with the {word} {subject}{scope}.",
        }
