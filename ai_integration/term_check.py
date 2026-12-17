"""
Data-driven check of the places and names a question filters on.

The chart agents answer from the dashboard charts. A chart cannot filter on a place or
name it has never seen, so "how many schools are in Pune" used to come back with the
total for the whole dataset. This module looks at the words after "in", "from", "at",
"within", "across", "near" and "around" and decides, from Superset's metadata and the
live data, what should happen:

    every word is known      dashboard, chart, dataset, schema, column or metric names,
                             or a value of a column the charts use ("aided", "english")
                             -> None: the agents answer as usual

    unknown, but in the data a word that appears in the records, such as part of a
                             school name
                             -> "adhoc": skip the chart agents, which would ignore the
                                filter, and let n8n write SQL that applies it

    unknown, not in the data a word that appears nowhere in the records ("Pune")
                             -> "refuse": say there are no records for it

No place names are listed here. The vocabulary comes from the Superset metadata database,
and the region the data covers comes from the dataset schema names (for example "goa"),
so new dashboards, datasets and regions are picked up without code changes.

``query_pipeline.run_query_pipeline`` calls ``check_question_terms`` after the guardrail.
"""

import logging
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    from ai_integration.agents.text_match import STOP_WORDS, stem, stems_of  # type: ignore
    from ai_integration.dynamic_catalog import dynamic_catalog as catalog  # type: ignore
    from ai_integration.scope import _DOMAIN_SIGNAL as DOMAIN_SIGNAL  # type: ignore
except ImportError:
    from agents.text_match import STOP_WORDS, stem, stems_of  # type: ignore
    from dynamic_catalog import dynamic_catalog as catalog  # type: ignore
    from scope import _DOMAIN_SIGNAL as DOMAIN_SIGNAL  # type: ignore

logger = logging.getLogger("samarthx.term_check")

# Words that introduce a place or a named filter: "in Pune", "from X school", "at Y".
_LEAD = re.compile(r"\b(?:in|from|at|within|across|near|around)\s+")
# A phrase ends at punctuation or at a word joining two clauses.
_PHRASE_END = re.compile(r"[?,.;:!()\"]|\b(?:and|or|vs|versus|with|for|who|that|which|where)\b")
_WORD = re.compile(r"[a-z0-9]+")
_NUMBER = re.compile(r"\d+(?:st|nd|rd|th)?")

# Questions about many regions at once ("other states", "across India"). This is
# wording, not place names: the data covers one region, so such questions are refused.
_MULTI_REGION = re.compile(
    r"\b(other|all|each|every|different|neighbou?ring)\s+states\b|\b(each|every)\s+state\b|"
    r"\b(all|across|pan|whole|entire)[\s-]+india\b|\ball\s+over\s+india\b|\bnation[\s-]?wide\b|"
    r"\bacross\s+the\s+country\b"
)

_TEXT_TYPES = ("CHAR", "TEXT", "STRING", "VARCHAR")
_CACHE_SECONDS = 600.0

_vocab_cache: Tuple[float, Set[str]] = (-1.0, set())
_found_cache: Dict[str, Tuple[bool, float]] = {}


# ── What the data covers ─────────────────────────────────────────────────────

def coverage_label() -> str:
    """The region the data covers, from the dataset schema names (e.g. 'goa' -> 'Goa')."""
    schemas = sorted({
        (ds.get("schema") or "").strip()
        for ds in catalog.datasets.values()
        if (ds.get("schema") or "").strip().lower() not in ("", "public")
    })
    return " and ".join(s.replace("_", " ").title() for s in schemas) or "this deployment"


def _vocabulary() -> Set[str]:
    """Word stems of every name and chart value in the Superset catalog (cached)."""
    global _vocab_cache
    built_for, vocab = _vocab_cache
    if vocab and built_for == catalog.last_refresh_time:
        return vocab

    parts: List[Any] = []
    for dash in catalog.dashboards.values():
        parts.append(dash.get("title"))
    for s in catalog.slices.values():
        parts.append(s.get("slice_name"))
        for item in list(s.get("groupby") or []) + list(s.get("metrics") or []):
            parts.append(item.get("label") if isinstance(item, dict) else item)
    for ds in catalog.datasets.values():
        parts += [ds.get("table_name"), ds.get("schema")]
        for col, info in (ds.get("columns") or {}).items():
            parts += [col, info.get("verbose_name")]
        for name, info in (ds.get("metrics") or {}).items():
            parts += [name, info.get("verbose_name")]
        for values in catalog.categorical_values(ds).values():
            parts += values

    vocab = stems_of(str(p) for p in parts if p)
    _vocab_cache = (catalog.last_refresh_time, vocab)
    return vocab


