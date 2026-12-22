"""
Question intent: WHAT is being asked, and in which direction.

The chart agents and the schema grounding decide whether the *words* of a question exist in
the data. This module decides whether the *shape* of the question can be answered at all:

    kind          count | list | breakdown | ranking | ratio | average | trend | comparison | other
    constraints   numeric limits  ("less than 18", "more than 5", "between 20 and 30")
    negations     words that flip a filter ("not", "except", "excluding", "other than", "without")

Why it matters (the bug this fixes): "give me the list of employees who are less than the age
of 18 years?" contains only words that exist in the data (employees, age...), so it was routed
to the "Total Employees" chart and answered with 21,167 - a list answered with a total, and a
"less than 18" filter that was silently dropped.

Rules enforced with this module:
  * a request for rows (list/names/who) is never answered with a chart number; the assistant
    only reports aggregates, so it explains that and suggests the count form instead;
  * a numeric limit can only be applied by SQL on a real, non-sensitive column. If the
    measured thing ("age") is not a column, the question is unsupported; if it is, the chart
    agents are skipped and the generated SQL is checked for the same number and direction;
  * a negation can only be answered by SQL that really negates; chart agents are skipped and
    the generated SQL is checked.

Nothing here lists dataset values. The only fixed vocabulary is English grammar (comparators,
negators, question words).
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    from ai_integration.agents.text_match import STOP_WORDS, stem  # type: ignore
except ImportError:  # pragma: no cover - script-style imports
    from agents.text_match import STOP_WORDS, stem  # type: ignore


# ── English grammar ──────────────────────────────────────────────────────────

_LT = (r"less\s+than|lesser\s+than|fewer\s+than|lower\s+than|smaller\s+than|younger\s+than|under|below|"
       r"upto|up\s+to|at\s+most|no\s+more\s+than|not\s+more\s+than|maximum\s+of|max\s+of|<=|<")
_GT = (r"more\s+than|greater\s+than|higher\s+than|larger\s+than|older\s+than|over|above|exceeding|exceeds|"
       r"beyond|at\s+least|no\s+less\s+than|not\s+less\s+than|minimum\s+of|min\s+of|>=|>")
_EQ = r"equal\s+to|equals|exactly|aged|age\s+of|of\s+age|=="

_CMP_RE = re.compile(
    rf"(?P<lt>\b(?:{_LT})\b|<=|<)|(?P<gt>\b(?:{_GT})\b|>=|>)|(?P<eq>\b(?:{_EQ})\b)",
    re.IGNORECASE,
)
# comparator, up to three filler words, a number, then an optional unit / measured word
_NUM_AFTER_CMP_RE = re.compile(
    r"(?P<cmp><=|>=|<|>|\b(?:" + _LT + "|" + _GT + "|" + _EQ + r")\b)"
    r"(?P<filler>(?:\s+[A-Za-z']+){0,3}?)\s*(?P<num>\d+(?:\.\d+)?)"
    r"(?:\s*(?P<unit>%|[A-Za-z]+))?",
    re.IGNORECASE,
)
_BETWEEN_RE = re.compile(
    r"\bbetween\s+(?P<a>\d+(?:\.\d+)?)\s*(?:and|to|-)\s*(?P<b>\d+(?:\.\d+)?)(?:\s*(?P<unit>%|[A-Za-z]+))?",
    re.IGNORECASE,
)
# "18 or more", "5 and above", "30 years and below"
_NUM_THEN_CMP_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>[A-Za-z]+)?\s*(?:or|and)\s+(?P<dir>more|above|over|older|greater|less|below|under|younger|fewer|lower)\b",
    re.IGNORECASE,
)

# Words that make a "number after a comparator" a time window, not a limit on a value.
_TIME_FILLER = {"last", "past", "previous", "next", "coming", "recent", "since", "ago", "month", "months",
                "week", "weeks", "day", "days"}

_NEGATION_RE = re.compile(
    r"\b(?:not|never|without|except|excepting|excluding|exclude|excludes|excluded|other\s+than|apart\s+from|"
    r"aside\s+from|besides|neither|nor|isn'?t|aren'?t|wasn'?t|weren'?t|don'?t|doesn'?t|didn'?t|hasn'?t|"
    r"haven'?t|hadn'?t|won'?t|cannot|can'?t|except\s+for)\b",
    re.IGNORECASE,
)

_COUNT_RE = re.compile(r"\bhow\s+many\b|\bnumber\s+of\b|\bcount\b|\bcounts\b|\bnos?\.?\s+of\b|\btotal\b", re.IGNORECASE)
_BREAKDOWN_RE = re.compile(
    r"\b(?:break\s?down|break\s?up|bifurcat\w*|distribution|split|categori[sz]ation|segregat\w*|classif\w*|"
    r"\w+[-\s]wise|by\s+\w+|per\s+\w+|each)\b", re.IGNORECASE)
_RANK_RE = re.compile(r"\b(?:top|bottom|highest|lowest|most|least|largest|smallest|biggest|rank\w*|maximum|minimum)\b", re.IGNORECASE)
_RATIO_RE = re.compile(r"\b(?:percent\w*|percentage|share|ratio|proportion|fraction|%)", re.IGNORECASE)
_AVG_RE = re.compile(r"\b(?:average|avg|mean|median)\b", re.IGNORECASE)
_TREND_RE = re.compile(r"\b(?:trend|timeline|growth|over\s+time|month[-\s]wise|year[-\s]wise|daily|monthly|yearly)\b", re.IGNORECASE)
_COMPARE_RE = re.compile(r"\b(?:compare|compared|comparison|versus|vs\.?|difference\s+between)\b", re.IGNORECASE)

# Asking for rows rather than a number.
_LIST_VERB_RE = re.compile(r"\b(?:list|lists|listing|enumerate|name|names|show|display|give|get|fetch|provide|tell|find|see|print|export|download)\b", re.IGNORECASE)
_WHO_RE = re.compile(r"\bwho\s+(?:are|is|all|were|was|have|has|had|do|does|did|work\w*|teach\w*|belong\w*)\b|\bwhom\b|\bwhose\b", re.IGNORECASE)
_WHICH_RE = re.compile(r"\bwhich\s+(?:\w+\s+){0,2}?(?:are|is|have|has|had|do|does|work\w*|teach\w*|belong\w*)\b", re.IGNORECASE)
_ROWS_RE = re.compile(r"\b(?:list|lists|names?|details?|detailed|profiles?|records?\s+of|rows?|each\s+and\s+every|every\s+single)\b", re.IGNORECASE)
_NAME_OF_RE = re.compile(r"\bnames?\s+of\b|\bwho\s+(?:are|is)\b", re.IGNORECASE)

_AGGREGATE_HINT_RE = re.compile(
    "|".join(p.pattern for p in (_COUNT_RE, _BREAKDOWN_RE, _RANK_RE, _RATIO_RE, _AVG_RE, _TREND_RE, _COMPARE_RE)),
    re.IGNORECASE,
)

# Domain-agnostic words around a number that are not the thing being measured.
_MEASURE_NOISE = {
    "year", "yr", "month", "week", "day", "old", "than", "of", "the", "is", "are", "be", "to", "and",
    "or", "who", "that", "which", "with", "have", "has", "having", "in", "at", "for", "a", "an", "their", "his", "her",
    "percent", "pct", "number", "count", "total", "them", "those", "these", "it", "its", "only", "just", "about",
    "approximately", "around", "nearly", "almost", "exactly", "equal", "equals", "any", "all", "some", "there",
}


@dataclass
class NumericConstraint:
    op: str                       # "<", "<=", ">", ">=", "=", "between"
    value: float
    value_hi: Optional[float] = None
    unit: str = ""
    measure_words: List[str] = field(default_factory=list)   # words around the number that name the measured thing
    text: str = ""

    def describe(self) -> str:
        if self.op == "between":
            core = f"between {self.value:g} and {self.value_hi:g}"
        else:
            word = {"<": "less than", "<=": "at most", ">": "more than", ">=": "at least", "=": "exactly"}[self.op]
            core = f"{word} {self.value:g}"
        return (core + (f" {self.unit}" if self.unit else "")).strip()


_SEARCH_META_WORDS = frozenset({
    "word", "words", "term", "terms", "text", "phrase", "phrases", "string", "strings",
    "substring", "letter", "letters", "character", "characters", "prefix", "suffix",
    "keyword", "keywords", "pattern", "value", "values",
})
_CLAUSE_STOP_WORDS = frozenset({
    "and", "or", "but", "who", "whom", "whose", "which", "that", "where", "when",
    "with", "without", "for", "from", "are", "is", "was", "were", "have", "has", "had",
})
_SEARCH_CMP_WORDS = frozenset({
    "more", "less", "greater", "fewer", "under", "over", "between", "above", "below",
    "least", "most", "equal", "equals", "exactly",
})
_SEARCH_META_RE_PART = r"(?:word|words|term|terms|text|phrase|phrases|string|strings|substring|letter|letters|character|characters|prefix|suffix|keyword|keywords)"

_CONTAINS_SEARCH_RE = re.compile(
    rf"\b(?P<verb>have|has|having|with|contain|contains|containing|include|includes|including|match|matches|matching)\s+"
    rf"(?:(?:a|an|the)\s+)?"
    rf"(?:(?P<pre_meta>{_SEARCH_META_RE_PART})\s+(?:called\s+|named\s+)?)?"
    rf"(?P<pat>'[^']{{1,50}}'|\"[^\"]{{1,50}}\"|[A-Za-z0-9][A-Za-z0-9._\-\s]{{0,38}}?)\s+"
    rf"(?:(?P<post_meta>{_SEARCH_META_RE_PART})\s+)?"
    rf"\b(?:in|inside|within)\s+(?:(?P<poss>their|its|his|her)\s+|the\s+)?"
    rf"(?P<target>[A-Za-z][A-Za-z0-9_]*(?:\s+[A-Za-z][A-Za-z0-9_]*){{0,3}})",
    re.IGNORECASE,
)
_PREFIX_SUFFIX_RE = re.compile(
    rf"(?:(?:whose|where|with|having)\s+(?P<target>[A-Za-z][A-Za-z0-9_]*(?:\s+[A-Za-z][A-Za-z0-9_]*){{0,2}})\s+)?"
    rf"\b(?P<dir>start(?:s|ing)?|begin(?:s|ning)?|end(?:s|ing)?)\s+with\s+"
    rf"(?:(?:a|an|the)\s+)?(?:{_SEARCH_META_RE_PART}\s+)?"
    rf"(?P<pat>'[^']{{1,50}}'|\"[^\"]{{1,50}}\"|[A-Za-z0-9][A-Za-z0-9._\-]*)",
    re.IGNORECASE,
)
_NAMED_SEARCH_RE = re.compile(
    r"\b(?:named|called)\s+(?:as\s+)?"
    r"(?P<pat>'[^']{1,50}'|\"[^\"]{1,50}\"|[A-Za-z0-9][A-Za-z0-9._\-]*)",
    re.IGNORECASE,
)


@dataclass
class TextSearchConstraint:
    pattern: str
    target_words: List[str] = field(default_factory=list)
    mode: str = "contains"          # "contains" | "starts_with" | "ends_with"
    raw_text: str = ""

    def sql_like(self) -> str:
        esc = self.pattern.replace("'", "''").upper()
        if self.mode == "starts_with":
            return f"LIKE '{esc}%'"
        if self.mode == "ends_with":
            return f"LIKE '%{esc}'"
        return f"LIKE '%{esc}%'"

    def describe(self) -> str:
        target = " ".join(self.target_words) or "text field"
        return f"{target} {self.mode.replace('_', ' ')} '{self.pattern}'"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pattern": self.pattern,
            "target_words": list(self.target_words),
            "mode": self.mode,
            "sql_like": self.sql_like(),
        }


_GROUP_EQUAL_RE = re.compile(
    r"\b(?:equal(?!\s+to\s+\d)|equally|same\s+(?:number|count|amount|ratio|proportion|share)|1\s*:\s*1|balanced|even(?:ly)?\s+split|tied?)\b",
    re.IGNORECASE,
)
_GROUP_COMPARATIVE_RE = re.compile(
    r"\b(?:more|less|fewer|greater|higher|lower|larger|smaller)\s+(?!than\s+\d)(?:[a-z]+\s+){1,5}?than\s+(?!\d)[a-z]+"
    r"|\b(?:exceed(?:s|ed|ing)?|outnumber(?:s|ed|ing)?|twice|double|triple|at\s+(?:least|most)\s+as\s+many)\b",
    re.IGNORECASE,
)
_GROUP_NESTED_RE = re.compile(
    r"\b(?:how\s+many|number\s+of|count\s+of|total)\b.{1,65}\b(?:in\s+which|for\s+which|such\s+that)\b",
    re.IGNORECASE,
)
_PER_GROUP_RATIO_RE = re.compile(
    r"\b(?:for\s+each|per|each)\s+[a-z]+\b.{0,35}\b(?:ratio|proportion|percentage|percent|share|balance)\b"
    r"|\b(?:ratio|proportion|percentage|percent|share)\b.{0,30}\b(?:for\s+each|per)\s+[a-z]+\b",
    re.IGNORECASE,
)


_GROUP_APPROX_EQUAL_RE = re.compile(
    r"\b(?:near(?:ly)?|almost|approx(?:imately)?|roughly|about|close\s+to)\s+"
    r"(?:equal|equally|the\s+same|same|balanced|1\s*:\s*1)\b",
    re.IGNORECASE,
)


def _detect_group_condition(low: str) -> str:
    """Detect domain-agnostic per-group / nested relational conditions that charts cannot compute."""
    if _GROUP_APPROX_EQUAL_RE.search(low):
        return "approx_equal"
    if _GROUP_EQUAL_RE.search(low):
        return "equal"
    if _GROUP_COMPARATIVE_RE.search(low):
        return "comparative"
    if _PER_GROUP_RATIO_RE.search(low):
        return "per_group_ratio"
    if _GROUP_NESTED_RE.search(low):
        return "nested_clause"
    return ""


@dataclass
class QuestionIntent:
    text: str
    kind: str = "other"
    asks_for_rows: bool = False
    numeric: List[NumericConstraint] = field(default_factory=list)
    negations: List[str] = field(default_factory=list)
    text_searches: List[TextSearchConstraint] = field(default_factory=list)
    group_condition: str = ""
    kinds_seen: List[str] = field(default_factory=list)

    @property
    def needs_sql_filter(self) -> bool:
        """True when a filter exists that no chart can apply (numeric limit, negation, text search, or group condition)."""
        return bool(self.numeric or self.negations or self.text_searches or self.group_condition)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "asks_for_rows": self.asks_for_rows,
            "numeric": [c.describe() for c in self.numeric],
            "negations": list(self.negations),
            "text_searches": [t.to_dict() for t in self.text_searches],
            "group_condition": self.group_condition,
        }


# ── Analysis ─────────────────────────────────────────────────────────────────

def _dir_op(word: str) -> str:
    w = word.lower()
    return "<" if w in ("less", "below", "under", "younger", "fewer", "lower") else ">"


def _constraint_from_cmp(m: "re.Match[str]") -> Optional[NumericConstraint]:
    cmp_raw = re.sub(r"\s+", " ", m.group("cmp").lower())
    filler = [w.lower() for w in re.findall(r"[A-Za-z']+", m.group("filler") or "")]
    if any(w in _TIME_FILLER for w in filler):
        return None                      # "over the last 5 years": a time window, the timeline agent's job
    unit = (m.group("unit") or "").lower()
    if cmp_raw in ("<", "<=", ">", ">="):
        op = cmp_raw
    elif re.fullmatch(_LT, cmp_raw):
        op = "<=" if cmp_raw in ("upto", "up to", "at most", "no more than", "not more than", "maximum of", "max of") else "<"
    elif re.fullmatch(_GT, cmp_raw):
        op = ">=" if cmp_raw in ("at least", "no less than", "not less than", "minimum of", "min of") else ">"
    else:
        op = "="
    if cmp_raw in ("aged", "age of", "of age") and not unit:
        unit = ""
    measure = [w for w in filler + ([unit] if unit and unit != "%" else []) if w not in _MEASURE_NOISE and len(w) > 1]
    if cmp_raw in ("older than", "younger than", "aged", "age of", "of age"):
        measure.append("age")
    return NumericConstraint(op, float(m.group("num")), None, unit, measure, m.group(0).strip())


def _temporal_spans(text: str) -> List[Tuple[int, int]]:
    try:
        from ai_integration.agents.date_parser import parse_temporal  # type: ignore
    except ImportError:  # pragma: no cover
        from agents.date_parser import parse_temporal  # type: ignore
    from datetime import date
    try:
        spec = parse_temporal(text.lower(), date.today())
    except Exception:
        return []
    return list(spec.spans) if spec and getattr(spec, "spans", None) else []


def _clean_search_pattern(raw_pat: str) -> Tuple[str, bool]:
    """Return (cleaned_pattern, was_quoted) without altering intentional quoted literals."""
    s = (raw_pat or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1].strip(), True
    tokens = [w for w in s.split() if w]
    while tokens and (tokens[0].lower() in _SEARCH_META_WORDS or tokens[0].lower() in STOP_WORDS):
        tokens.pop(0)
    while tokens and (tokens[-1].lower() in _SEARCH_META_WORDS or tokens[-1].lower() in STOP_WORDS):
        tokens.pop()
    return " ".join(tokens).strip(), False


def _clean_target_words(raw_target: str) -> List[str]:
    out: List[str] = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9_]*", raw_target or ""):
        low = w.lower()
        if low in _CLAUSE_STOP_WORDS:
            break
        if low in STOP_WORDS or low in _SEARCH_META_WORDS:
            continue
        out.append(low)
    return out


def _extract_text_searches(text: str) -> List[TextSearchConstraint]:
    found: List[TextSearchConstraint] = []
    seen_spans: List[Tuple[int, int]] = []

    def overlaps(span: Tuple[int, int]) -> bool:
        return any(span[0] < e and s < span[1] for s, e in seen_spans)

    for m in _CONTAINS_SEARCH_RE.finditer(text):
        if overlaps(m.span()):
            continue
        verb = m.group("verb").lower()
        pat, quoted = _clean_search_pattern(m.group("pat"))
        has_meta = bool(m.group("pre_meta") or m.group("post_meta"))
        has_poss = bool(m.group("poss"))
        # For generic "with", require a syntactic search cue (quotes, meta-word like "word", or possessive)
        # so phrases like "teachers with experience in primary schools" stay ordinary schema queries.
        if verb == "with" and not (quoted or has_meta or has_poss):
            continue
        if not pat:
            continue
        pat_words = {w.lower() for w in re.findall(r"[A-Za-z]+", pat)}
        if not quoted and (pat_words & _SEARCH_CMP_WORDS):
            continue
        target_words = _clean_target_words(m.group("target"))
        if not target_words:
            continue
        found.append(TextSearchConstraint(pattern=pat, target_words=target_words, mode="contains", raw_text=m.group(0).strip()))
        seen_spans.append(m.span())

    for m in _PREFIX_SUFFIX_RE.finditer(text):
        if overlaps(m.span()):
            continue
        pat, _ = _clean_search_pattern(m.group("pat"))
        if not pat:
            continue
        direction = m.group("dir").lower()
        mode = "ends_with" if direction.startswith("end") else "starts_with"
        target_words = _clean_target_words(m.group("target") or "")
        found.append(TextSearchConstraint(pattern=pat, target_words=target_words, mode=mode, raw_text=m.group(0).strip()))
        seen_spans.append(m.span())

    for m in _NAMED_SEARCH_RE.finditer(text):
        if overlaps(m.span()):
            continue
        pat, quoted = _clean_search_pattern(m.group("pat"))
        if not pat or (not quoted and pat.lower() in STOP_WORDS):
            continue
        found.append(TextSearchConstraint(pattern=pat, target_words=["name"], mode="contains", raw_text=m.group(0).strip()))
        seen_spans.append(m.span())

    return found


def analyze_intent(question: str) -> QuestionIntent:
    text = re.sub(r"\s+", " ", (question or "").strip())
    intent = QuestionIntent(text=text)
    if not text:
        return intent
    low = text.lower()

    # text-search constraints ("have test word in their name", "starts with 'st'", "named 'abc'")
    intent.text_searches = _extract_text_searches(text)

    # numeric constraints ("less than 18 years", "between 20 and 30", "5 or more")
    seen_spans: List[Tuple[int, int]] = []
    for m in _BETWEEN_RE.finditer(text):
        unit = (m.group("unit") or "").lower()
        a, b = sorted((float(m.group("a")), float(m.group("b"))))
        intent.numeric.append(NumericConstraint("between", a, b, unit, [], m.group(0)))
        seen_spans.append(m.span())
    for m in _NUM_AFTER_CMP_RE.finditer(text):
        if any(m.start() < e and s < m.end() for s, e in seen_spans):
            continue
        c = _constraint_from_cmp(m)
        if c:
            intent.numeric.append(c)
            seen_spans.append(m.span())
    for m in _NUM_THEN_CMP_RE.finditer(text):
        if any(m.start() < e and s < m.end() for s, e in seen_spans):
            continue
        unit = (m.group("unit") or "").lower()
        if unit in ("or", "and"):
            unit = ""
        intent.numeric.append(NumericConstraint(">=" if _dir_op(m.group("dir")) == ">" else "<=", float(m.group("num")), None, unit,
                                                [w for w in [unit] if w and w not in _MEASURE_NOISE], m.group(0)))

    # negation. "non-regular" / "non teaching" are values, matched by the filter agent, not negations.
    for m in _NEGATION_RE.finditer(text):
        intent.negations.append(re.sub(r"\s+", " ", m.group(0).lower()))

    # per-group / nested relational conditions ("how many X in which A and B are equal / A > B")
    intent.group_condition = "" if intent.text_searches else _detect_group_condition(low)

    # kind
    kinds: List[str] = []
    if _COMPARE_RE.search(low):
        kinds.append("comparison")
    if _RATIO_RE.search(low):
        kinds.append("ratio")
    if _AVG_RE.search(low):
        kinds.append("average")
    if _TREND_RE.search(low):
        kinds.append("trend")
    if _RANK_RE.search(low):
        kinds.append("ranking")
    if _BREAKDOWN_RE.search(low):
        kinds.append("breakdown")
    if _COUNT_RE.search(low):
        kinds.append("count")
    intent.kinds_seen = kinds

    # rows requested: a retrieval verb or "who"/"which ... are" with no aggregate wording.
    # "list the number of schools" is a count; "list of employees under 18" and "who are the
    # teachers in Pune" are lists.
    aggregate = bool(_AGGREGATE_HINT_RE.search(low))
    rows = False
    if _NAME_OF_RE.search(low) and not _COUNT_RE.search(low):
        rows = True
    elif (_WHO_RE.search(low) or _WHICH_RE.search(low)) and not aggregate:
        rows = True
    elif _ROWS_RE.search(low) and not aggregate:
        rows = True
    elif _LIST_VERB_RE.search(low) and not aggregate and re.search(r"\b(?:list|all|every|each)\b", low):
        rows = True
    elif re.search(r"\b(?:list|lists|listing)\b", low) and not re.search(r"\blist\s+(?:the\s+)?(?:number|count|total|breakdown|distribution)\b", low):
        rows = True
    intent.asks_for_rows = rows

    if rows:
        intent.kind = "list"
    elif intent.group_condition and _COUNT_RE.search(low):
        # "how many <groups> in which A to B ratio are equal" counts groups, not an overall ratio.
        intent.kind = "count"
    elif kinds:
        # "how many ... by gender" is a breakdown; plain count only when nothing else is asked
        intent.kind = next((k for k in kinds if k != "count"), "count")
    elif intent.numeric:
        intent.kind = "count"
    return intent


# ── Decisions ────────────────────────────────────────────────────────────────

@dataclass
class IntentVerdict:
    ok: bool
    category: str = "safe"          # a guardrail category when not ok
    reason: str = ""
    message: str = ""
    missing: List[str] = field(default_factory=list)


def _count_form(question: str) -> str:
    """'give me the list of employees who are less than 18' -> 'How many employees ... are there?'"""
    q = re.sub(r"\s+", " ", question.strip().rstrip("?.! "))
    q = re.sub(r"^(?:please\s+)?(?:can|could|would)\s+you\s+", "", q, flags=re.IGNORECASE)
    q = re.sub(r"^(?:please\s+)?(?:give|show|get|fetch|display|tell|provide|find|list)\s+(?:me\s+|us\s+)?"
               r"(?:the\s+|all\s+|a\s+)*(?:list|names?|details?|records?)?\s*(?:of\s+)?(?:all\s+)?(?:the\s+)?", "", q, flags=re.IGNORECASE)
    q = re.sub(r"^(?:names?|list)\s+of\s+(?:all\s+)?(?:the\s+)?", "", q, flags=re.IGNORECASE)
    m = re.match(r"^(?:who|which\s+\w+)\s+(?:are|is)\s+(?:all\s+)?(?:the\s+)?(.+)$", q, flags=re.IGNORECASE)
    if m:
        return f"How many {m.group(1)} are there?"
    return f"How many {q} are there?" if q else ""


def rows_unsupported_message(question: str) -> str:
    base = ("I can't list individual records. This assistant only reports verified totals, counts and "
            "breakdowns from the dashboard data, and personal details are never shown.")
    suggestion = _count_form(question)
    # only suggest a rewording that would actually be answered
    if suggestion:
        try:
            ok = not ungrounded_measures(analyze_intent(suggestion)) and not analyze_intent(suggestion).asks_for_rows
        except Exception:
            ok = False
        if ok:
            return f'{base} Try asking for the number instead, for example: "{suggestion}"'
    return base + " Try asking for a count or a breakdown, for example by gender, category or school type."


def _grounded_stems() -> Tuple[Set[str], Set[str]]:
    """(stems of non-sensitive column/table/value words, stems of table words) from the live schema."""
    try:
        from ai_integration.schema_grounding import get_schema_index  # type: ignore
    except ImportError:  # pragma: no cover
        from schema_grounding import get_schema_index  # type: ignore
    idx = get_schema_index()
    return idx.column_stems | idx.table_stems | idx.value_stems, set(idx.table_stems)


def ungrounded_measures(intent: QuestionIntent) -> List[str]:
    """Measured things of the numeric limits ("age", "salary") that are no non-sensitive column.

    Chart titles alone do not count: a chart called "...Experience..." does not make a numeric
    ``experience`` filter possible, only a column does. Returns [] if the schema is unavailable
    (the SQL check afterwards still applies)."""
    if not intent.numeric:
        return []
    try:
        known, _ = _grounded_stems()
    except Exception:
        return []
    if not known:
        return []
    missing: List[str] = []
    for c in intent.numeric:
        for w in c.measure_words:
            st = stem(w)
            if w in STOP_WORDS or st in known or w in known:
                continue
            if w not in missing:
                missing.append(w)
    return missing


def assess(question: str, intent: Optional[QuestionIntent] = None) -> IntentVerdict:
    """Can a question of this shape be answered at all? Used by the guardrail, before any model call.

    A request for rows is allowed through (text-to-SQL can list them) but never to a chart; what
    is declined here is a numeric limit on something that is not a column ("under the age of 18")."""
    intent = intent or analyze_intent(question)
    missing = ungrounded_measures(intent)
    if missing:
        try:
            from ai_integration.schema_grounding import format_capabilities_summary  # type: ignore
        except ImportError:  # pragma: no cover
            from schema_grounding import format_capabilities_summary  # type: ignore
        return IntentVerdict(False, "unsupported_data", f"Numeric limit on a field that does not exist: {', '.join(missing)}",
                             format_capabilities_summary(missing), missing)
    return IntentVerdict(True)


# ── Checking SQL written by the text-to-SQL service ──────────────────────────

_NEG_SQL_RE = re.compile(r"\bNOT\b|<>|!=|\bIS\s+NULL\b|\bEXCEPT\b", re.IGNORECASE)


def _number_in_sql(sql: str, value: float) -> bool:
    forms = {f"{value:g}", str(int(value)) if float(value).is_integer() else f"{value}"}
    return any(re.search(rf"(?<![\w.]){re.escape(f)}(?![\w]|\.\d)", sql) for f in forms)


def verify_sql_matches_intent(intent: QuestionIntent, sql: str) -> Optional[str]:
    """None if the SQL carries every limit and negation of the question, else the reason it does not."""
    if not intent.needs_sql_filter and not intent.asks_for_rows:
        return None
    s = (sql or "").strip()
    if not s or s.startswith("-- "):
        return "no SQL was produced, so the answer cannot be verified"
    if intent.asks_for_rows and re.match(r"^\s*SELECT\s+COUNT\s*\(", s, re.IGNORECASE) and not re.search(r"\bGROUP\s+BY\b", s, re.IGNORECASE):
        return "a list was requested but the query only returns a total"
    date_based = bool(re.search(r"\bdate_of_\w+|\bINTERVAL\b|\bAGE\s*\(|CURRENT_DATE|\bNOW\s*\(|\bEXTRACT\s*\(|::\s*date", s, re.IGNORECASE))
    for c in intent.numeric:
        if not _number_in_sql(s, c.value):
            return f"the query does not apply the limit '{c.describe()}'"
        if c.value_hi is not None and not _number_in_sql(s, c.value_hi):
            return f"the query does not apply the limit '{c.describe()}'"
        if date_based:
            continue                      # "more than 10 years" is "joined BEFORE today - 10 years": direction flips on dates
        if c.op in ("<", "<="):
            if not re.search(r"<|\bBETWEEN\b|\bLESS\b", s, re.IGNORECASE):
                return f"the query does not apply the direction of '{c.describe()}'"
        elif c.op in (">", ">="):
            if not re.search(r">|\bBETWEEN\b", s, re.IGNORECASE):
                return f"the query does not apply the direction of '{c.describe()}'"
    if intent.negations and not _NEG_SQL_RE.search(s):
        return f"the query does not apply the negation '{intent.negations[0]}'"
    if intent.text_searches:
        like_lits = [
            lit.replace("''", "'").lower()
            for lit in re.findall(r"(?:\bI?LIKE\b|~\*?)\s*'((?:[^']|'')*)'", s, re.IGNORECASE)
        ]
        for ts in intent.text_searches:
            needle = ts.pattern.lower()
            if not like_lits:
                return f"the query does not apply text search {ts.sql_like()}"
            if ts.mode == "starts_with":
                ok = any(lit.lstrip().startswith(needle) for lit in like_lits)
            elif ts.mode == "ends_with":
                ok = any(lit.rstrip().endswith(needle) for lit in like_lits)
            else:
                ok = any(needle in lit for lit in like_lits)
            if not ok:
                return f"the query does not search for '{ts.pattern}' using {ts.sql_like()}"
    if intent.group_condition:
        has_group = bool(re.search(r"\bGROUP\s+BY\b", s, re.IGNORECASE))
        if not has_group:
            return "the question asks about a per-group condition, but the query does not group by that entity (GROUP BY)"
        if intent.group_condition == "equal":
            has_having_or_cmp = bool(
                re.search(r"\bHAVING\b", s, re.IGNORECASE)
                or re.search(r"\bWHERE\b[\s\S]*\b(?:COUNT|SUM)\b[\s\S]*=", s, re.IGNORECASE)
                or re.search(r"\bSELECT\s+COUNT\s*\(\s*\*\s*\)\s+FROM\s*\([\s\S]*\bGROUP\s+BY\b[\s\S]*=", s, re.IGNORECASE)
            )
            if not has_having_or_cmp or "=" not in s:
                return "the query does not filter groups for equality (missing GROUP BY ... HAVING ... = ...)"
        elif intent.group_condition == "approx_equal":
            has_cmp = bool(
                re.search(r"\bHAVING\b", s, re.IGNORECASE)
                or re.search(r"\b(?:ABS|BETWEEN)\b", s, re.IGNORECASE)
            )
            if not has_cmp or not re.search(r"[=<>]|\bBETWEEN\b", s, re.IGNORECASE):
                return "the query does not filter groups for near-equality (missing GROUP BY ... HAVING ...)"
        elif intent.group_condition == "comparative":
            has_having = bool(re.search(r"\bHAVING\b", s, re.IGNORECASE))
            if not has_having and not re.search(r"\b(?:COUNT|SUM)\b[\s\S]*[<>]", s, re.IGNORECASE):
                return "the query does not compare subgroup counts per group (missing HAVING with > or <)"
    return None


def unverified_message(reason: str) -> str:
    return ("I couldn't produce a verified answer to that, so I'm not going to guess: "
            f"{reason}. Please rephrase it using the fields in the dashboard (for example a gender, "
            "category, school type or date range), or ask for a count or breakdown.")
