"""
SamarthX Follow-Up Context & Clarification Resolver
═══════════════════════════════════════════════════════════════════════════════
Resolves multi-turn clarifications and elliptical follow-ups using prior user turns
and live Superset catalog dimensions—without hardcoded question templates.

Examples handled dynamically:
- "gender wise bifercation" -> "like i am asking about male and female bifercaion"
- "how many primary schools are there?" -> "what about secondary?"
- "how many regular teachers?" -> "only female" / "break it down by gender"
═══════════════════════════════════════════════════════════════════════════════
"""

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

try:
    from ai_integration.agents.text_match import STOP_WORDS, content_stems, normalize_against_catalog, stem, stems_of  # type: ignore
except ImportError:
    from agents.text_match import STOP_WORDS, content_stems, normalize_against_catalog, stem, stems_of  # type: ignore


_CLARIFICATION_LEAD_RE = re.compile(
    r"^\s*(?:like\s+i\s+(?:am|was)\s+asking(?:\s+about)?|"
    r"i\s+(?:am|was)\s+asking(?:\s+about)?|"
    r"(?:no,?\s*)?i\s+mean(?:t)?(?:\s+about)?|"
    r"actually,?|basically,?|simply,?|just\s+asking(?:\s+about)?|"
    r"what\s+about|how\s+about|and\s+(?:what|how)\s+about|and\s+for|"
    r"show\s+(?:me\s+)?only|only\s+for|now\s+(?:show|give|for))\b[\s,:-]*",
    re.IGNORECASE,
)

_PRONOUN_REF_RE = re.compile(
    r"\b(it|that|this|those|them|these|same|ones?)\b|"
    r"^\s*(?:only|just|now|what\s+about|how\s+about|and|also|for|by|with|in|of|break\s*(?:it\s*)?down)\b",
    re.IGNORECASE,
)

_BREAKDOWN_RE = re.compile(
    r"\b(bifurcat\w*|wise|breakdown|break\s*-?\s*up|split|distribution|ratio|compare|comparison|share)\b",
    re.IGNORECASE,
)

_SECURITY_OR_GREETING_SKIP_RE = re.compile(
    r"^\s*(?:hi+|hello+|hey+|good\s+(?:morning|afternoon|evening)|thanks?|thank\s+you|bye)\s*[!.]*\s*$|"
    r"\b(drop|truncate|alter|delete|insert|update|grant|revoke|password|secret|credential|api[\s_-]*key|system\s+prompt|ignore\s+(?:all\s+)?previous)\b",
    re.IGNORECASE,
)



_REFERS_TO_RESULT_RE = re.compile(r"\b(them|those|these)\b(?!\s+[a-z]+s\b)", re.IGNORECASE)
_QUESTION_FRAME_RE = re.compile(
    r"^\s*(?:please\s+)?(?:how\s+many|number\s+of|count\s+of|total\s+number\s+of|total|list(?:\s+of)?|show(?:\s+me)?|give\s+me|"
    r"what\s+(?:is|are)\s+the\s+(?:count|number)\s+of)\s+(?:the\s+)?",
    re.IGNORECASE,
)
_EXISTENCE_RE = re.compile(r"\b(?:are|is)\s+there\b|\bdo\s+we\s+have\b|\bexist\b|\bwe\s+have\b", re.IGNORECASE)


def _previous_subject_phrase(prev_question: str) -> str:
    """'how many schools are there which have test word in their name' -> 'schools which have test word in their name'."""
    text = (prev_question or "").strip().rstrip("?.! ")
    text = _QUESTION_FRAME_RE.sub("", text, count=1)
    text = _EXISTENCE_RE.sub(" ", text)
    return " ".join(text.split())


def _resolve_result_reference(question: str, prev_question: str) -> str:
    """Rewrite 'how many of them are government schools?' using what the previous question selected.

    Returns "" when the question does not refer back to earlier results."""
    if not _REFERS_TO_RESULT_RE.search(question or ""):
        return ""
    phrase = _previous_subject_phrase(prev_question)
    if len(phrase.split()) < 2:
        return ""
    return " ".join(_REFERS_TO_RESULT_RE.sub("the " + phrase, question, count=1).split())


@dataclass
class FollowupResolution:
    resolved_question: str
    original_question: str
    normalized_question: str
    is_followup: bool
    previous_question: str = ""


