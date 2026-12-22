"""
Dynamic Schema Capability Grounding & Whole-Question Constraint Verification
═══════════════════════════════════════════════════════════════════════════════
1. Builds a live schema capability vocabulary purely from Superset metadata
   (datasets, non-PII columns, virtual SQL definitions, chart titles/dimensions,
   adhoc filter literals, and cached categorical values).
2. Verifies whether ALL non-grammar concepts in a user question actually exist
   in the live schema (preventing out-of-schema queries such as attendance,
   leaves, dependents/children, salaries, or missing facilities from slipping
   through just because they mention "employees" or "schools").
3. Verifies whether a candidate chart or subagent covers every filter and
   projection requirement in the question (preventing partial chart fallbacks
   such as returning Total Employees = 21,167 when extra constraints exist).
═══════════════════════════════════════════════════════════════════════════════
"""

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

try:
    from ai_integration.agents.text_match import STOP_WORDS, content_stems, stem, stems_of  # type: ignore
    from ai_integration.dynamic_catalog import dynamic_catalog as catalog  # type: ignore
except ImportError:
    from agents.text_match import STOP_WORDS, content_stems, stem, stems_of  # type: ignore
    from dynamic_catalog import dynamic_catalog as catalog  # type: ignore


# Universal query/analytics grammar & quantifiers (dataset-agnostic language structure)
_QUERY_GRAMMAR_WORDS: FrozenSet[str] = frozenset({
    "how", "many", "much", "atleast", "least", "most", "more", "less", "fewer", "greater",
    "equal", "above", "below", "over", "under", "between", "minimum", "min", "maximum", "max",
    "highest", "lowest", "top", "bottom", "average", "avg", "mean", "median", "sum", "total",
    "count", "counts", "counted", "percentage", "percent", "pct", "share", "ratio", "ratios",
    "proportion", "difference", "compare", "compared", "comparison", "versus", "vs",
    "bifurcation", "bifurcate", "bifurcations", "breakdown", "breakup", "split", "wise",
    "distribution", "categorization", "segregation", "classification", "group", "groups",
    "rank", "ranking", "order", "ascending", "descending", "list", "lists", "listed",
    "name", "names", "named", "called", "give", "show", "tell", "find", "display", "fetch",
    "detail", "details", "detailed", "summary", "brief", "record", "records", "entry", "entries",
    "row", "rows", "currently", "active", "exist", "exists", "existing", "available",
    "registered", "recorded", "have", "has", "had", "having", "hold", "holds", "holding",
    "contain", "contains", "include", "includes", "including", "with", "without", "whom",
    "who", "whose", "which", "what", "where", "when", "why", "only", "just", "also", "plus",
    "per", "each", "every", "both", "either", "neither", "true", "false", "yes", "no", "not",
    "none", "any", "all", "some", "few", "several", "many", "multiple", "one", "two", "three",
    "four", "five", "six", "seven", "eight", "nine", "ten", "zero", "hundred", "thousand",
    "million", "first", "second", "third", "last", "latest", "earliest", "recent", "recently",
    "new", "old", "overall", "general", "various", "different", "based", "related", "regarding",
    "across", "among", "within", "since", "until", "till", "before", "after", "near", "around",
    "year", "years", "yrs", "yr", "month", "months", "week", "weeks", "day", "days", "date",
    "dates", "time", "period", "quarter", "data", "database", "dashboard", "chart", "table",
    "metric", "metrics", "column", "field", "system", "state", "department",
    "work", "working", "happen", "happened", "occur", "occurred", "belong", "belongs",
    "run", "running", "operate", "operating", "operated",
    "person", "people", "member", "members", "personnel", "number", "numbers", "figure",
    "figures", "value", "values", "wise", "please", "kindly", "like", "mean", "meant",
    "ask", "asking", "asked", "want", "wanted", "need", "needed", "know",
    "word", "words", "text", "term", "terms", "phrase", "phrases", "string", "strings",
    "substring", "letter", "letters", "character", "characters", "prefix", "suffix",
    "start", "starts", "starting", "end", "ends", "ending", "begin", "begins", "beginning",
    "match", "matches", "matching", "containing", "keyword", "keywords", "pattern",
    "spelled", "spelling",
    "same", "balanced", "evenly", "exceed", "exceeds", "exceeding", "outnumber",
    "outnumbers", "twice", "double", "triple", "half", "tied", "tie",
})

