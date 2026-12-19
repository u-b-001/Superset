"""
Comparison / ratio answers for the SamarthX assistant.

Handles questions that compare two or more groups of the SAME kind, for example

    staff    : "male-female ratio", "teaching vs non teaching staff", "regular to non regular ratio",
               "SC ST OBC breakdown", "experience split", "lecturers vs vocational teachers"
    schools  : "govt vs private schools", "aided to unaided ratio", "primary vs secondary schools",
               "society vs trust managed schools", "management type breakdown"

How it works: find which groups the question names (or, for "gender ratio" style questions,
the usual groups of that kind), answer "how many <group>" for each one with the normal
single-count resolver, then combine the counts into a ratio and a breakdown. The numbers are
therefore exactly the ones the dashboard charts show.

``dynamic_router.resolve_query`` calls ``resolve_comparison`` before its single-answer agents.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass
class Category:
    key: str
    label: str
    pattern: str          # regex that finds the group in the question
    question: str         # single-count question the normal resolver answers


@dataclass
class Dimension:
    name: str
    domain: str                                   # "staff" or "school"
    categories: List[Category]
    trigger: str = ""                             # word(s) naming the dimension itself ("gender ratio")
    default: List[str] = field(default_factory=list)       # groups to compare when only the dimension is named
    complements: Dict[str, str] = field(default_factory=dict)  # "ratio of female teachers" -> female vs male


NOT_NON = r"(?<!non-)(?<!non )"

DIMENSIONS: List[Dimension] = [
    # ── Staff dashboard ──────────────────────────────────────────────────────────
    Dimension("gender", "staff", [
        Category("male", "Male", r"\b(males?|men|man)\b", "how many male teachers"),
        Category("female", "Female", r"\b(females?|women|woman)\b", "how many female teachers"),
        Category("transgender", "Transgender", r"\b(transgenders?|trans)\b", "how many transgender staff"),
    ], trigger=r"\b(gender|sex)\b", default=["male", "female"],
        complements={"male": "female", "female": "male"}),

    Dimension("staff_type", "staff", [
        Category("teaching", "Teaching", NOT_NON + r"\bteaching\b", "how many teaching staff"),
        Category("non_teaching", "Non-Teaching",
                 r"\bnon[\s-]?teaching\b|\badministrative\b|\bsupport\s+staff\b", "how many non-teaching staff"),
    ], trigger=r"\bstaff\s+types?\b", default=["teaching", "non_teaching"],
        complements={"teaching": "non_teaching", "non_teaching": "teaching"}),

    Dimension("appointment", "staff", [
        Category("regular", "Regular", NOT_NON + r"\b(regular|permanent|confirmed)\b", "how many regular teachers"),
        Category("non_regular", "Non-Regular",
                 r"\bnon[\s-]?regular\b|\b(contract|contractual|temporary|adhoc|guest)\b", "how many non-regular teachers"),
    ], trigger=r"\b(appointment|employment\s+type|nature\s+of\s+appointment)\b", default=["regular", "non_regular"],
        complements={"regular": "non_regular", "non_regular": "regular"}),

    Dimension("social_category", "staff", [
        Category("sc", "SC", r"\b(sc|scheduled\s+castes?)\b", "how many SC teachers"),
        Category("st", "ST", r"\b(st|scheduled\s+tribes?)\b", "how many ST teachers"),
        Category("obc", "OBC", r"\b(obc|other\s+backward(\s+class(es)?)?)\b", "how many OBC teachers"),
        Category("general", "General", r"\bgeneral\b", "how many general category teachers"),
    ], trigger=r"\b(social\s+categor(y|ies)|castes?|categor(y|ies))\b", default=["sc", "st", "obc", "general"]),

    Dimension("experience", "staff", [
        Category("exp_0_5", "0-5 Yrs", r"\b0\s*(-|to)\s*5\b|\b(under|less\s+than|below)\s+5\b", "teachers with 0-5 years experience"),
        Category("exp_6_10", "6-10 Yrs", r"\b(5|6)\s*(-|to)\s*10\b", "teachers with 6-10 years experience"),
        Category("exp_11_20", "11-20 Yrs", r"\b(10|11)\s*(-|to)\s*20\b", "teachers with 11-20 years experience"),
        Category("exp_20_plus", "20+ Yrs", r"\b20\s*\+|\b(more\s+than|over|above)\s+20\b", "teachers with more than 20 years experience"),
    ], trigger=r"\bexperience\b", default=["exp_0_5", "exp_6_10", "exp_11_20", "exp_20_plus"]),

    Dimension("designation", "staff", [
        Category("hoi", "Head of Institution", r"\bheads?\s+of\s+(the\s+)?institutions?\b|\bhois?\b", "how many heads of institution"),
        Category("acting_head", "Acting Head Teacher", r"\bacting\s+heads?\b", "how many acting head teachers"),
        Category("lecturer", "Lecturer", r"\blecturers?\b", "how many lecturers"),
        Category("vocational", "Vocational Teacher", r"\bvocational\b", "how many vocational teachers"),
    ], trigger=r"\bdesignations?\b", default=["hoi", "acting_head", "lecturer", "vocational"]),

    # ── School dashboard ─────────────────────────────────────────────────────────
    Dimension("school_type", "school", [
        # "government aided" means aided, so govt must not be followed by "aided".
        Category("govt", "Govt", r"\b(govt|government)\b(?![\s-]+aided)", "how many government schools"),
        Category("aided", "Aided", r"\baided\b", "how many aided schools"),
        Category("unaided", "Unaided", r"\bunaided\b", "how many unaided schools"),
        Category("private", "Private", r"\bprivate\b(?!\s+management)", "how many private schools"),
        Category("cbse", "CBSE", r"\bcbse\b", "how many cbse schools"),
        Category("icse", "ICSE", r"\bicse\b", "how many icse schools"),
        Category("international", "International", r"\binternational\b", "how many international schools"),
        Category("special_needs", "Special Needs", r"\bspecial\s+needs?\b|\bcwsn\b", "how many special needs schools"),
        Category("central_govt", "Central Govt", r"\bcentral\s+(govt|government)\b", "how many central government schools"),
    ], trigger=r"\b(school\s+types?|types?\s+of\s+schools?)\b", default=["govt", "aided", "unaided", "private"],
        complements={"aided": "unaided", "unaided": "aided", "govt": "private", "private": "govt"}),

    Dimension("management", "school", [
        Category("religious", "Religious", r"\breligio(us|n)\b", "how many schools managed by religious"),
        Category("trust", "Trust", r"\btrusts?\b", "how many trust managed schools"),
        Category("society", "Society", r"\bsociet(y|ies)\b", "how many society managed schools"),
        Category("state_govt", "State Govt", r"\bstate\s+(govt|government)\b", "how many state government managed schools"),
        Category("privately_managed", "Privately Managed", r"\bprivately\s+managed\b|\bprivate\s+management\b",
                 "how many privately managed schools"),
        Category("local_bodies", "Local Bodies", r"\blocal\s+bod(y|ies)\b", "how many local bodies schools"),
        Category("individual", "Individual", r"\bindividuals?\b", "how many individual managed schools"),
    ], trigger=r"\bmanagements?(\s+types?)?\b",
        default=["state_govt", "society", "trust", "privately_managed", "religious", "local_bodies", "individual"]),

    Dimension("education_level", "school", [
        Category("pre_primary", "Pre-Primary", r"\bpre[\s-]?primary\b", "how many pre-primary schools"),
        Category("primary", "Primary", r"\b(primary|elementary)\b", "how many primary schools"),
        Category("upper_primary", "Upper Primary", r"\bupper\s+primary\b", "how many upper primary schools"),
        Category("middle", "Middle", r"\bmiddle\b", "how many middle schools"),
        Category("secondary", "Secondary", r"\bsecondary\b|\bhigh\s*schools?\b", "how many secondary schools"),
        Category("higher_secondary", "Higher Secondary", r"\b(higher|senior)\s+secondary\b", "how many higher secondary schools"),
    ], trigger=r"\b(education(al)?\s+levels?|school\s+levels?|levels?)\b",
        default=["pre_primary", "primary", "upper_primary", "middle", "secondary", "higher_secondary"]),
]

COMPARE_INTENT = re.compile(
    r"\b(ratio|ratios|raito|ratoi|rasio|retio|raio|proportion|vs|versus|compare|compared|comparison|split|breakdown|break\s*-?\s*up|"
    r"bifurcation|bifurcate|bifercation|bifercaion|categorization|segregation|wise|difference|distribution|share)\b"
)
RATIO_ONLY_INTENT = re.compile(
    r"\b(ratio|ratios|raito|ratoi|rasio|retio|raio|proportion|vs|versus|compare|compared|comparison)\b"
)
COUNT_INTENT = re.compile(r"\b(how\s+many|number\s+of|count|total)\b")
_INTENT_WORDS = ["ratio", "ratios", "proportion", "versus", "compare", "compared", "comparison",
                 "split", "breakdown", "breakup", "bifurcation", "bifurcate", "difference", "distribution"]


def _has_compare_intent(q: str) -> bool:
    """Comparison wording, tolerating small typos ("ration", "raito", "distrubution")."""
    if COMPARE_INTENT.search(q):
        return True
    import difflib
    for w in re.findall(r"[a-z]{4,}", q):
        if difflib.get_close_matches(w, _INTENT_WORDS, n=1, cutoff=0.84):
            return True
    return False


def _find_categories(dim: Dimension, q: str) -> List[Tuple[int, int, Category]]:
    """Categories of one dimension named in q, in question order. Longer matches win
    ("higher secondary" is not also "secondary", "non teaching" is not also "teaching")."""
    hits = []
    for cat in dim.categories:
        for m in re.finditer(cat.pattern, q):
            hits.append((m.start(), m.end(), cat))
    hits.sort(key=lambda h: -(h[1] - h[0]))
    taken: List[Tuple[int, int, Category]] = []
    for s, e, cat in hits:
        if any(s < te and ts < e for ts, te, _ in taken):
            continue
        if any(c.key == cat.key for _, _, c in taken):
            continue
        taken.append((s, e, cat))
    return sorted(taken, key=lambda h: h[0])


def _pick_comparison(q: str) -> Optional[Tuple[Dimension, List[Category], List[str]]]:
    """Return (dimension, groups to compare, extra filters from other dimensions) or None."""
    found = {dim.name: _find_categories(dim, q) for dim in DIMENSIONS}
    by_name = {dim.name: dim for dim in DIMENSIONS}
    has_intent = _has_compare_intent(q)

    def extras_for(dim: Dimension) -> List[str]:
        # Same-domain filters from other dimensions ("male vs female REGULAR teachers").
        # Words already used by the compared groups ("govt" inside "state govt") are skipped.
        used = [(s, e) for s, e, _ in found[dim.name]]
        out = []
        for other in DIMENSIONS:
            if other.name == dim.name or other.domain != dim.domain:
                continue
            for s, e, _ in found[other.name]:
                if any(s < ue and us < e for us, ue in used):
                    continue
                if q[s:e] not in out:
                    out.append(q[s:e])
        return out

    # 1. Two or more groups of the same kind named: "male vs female", "aided and unaided schools".
    multi = [(by_name[n], hits) for n, hits in found.items() if len(hits) >= 2]
    if multi:
        multi.sort(key=lambda p: (-len(p[1]), p[1][0][0]))
        dim, hits = multi[0]
        return dim, [c for _, _, c in hits], extras_for(dim)

    if not has_intent:
        return None

    # 2. Only the dimension named: "gender ratio", "management type breakdown".
    for dim in DIMENSIONS:
        if dim.trigger and re.search(dim.trigger, q) and dim.default and not found[dim.name]:
            cats = {c.key: c for c in dim.categories}
            return dim, [cats[k] for k in dim.default], extras_for(dim)

    # 3. One group named with a natural opposite: "ratio of female teachers" -> female vs male.
    named = [(by_name[n], hits[0]) for n, hits in found.items() if len(hits) == 1]
    with_complement = [(d, h) for d, h in named if h[2].key in d.complements]
    if len(with_complement) == 1:
        dim, (_, _, cat) = with_complement[0]
        cats = {c.key: c for c in dim.categories}
        return dim, [cat, cats[dim.complements[cat.key]]], extras_for(dim)
    return None


def _fmt_ratio(values: List[int]) -> str:
    """Scale so the smallest group is 1: [5555, 16294] -> '1 : 2.93'."""
    smallest = min(v for v in values if v > 0)
    parts = []
    for v in values:
        r = round(v / smallest, 2 if len(values) == 2 else 1)
        parts.append(f"{r:g}")
    return " : ".join(parts)


def resolve_comparison(question: str, resolve_single: Callable[[str], Optional[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
    """Answer a comparison question, or return None so the normal resolver handles it."""
    try:
        from ai_integration.chart_engine import normalize_query_text  # type: ignore
    except ImportError:
        from chart_engine import normalize_query_text  # type: ignore
    q = normalize_query_text(question).lower().strip()

    picked = _pick_comparison(q)
    if not picked:
        return None
    dim, cats, extras = picked
    extra_text = " ".join(extras)

    results: List[Tuple[Category, Dict[str, Any]]] = []
    for cat in cats:
        sub_q = f"{cat.question} {extra_text}".strip()
        res = resolve_single(sub_q)
        if not res or res.get("numeric_value") is None:
            return None  # cannot answer one side reliably -> let the normal flow handle it
        results.append((cat, res))

    counts = [int(r["numeric_value"]) for _, r in results]
    labels = [c.label for c, _ in results]
    total = sum(counts)
    if total == 0 or sum(1 for v in counts if v > 0) < 2:
        return None

    ratio_str = _fmt_ratio(counts) if all(v > 0 for v in counts) else "N/A"
    noun = "schools" if dim.domain == "school" else "staff"
    scope_note = f" ({extra_text})" if extra_text else ""
    parts = [f"{lbl}: **{v:,}** ({v / total * 100:.1f}%)" for lbl, v in zip(labels, counts)]

    # A plain count of several groups ("how many primary and secondary schools") asks for the
    # combined number, not a ratio: the card shows the total and the answer lists each group.
    if not _has_compare_intent(q) and COUNT_INTENT.search(q):
        first = results[0][1]
        return {
            "title": first.get("title") or "Total",
            "value": f"{total:,}",
            "numeric_value": total,
            "category": first.get("category") or dim.name,
            "target_kpi": first.get("target_kpi") or f"{dim.name}_total",
            "filter_tag": " + ".join(labels) + (f" ({extra_text.title()})" if extra_text else ""),
            "matched_slices": {lbl: v for lbl, v in zip(labels, counts)},
            "comparison": [{"label": lbl, "value": v, "pct": round(v / total * 100, 1)} for lbl, v in zip(labels, counts)],
            "auth_text": (f"There are **{total:,}** {' and '.join(labels)} {noun}{scope_note} in Goa: "
                          + "; ".join(parts) + "."),
            "sql": "\n\n".join(f"-- {c.label}\n{(r.get('sql') or '').strip()}" for c, r in results),
            "db": first.get("db"),
            "slice_id": first.get("slice_id"),
        }

    first = results[0][1]
    sql_parts = [f"-- {c.label}\n{(r.get('sql') or '').strip()}" for c, r in results]
    wants_ratio = bool(RATIO_ONLY_INTENT.search(q))
    if len(results) == 2 and wants_ratio:
        a, b = labels
        auth_text = (
            f"The {a} to {b} ratio of {noun}{scope_note} is **{ratio_str}** "
            f"({counts[0]:,} {a} vs {counts[1]:,} {b}). "
            f"{a} make up {counts[0] / total * 100:.1f}% and {b} {counts[1] / total * 100:.1f}% of the {total:,} combined."
        )
        # Two groups: the card shows the ratio, e.g. "Teaching : Non-Teaching Ratio  3.64 : 1".
        tag = " : ".join(labels) + " Ratio"
        card_value, card_numeric = ratio_str, (round(counts[0] / counts[1], 4) if counts[1] else 0)
    else:
        # Multi-group comparison or non-ratio bifurcation ("male and female bifurcation"):
        # show every group's count and percentage share cleanly with combined total.
        ratio_clause = f" Ratio {' : '.join(labels)} = **{ratio_str}**." if wants_ratio else ""
        auth_text = (
            f"Breakdown of {noun}{scope_note} by {dim.name.replace('_', ' ')}: " + "; ".join(parts) +
            f" — Total: **{total:,}**.{ratio_clause}"
        )
        tag = f"{dim.name.replace('_', ' ').title()} Breakdown"
        card_value, card_numeric = f"{total:,}", total
    if extra_text:
        tag += f" ({extra_text.title()})"
    return {
        "title": first.get("title") or "Comparison",
        "value": card_value,
        "numeric_value": card_numeric,
        "category": first.get("category") or dim.name,
        "target_kpi": f"{dim.name}_ratio",
        "filter_tag": tag,
        "matched_slices": {lbl: v for lbl, v in zip(labels, counts)},
        "comparison": [{"label": lbl, "value": v, "pct": round(v / total * 100, 1)} for lbl, v in zip(labels, counts)],
        "auth_text": auth_text,
        "sql": "\n\n".join(sql_parts),
        "db": first.get("db"),
        "slice_id": first.get("slice_id"),
    }


__all__ = ["resolve_comparison", "DIMENSIONS"]