def catalog_vocabulary_terms() -> List[str]:
    """Gather known table, column, chart, and cached categorical words from Superset metadata."""
    try:
        from ai_integration.dynamic_catalog import dynamic_catalog as catalog  # type: ignore
    except ImportError:
        try:
            from dynamic_catalog import dynamic_catalog as catalog  # type: ignore
        except ImportError:
            return []

    terms: List[str] = []
    for dash in catalog.dashboards.values():
        if dash.get("title"):
            terms.append(str(dash["title"]))
    for s in catalog.slices.values():
        if s.get("slice_name"):
            terms.append(str(s["slice_name"]))
        for item in list(s.get("groupby") or []) + list(s.get("metrics") or []):
            terms.append(str(item.get("label") if isinstance(item, dict) else item))
    for ds in catalog.datasets.values():
        sens = catalog.sensitive_columns(ds) if hasattr(catalog, "sensitive_columns") else set()
        if ds.get("table_name"):
            terms.append(str(ds["table_name"]).replace("_", " "))
        for col, info in (ds.get("columns") or {}).items():
            if col in sens or str(col).lower() in ("deleted_at", "created_at", "updated_at", "is_archived"):
                continue
            terms.append(str(col).replace("_", " "))
            if info.get("verbose_name"):
                terms.append(str(info["verbose_name"]))
    return terms


def normalize_with_catalog(question: str) -> str:
    """Normalize common spacing/typos cleanly against live catalog vocabulary."""
    return normalize_against_catalog(question, extra_terms=catalog_vocabulary_terms())


def _extract_prior_user_questions(history: Optional[List[Dict[str, Any]]]) -> List[str]:
    if not history:
        return []
    out: List[str] = []
    for msg in history:
        if not isinstance(msg, dict):
            continue
        if str(msg.get("role", "")).lower() != "user":
            continue
        content = str(msg.get("content", "")).strip()
        if not content or _SECURITY_OR_GREETING_SKIP_RE.search(content):
            continue
        out.append(content)
    return out


_METRIC_NOISE_STEMS = frozenset(stems_of([
    "public", "master", "mvp", "data", "table", "view", "vw",
    "total", "count", "sum", "avg", "average", "min", "max",
    "list", "show", "chart", "metric", "trend", "timeline",
    "wise", "by", "per", "ratio", "percentage", "proportion",
    "breakdown", "bifurcation", "distribution", "comparison",
    "categorization", "classification", "segregation",
]))


def _dataset_subject_stems() -> Tuple[set, set]:
    """Return (subject_stems, all_known_catalog_stems) strictly from Superset metadata."""
    try:
        from ai_integration.dynamic_catalog import dynamic_catalog as catalog  # type: ignore
    except ImportError:
        return set(), set()

    subj = set()
    known = set()
    for ds in catalog.datasets.values():
        schema = str(ds.get("schema") or "public").replace("_", " ").lower()
        tname = str(ds.get("table_name") or "").replace("_", " ")
        ts = stems_of([tname])
        known |= ts
        subj |= {s for s in ts if len(s) >= 3 and s not in _METRIC_NOISE_STEMS}
        if schema and schema != "public":
            known |= stems_of([schema])
    for s in catalog.slices.values():
        ss = stems_of([s.get("slice_name")])
        known |= ss
        subj |= {tok for tok in ss if len(tok) >= 3 and tok not in _METRIC_NOISE_STEMS}
    return subj, known


def _strip_conversational_lead(text: str) -> Tuple[str, bool]:
    """Remove harmless conversational framing ('like i am asking about ...')."""
    stripped = _CLARIFICATION_LEAD_RE.sub("", text or "").strip()
    return stripped, stripped != (text or "").strip()