_QUERY_GRAMMAR_STEMS: FrozenSet[str] = frozenset({stem(w) for w in _QUERY_GRAMMAR_WORDS})

# Generic SQL schema/audit boilerplate tokens that should not ground domain concepts on their own
_TECHNICAL_COL_NOISE: FrozenSet[str] = frozenset({
    "is", "has", "was", "can", "at", "by", "in", "of", "to", "under", "which",
    "id", "no", "num", "url", "uri", "logo", "img", "form", "json", "xml", "html",
    "index", "idx", "flag", "code", "created", "updated", "deleted", "modified",
    "archived", "active", "disabled", "enabled", "clean", "raw", "temp", "tmp",
    "bucket", "user",
})

_ENTITY_LIST_RE = re.compile(
    r"\b(?:list|show|give|get|fetch|display|tell)\b.{0,28}\b(?:names?|emails?|phones?|contacts?|ids?)\b"
    r"|\bnames?\s+of\b"
    r"|\bwho\s+(?:are|is)\s+(?:not\s+)?(?:the\s+)?[a-z]+\b"
    r"|\bname\s+of\s+(?:the\s+|a\s+|an\s+)?[a-z]+\b",
    re.IGNORECASE,
)


def requests_entity_list(question: str) -> bool:
    """True when the user asks for row-level entity names/IDs rather than an aggregate count/chart."""
    q = (question or "").strip()
    if not q:
        return False
    return bool(_ENTITY_LIST_RE.search(q))


_RANGE_BUCKET_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*(?:-|–|—|\bto\b)\s*(\d+(?:\.\d+)?)(?!\d)", re.IGNORECASE)
_PLUS_BUCKET_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*\+")
_SQL_THEN_LIT_RE = re.compile(r"\b(?:THEN|ELSE)\s+'([^']+)'", re.IGNORECASE)


def _parse_numeric_bucket(label: str) -> Optional[Tuple[str, float, Optional[float]]]:
    """Parse a numeric range bucket from a live chart dimension label (e.g. '0-5', '20+')."""
    txt = str(label or "")
    m = _RANGE_BUCKET_RE.search(txt)
    if m:
        lo, hi = sorted((float(m.group(1)), float(m.group(2))))
        return ("between", lo, hi)
    mp = _PLUS_BUCKET_RE.search(txt)
    if mp:
        return (">", float(mp.group(1)), None)
    return None


@dataclass
class SchemaCapabilityIndex:
    built_for: float = -1.0
    table_stems: Set[str] = field(default_factory=set)
    column_stems: Set[str] = field(default_factory=set)
    safe_col_token_stems: Set[str] = field(default_factory=set)
    column_bigrams: Set[Tuple[str, str]] = field(default_factory=set)
    chart_stems: Set[str] = field(default_factory=set)
    value_stems: Set[str] = field(default_factory=set)
    db_values_loaded: bool = False
    slice_stems_by_id: Dict[int, Set[str]] = field(default_factory=dict)
    chart_numeric_buckets: Dict[Tuple[str, float, Optional[float]], Set[str]] = field(default_factory=dict)

    @property
    def all_known_stems(self) -> Set[str]:
        return self.table_stems | self.column_stems | self.chart_stems | self.value_stems


_index = SchemaCapabilityIndex()


def _expand_dataset_synonyms(idx: SchemaCapabilityIndex, raw_cols_by_ds: List[Set[str]]) -> None:
    """Expand minimal English word-form equivalents ONLY when the base term exists in the live catalog."""
    del raw_cols_by_ds
    known = idx.all_known_stems
    # Pure gender word-form equivalence when already represented in live values/charts
    if stem("female") in known:
        idx.value_stems.update({stem("women"), stem("woman")})
    if stem("male") in known:
        idx.value_stems.update({stem("men"), stem("man")})