def _is_known(word: str, vocab: Set[str]) -> bool:
    return (
        word in STOP_WORDS
        or bool(_NUMBER.fullmatch(word))
        or stem(word) in vocab
        or bool(DOMAIN_SIGNAL.fullmatch(word))
    )


# ── Looking a word up in the data ────────────────────────────────────────────

def _found_in_data(word: str) -> Optional[bool]:
    """True if the word appears in any text column of any dataset, False if nowhere.

    None means a database could not be searched, so the caller should not guess.
    """
    cached = _found_cache.get(word)
    if cached and time.time() - cached[1] < _CACHE_SECONDS:
        return cached[0]

    pattern = catalog.sql_literal(r"\m" + word + r"\M")   # whole word, case-insensitive below
    searched_all = True
    for ds in catalog.datasets.values():
        cols = [
            c for c, info in (ds.get("columns") or {}).items()
            if not info.get("expression") and any(t in (info.get("type") or "") for t in _TEXT_TYPES)
        ]
        if not cols:
            continue
        condition = " OR ".join('CAST("{}" AS TEXT) ~* {}'.format(c.replace('"', '""'), pattern) for c in cols)
        rows = catalog.run_sql(ds, f"SELECT 1 FROM {catalog.from_clause(ds)} WHERE {condition} LIMIT 1;", ttl=_CACHE_SECONDS)
        if rows is None:
            searched_all = False
            continue
        if rows:
            _found_cache[word] = (True, time.time())
            return True

    if not searched_all:
        return None
    _found_cache[word] = (False, time.time())
    return False


# ── The check ────────────────────────────────────────────────────────────────

def _filter_phrases(lower: str) -> List[List[str]]:
    """Content words after each 'in/from/at/...': 'how many schools are in pune?' -> [['pune']]."""
    phrases = []
    for m in _LEAD.finditer(lower):
        segment = _PHRASE_END.split(lower[m.end():], maxsplit=1)[0]
        words: List[str] = []
        for w in _WORD.findall(segment):
            if w in STOP_WORDS:
                if words:
                    break        # a stop word after the name ends the phrase
                continue         # leading words such as "the" are skipped
            words.append(w)
            if len(words) == 3:
                break
        if words:
            phrases.append(words)
    return phrases


def _refusal(subject: str, region: str) -> str:
    return (
        f"Sorry, I can't answer that. I couldn't find {subject} in the SamarthX data, which covers "
        f"{region} only, so I have no figures for it. Try asking about {region}, for example "
        "\"How many schools are onboarded?\" or \"How many teachers are there?\""
    )


def check_question_terms(question: str) -> Optional[Dict[str, Any]]:
    """Decide how to handle the places and names a question filters on.

    Returns None (answer as usual), {"action": "adhoc", "terms": [...]} (send to text-to-SQL),
    or {"action": "refuse", "terms": [...], "message": "..."}.
    """
    lower = (question or "").lower()
    if not lower.strip():
        return None

    catalog.refresh()
    if not catalog.datasets:
        return None   # metadata DB unavailable: do not guess
    region = coverage_label()

    if _MULTI_REGION.search(lower):
        return {
            "action": "refuse",
            "terms": [],
            "message": (
                f"Sorry, I can't answer that. The SamarthX data here covers {region} only, so I can't give "
                f"figures for other states or the whole country. Try asking about {region}, for example "
                "\"How many schools are onboarded?\""
            ),
        }

    vocab = _vocabulary()
    unknown: List[str] = []
    for phrase in _filter_phrases(lower):
        unknown += [w for w in phrase if not _is_known(w, vocab) and w not in unknown]
    if not unknown:
        return None

    missing = []
    for word in unknown:
        found = _found_in_data(word)
        if found is None:
            return None   # a database could not be searched: let the normal flow answer
        if not found:
            missing.append(word)

    if missing:
        subject = " or ".join(f"\"{w.title()}\"" for w in missing)
        logger.info(f"[terms] {question!r}: {missing} not found in any dataset; refusing")
        return {"action": "refuse", "terms": missing, "message": _refusal(subject, region)}

    logger.info(f"[terms] {question!r}: {unknown} found in the data but not in any chart; using text-to-SQL")
    return {"action": "adhoc", "terms": unknown}


__all__ = ["check_question_terms", "coverage_label"]