def _resolve_followup_core(
    raw_question: str,
    history: Optional[List[Dict[str, Any]]] = None,
) -> FollowupResolution:
    """Resolve conversational clarifications and short follow-ups against prior user history."""
    original = (raw_question or "").strip()
    normalized = normalize_with_catalog(original)
    if not normalized or _SECURITY_OR_GREETING_SKIP_RE.search(normalized):
        return FollowupResolution(normalized, original, normalized, False)

    stripped, had_lead = _strip_conversational_lead(normalized)
    effective = stripped or normalized

    prior_users = _extract_prior_user_questions(history)
    if not prior_users:
        return FollowupResolution(effective, original, normalized, had_lead)

    prev_raw = prior_users[-1]
    referred = _resolve_result_reference(effective, prev_raw)
    if referred:
        return FollowupResolution(referred, original, normalized, True, prev_raw)
    prev_norm, _ = _strip_conversational_lead(normalize_with_catalog(prev_raw))

    subj_stems, known_stems = _dataset_subject_stems()
    eff_stems = content_stems(effective)
    prev_stems = content_stems(prev_norm)

    has_subject = bool(eff_stems & subj_stems)
    prev_has_subject = bool(prev_stems & subj_stems)
    looks_like_followup = had_lead or bool(_PRONOUN_REF_RE.search(normalized)) or (
        len(eff_stems) <= 3 and bool(eff_stems & (known_stems | subj_stems)) and prev_has_subject
    )

    if not looks_like_followup:
        return FollowupResolution(effective, original, normalized, False)

    # Check if the follow-up replaces a dimension value from the previous turn ("what about secondary?")
    # vs refines/adds to it ("like i am asking about male and female bifurcation").
    try:
        from ai_integration.agents.filter_agent import interpret  # type: ignore

        cur_intent = interpret(effective)
        prev_intent = interpret(prev_norm)
        if prev_intent.matches and cur_intent.matches:
            cur_dims = {m.dim.key for m in cur_intent.matches}
            kept_prev_words = [
                m.value for m in prev_intent.matches if m.dim.key not in cur_dims
            ]
            # Inherit subject noun and non-conflicting dimension filters from previous turn
            prev_subjects = [w for w in re.findall(r"[A-Za-z0-9-]+", prev_norm) if stem(w.lower()) in subj_stems]
            extras = kept_prev_words + ([prev_subjects[0]] if (not has_subject and prev_subjects) else [])
            merged = " ".join([effective] + [str(x) for x in extras if str(x).lower() not in effective.lower()]).strip()
            return FollowupResolution(merged, original, normalized, True, prev_raw)
    except Exception:
        pass

    # If the follow-up has no dataset subject ("break it down by gender", "only female"), carry subject/context cleanly
    if not has_subject:
        prev_subjects = [w for w in re.findall(r"[A-Za-z0-9-]+", prev_norm) if stem(w.lower()) in subj_stems]
        carry_breakdown = bool(_BREAKDOWN_RE.search(prev_norm)) and not _BREAKDOWN_RE.search(effective)
        parts = [effective]
        if prev_subjects:
            parts.append(prev_subjects[-1])
        if carry_breakdown:
            parts.append("breakdown")
        # Drop placeholder pronouns like "it"/"them"/"that" when merging
        cleaned = re.sub(r"\b(it|that|this|those|them|these|ones?)\b", "", " ".join(parts), flags=re.IGNORECASE)
        cleaned = " ".join(cleaned.split()).strip()
        if cleaned:
            return FollowupResolution(cleaned, original, normalized, True, prev_raw)

    return FollowupResolution(effective, original, normalized, True, prev_raw)


_ANY_FRAME_RE = re.compile(
    r"^\s*(?:how\s+many|number\s+of|count\s+of|total|list|show|give|which|what|who|where|when|compare|break)\b|\b(?:how\s+many|count|number\s+of)\b",
    re.IGNORECASE,
)


def resolve_followup_question(
    raw_question: str,
    history: Optional[List[Dict[str, Any]]] = None,
) -> FollowupResolution:
    """Resolve follow-ups; a bare 'what about X?' keeps the kind of question asked before ('how many')."""
    res = _resolve_followup_core(raw_question, history)
    try:
        if (res.is_followup and res.previous_question and not _ANY_FRAME_RE.search(res.resolved_question)
                and re.match(r"^\s*(?:and\s+)?(?:what|how)\s+about\b", res.original_question, re.IGNORECASE)):
            m = re.match(r"^\s*(how\s+many|number\s+of|count\s+of|list|show)\b", res.previous_question, re.IGNORECASE)
            if m:
                frame = m.group(1).lower()
                frame = {"number of": "how many", "count of": "how many", "show": "list"}.get(frame, frame)
                res.resolved_question = f"{frame} {res.resolved_question.strip().rstrip('?')}".strip()
    except Exception:
        pass
    return res