def get_schema_index() -> SchemaCapabilityIndex:
    """Build or reuse the dynamic schema capability index synced with `dynamic_catalog`."""
    global _index
    catalog.refresh()
    if _index.built_for == catalog.last_refresh_time and (_index.table_stems or _index.chart_stems):
        return _index

    idx = SchemaCapabilityIndex(built_for=catalog.last_refresh_time)
    raw_cols_by_ds: List[Set[str]] = []
    sens_all: Set[str] = set()

    for ds in catalog.datasets.values():
        sens = catalog.sensitive_columns(ds) if hasattr(catalog, "sensitive_columns") else set()
        sens_all |= {stem(p) for c in sens for p in re.findall(r"[A-Za-z0-9]+", c)}

        if str(ds.get("schema") or "public").lower() != "public":
            idx.table_stems |= stems_of([ds.get("table_name"), ds.get("schema")])
        else:
            idx.table_stems |= stems_of([ds.get("table_name")])

        cols = catalog.dataset_column_names(ds) if hasattr(catalog, "dataset_column_names") else set((ds.get("columns") or {}).keys())
        safe_cols = {c for c in cols if c not in sens}
        raw_cols_by_ds.append(safe_cols)

        col_meta = ds.get("columns") or {}
        for col in safe_cols:
            words_in_col = [w.lower() for w in re.findall(r"[A-Za-z]+", col)]
            meaningful = [stem(w) for w in words_in_col if w not in _TECHNICAL_COL_NOISE and len(w) > 1]
            idx.safe_col_token_stems.update(meaningful)
            # Structural disambiguation for long compound columns & boolean flags:
            # promote bigrams instead of ambiguous middle modifier adjectives.
            if words_in_col and words_in_col[0] in ("is", "has", "can", "was") and len(meaningful) >= 2:
                idx.column_stems.add(meaningful[-1])
            elif len(meaningful) >= 4:
                idx.column_stems.update(meaningful[:2])
                idx.column_stems.add(meaningful[-1])
            else:
                idx.column_stems.update(meaningful)
            for a, b in zip(words_in_col, words_in_col[1:]):
                idx.column_bigrams.add((stem(a), stem(b)))
            for a, b in zip(meaningful, meaningful[1:]):
                idx.column_bigrams.add((a, b))
            vname = (col_meta.get(col) or {}).get("verbose_name")
            if vname:
                vs = stems_of([vname])
                idx.column_stems |= vs
                idx.safe_col_token_stems |= vs

        for m_name, m_info in (ds.get("metrics") or {}).items():
            idx.chart_stems |= stems_of([m_name, (m_info or {}).get("verbose_name")])

        try:
            cat_vals = catalog.categorical_values(ds)
        except Exception:
            cat_vals = {}
        if cat_vals:
            idx.db_values_loaded = True
            for vals in cat_vals.values():
                idx.value_stems |= stems_of(vals)

    for sid, s in catalog.slices.items():
        ds = s.get("dataset") or {}
        sens = catalog.sensitive_columns(ds) if hasattr(catalog, "sensitive_columns") else set()
        s_stems: Set[str] = set()
        s_stems |= stems_of([s.get("slice_name"), s.get("dashboard_title")])
        dims = catalog.breakdown_dimensions(s) if hasattr(catalog, "breakdown_dimensions") else []
        cat_map = catalog.categorical_values(ds) if idx.db_values_loaded else {}
        for expr, label in dims:
            if label in sens:
                continue
            s_stems |= stems_of([label, expr])
            dim_stems = stems_of([label]) - {stem("bucket")}
            bucket_labels: List[str] = []
            for c_name, c_vals in cat_map.items():
                if c_name.lower() == label.lower() or c_name.lower() in expr.lower():
                    s_stems |= stems_of(c_vals)
                    bucket_labels.extend(str(v) for v in c_vals if v is not None)
            # Also extract numeric range labels from Superset CASE/calculated expressions
            if expr and re.search(r"\bCASE\b", expr, re.IGNORECASE):
                bucket_labels.extend(_SQL_THEN_LIT_RE.findall(expr))
            if dim_stems and bucket_labels:
                for b_lbl in bucket_labels:
                    parsed = _parse_numeric_bucket(b_lbl)
                    if parsed is not None:
                        idx.chart_numeric_buckets.setdefault(parsed, set()).update(dim_stems)
        if hasattr(catalog, "slice_filter_literals"):
            lits = catalog.slice_filter_literals(s)
            s_stems |= stems_of(lits)
            idx.value_stems |= stems_of(lits)
        # Ensure metric label stems are captured
        _, m_label, _ = catalog.metric_sql(s)
        if m_label and m_label.lower() != "count":
            s_stems |= stems_of([m_label])
        idx.chart_stems |= (s_stems - sens_all)
        idx.slice_stems_by_id[int(sid)] = s_stems

    _expand_dataset_synonyms(idx, raw_cols_by_ds)
    # Remove grammar noise & sensitive column stems from domain knowledge sets
    idx.column_stems -= _QUERY_GRAMMAR_STEMS
    _index = idx
    return idx


def _strip_temporal_text(text: str) -> str:
    try:
        from ai_integration.agents.date_parser import parse_temporal  # type: ignore
    except ImportError:
        from agents.date_parser import parse_temporal  # type: ignore

    spec = parse_temporal(text.lower(), date.today())
    if not spec or not spec.spans:
        return text
    chars = list(text)
    for a, b in spec.spans:
        for i in range(max(0, a), min(len(chars), b)):
            chars[i] = " "
    return "".join(chars)


@dataclass
class CoverageReport:
    matched_schema: Set[str]
    constraint_stems: Set[str]
    residual_unknown: List[str]
    unknown_display_terms: List[str]
    requests_list: bool
    db_values_loaded: bool


def analyze_question_coverage(
    question: str,
    adhoc_terms: Optional[Iterable[str]] = None,
) -> CoverageReport:
    """Decompose `question` into grounded schema stems vs unexplained residual concepts."""
    idx = get_schema_index()
    clean = _strip_temporal_text(question or "")
    adhoc_stems = {stem(str(t).lower()) for t in (adhoc_terms or []) if str(t).strip()}

    raw_tokens = re.findall(r"[A-Za-z0-9]+", clean)
    matched: Set[str] = set()
    constraints: Set[str] = set()
    residual: List[str] = []
    residual_display: List[str] = []

    token_stems = [(tok, tok.lower(), stem(tok.lower())) for tok in raw_tokens]
    known_stems = idx.all_known_stems

    # Literal search values inside validated text-search clauses (e.g. "have <x> word in their name")
    # are filter values against a real non-sensitive column, not missing schema columns.
    search_lit_stems: Set[str] = set()
    try:
        try:
            from ai_integration.question_intent import analyze_intent  # type: ignore
        except ImportError:
            from question_intent import analyze_intent  # type: ignore
        it = analyze_intent(question or "")
        safe_field_stems = idx.safe_col_token_stems
        allowed_target_stems = safe_field_stems | idx.table_stems
        specific_field_stems = safe_field_stems - idx.table_stems
        for ts in getattr(it, "text_searches", None) or []:
            t_stems = [stem(w) for w in ts.target_words if w]
            if t_stems:
                target_ok = (
                    all(st in allowed_target_stems for st in t_stems)
                    and any(st in specific_field_stems for st in t_stems)
                )
            else:
                target_ok = any(st in idx.table_stems for _, _, st in token_stems)
            if target_ok:
                for p_tok in re.findall(r"[A-Za-z0-9]+", ts.pattern):
                    search_lit_stems.add(stem(p_tok.lower()))
    except Exception:
        pass

    # Track bigrams matching technical column phrases (e.g. "present school" -> date_of_joining_present_school)
    bigram_covered_indices: Set[int] = set()
    for i in range(len(token_stems) - 1):
        pair = (token_stems[i][2], token_stems[i + 1][2])
        if pair in idx.column_bigrams:
            bigram_covered_indices.add(i)
            bigram_covered_indices.add(i + 1)
            matched.add(pair[0])
            matched.add(pair[1])
            constraints.add(pair[0])
            constraints.add(pair[1])

    for i, (raw_tok, low, st) in enumerate(token_stems):
        if i in bigram_covered_indices:
            continue
        if len(low) <= 1 or low.isdigit() or re.fullmatch(r"\d+(?:st|nd|rd|th)", low):
            continue
        if low in STOP_WORDS or low in _QUERY_GRAMMAR_WORDS or st in _QUERY_GRAMMAR_STEMS:
            continue
        if st in search_lit_stems:
            matched.add(st)
            constraints.add(st)
            continue
        if st in adhoc_stems:
            matched.add(st)
            constraints.add(st)
            continue
        if st in known_stems or low in known_stems:
            matched.add(st)
            if st not in idx.table_stems:
                constraints.add(st)
            continue
        if st not in residual:
            residual.append(st)
            residual_display.append(low)

    return CoverageReport(
        matched_schema=matched,
        constraint_stems=constraints,
        residual_unknown=residual,
        unknown_display_terms=residual_display,
        requests_list=requests_entity_list(question),
        db_values_loaded=idx.db_values_loaded,
    )


def numeric_constraints_match_chart_buckets(question: str, intent: Any) -> bool:
    """True when ALL numeric limits in `intent` match exact live chart range buckets."""
    if not intent or not getattr(intent, "numeric", None):
        return False
    if getattr(intent, "negations", None) or getattr(intent, "asks_for_rows", False) or getattr(intent, "text_searches", None) or getattr(intent, "group_condition", ""):
        return False
    idx = get_schema_index()
    if not idx.chart_numeric_buckets:
        return False
    q_stems = content_stems(question or "")
    for c in intent.numeric:
        hi = float(c.value_hi) if c.value_hi is not None else None
        key = (str(c.op), float(c.value), hi)
        dim_stems = idx.chart_numeric_buckets.get(key)
        if not dim_stems or not (q_stems & dim_stems):
            return False
    return True


def slice_covers_question(
    question: str,
    slice_info: Dict[str, Any],
    extra_covered_stems: Optional[Iterable[str]] = None,
) -> bool:
    """Return True only when the Superset slice accounts for EVERY constraint in `question`."""
    if requests_entity_list(question):
        return False
    report = analyze_question_coverage(question)
    if not report.db_values_loaded:
        # Without live Postgres distinct column values cached, value constraints cannot be
        # verified statically against slice dimensions; defer to downstream SQL execution.
        return True
    if report.residual_unknown:
        return False
    if not report.constraint_stems:
        return True

    idx = get_schema_index()
    sid = slice_info.get("slice_id")
    covered = set(idx.slice_stems_by_id.get(int(sid), set())) if sid is not None else set()
    if not covered:
        covered = stems_of([slice_info.get("slice_name"), slice_info.get("dashboard_title")])
    if extra_covered_stems:
        covered |= {stem(str(x).lower()) for x in extra_covered_stems if str(x).strip()}

    if stem("female") in covered:
        covered.update({stem("women"), stem("woman")})
    if stem("male") in covered:
        covered.update({stem("men"), stem("man")})

    uncovered = report.constraint_stems - covered - idx.table_stems
    return not bool(uncovered)


def format_capabilities_summary(missing_terms: Optional[List[str]] = None) -> str:
    """Generate a live capability explanation strictly from Superset metadata."""
    catalog.refresh()
    ds_names = sorted({
        str(ds.get("table_name") or "").replace("_", " ").strip()
        for ds in catalog.datasets.values()
        if str(ds.get("schema") or "public").lower() != "public" and ds.get("table_name")
    })
    dims: List[str] = []
    for s in catalog.slices.values():
        for _, label in (catalog.breakdown_dimensions(s) if hasattr(catalog, "breakdown_dimensions") else []):
            clean = label.replace("_", " ").strip().lower()
            if clean and clean not in dims:
                dims.append(clean)
        if len(dims) >= 8:
            break

    chart_examples = []
    for s in catalog.slices.values():
        n = str(s.get("slice_name") or "").strip()
        if n and n not in chart_examples:
            chart_examples.append(f'"{n}"')
        if len(chart_examples) == 3:
            break

    subject_text = " and ".join(ds_names) if ds_names else "dashboard records"
    missing_clause = ""
    if missing_terms:
        shown = ", ".join(f'"{t}"' for t in missing_terms[:4])
        missing_clause = f" because these SamarthX {subject_text} datasets do not include {shown} records"

    cap_clause = (
        f"Available fields and charts cover dimensions like {', '.join(dims)}"
        if dims else f"Available charts include {', '.join(chart_examples)}"
    )
    return (
        f"Sorry, I can't answer that{missing_clause}. {cap_clause}"
        + (f" (e.g., {', '.join(chart_examples)})." if dims and chart_examples else ".")
    )
