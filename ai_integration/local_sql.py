"""
Local text-to-SQL: the SQL step of the pipeline without any hosted API (no rate limits).

    question + live schema  ->  local model (Ollama) writes ONE SELECT
                            ->  Python validates it (read-only, no sensitive columns)
                            ->  Python runs it on the read-only database connection
                            ->  Python writes the answer from the returned rows

The model only writes SQL. It never sees the result and never writes the answer text, so a
number in the reply is always a number the database returned. Failed SQL is retried once with
the database error fed back to the model. The caller still checks the SQL against the
question's limits and negations (``question_intent.verify_sql_matches_intent``).

Settings (environment / .env):
    LOCAL_SQL_MODEL      default qwen2.5-coder:7b
    OLLAMA_URL           default http://127.0.0.1:11434
    LOCAL_SQL_TIMEOUT    seconds per model call, default 180 (CPU-only machines are slow)
    LOCAL_SQL_MAX_ROWS   rows shown for a list answer, default 25
"""

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    from ai_integration.env_loader import DatabaseQueryError  # type: ignore
except ImportError:  # pragma: no cover
    from env_loader import DatabaseQueryError  # type: ignore

logger = logging.getLogger("samarthx.local_sql")

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
MODEL = os.environ.get("LOCAL_SQL_MODEL", "qwen2.5-coder:7b")
TIMEOUT = float(os.environ.get("LOCAL_SQL_TIMEOUT", "180"))
MAX_ROWS = int(os.environ.get("LOCAL_SQL_MAX_ROWS", "25"))
_MAX_VALUES_IN_PROMPT = 10


class LocalSQLUnavailable(RuntimeError):
    """The local model cannot be reached; the caller may fall back to another backend."""


# ── Prompt ───────────────────────────────────────────────────────────────────

_AUDIT_COLS = {"id", "created_at", "updated_at", "deleted_at", "created_by", "updated_by", "deleted_by",
               "is_archived", "logo_url", "form_json"}
_MAX_VALUE_CHARS = 28


def _table_token(ds: Dict[str, Any]) -> str:
    return str(ds.get("table_name") or "t").strip()


def compact_schema(schema_ctx: Dict[str, Any]) -> str:
    """Small, deterministic schema text. Identical text on every call lets Ollama reuse its prompt
    cache, so only the question (at the end of the prompt) is processed each time. Prompt speed on a
    CPU is ~8 tokens/s, so every character here costs time. Tables are given by short name; Python
    expands them to the real (virtual) table SQL afterwards."""
    blocked = {str(c) for c in schema_ctx.get("blocked_columns") or []}
    out: List[str] = []
    for ds in sorted(schema_ctx.get("datasets") or [], key=lambda d: _table_token(d)):
        # calculated columns (Superset expressions such as gender_clean) are not real table columns
        cols = [c["name"] for c in ds.get("columns") or []
                if c["name"] not in blocked and c["name"] not in _AUDIT_COLS and not c["name"].endswith("_id")
                and not c.get("expression")]
        vals = []
        for k, v in sorted((ds.get("categorical_values") or {}).items()):
            if k in blocked or k in _AUDIT_COLS or not v:
                continue
            seen: Dict[str, str] = {}
            for x in v:                                   # SQL compares UPPER(TRIM()), so casing variants are one value
                t = str(x).strip() if x is not None else ""
                if t and len(t) <= _MAX_VALUE_CHARS:
                    seen.setdefault(t.upper(), t)
            if 1 < len(seen) <= _MAX_VALUES_IN_PROMPT:
                vals.append(f"{k}={'|'.join(seen.values())}")
        out.append(f"TABLE {_table_token(ds)} [{ds.get('db')}]\ncols: {', '.join(cols)}\n"
                   + (f"values: {'; '.join(vals)}\n" if vals else "")
                   )
    return "\n".join(out)


_HYGIENE = {
    "deleted": re.compile(r"\bdeleted_at\b", re.IGNORECASE),
    "archived": re.compile(r"\bis_archived\b", re.IGNORECASE),
    "test_rows": re.compile(r"\bNOT\s+IN\b.*test", re.IGNORECASE),
}


def _search_terms_from_intent(intent: Optional[Dict[str, Any]]) -> List[str]:
    out: List[str] = []
    for item in (intent or {}).get("text_searches") or []:
        pat = str(item.get("pattern") or "").strip() if isinstance(item, dict) else ""
        if pat and pat.lower() not in out:
            out.append(pat.lower())
    return out


def _filter_conflicts_with_search(cond: str, search_terms: Optional[List[str]]) -> bool:
    if not search_terms:
        return False
    lits = [m.replace("''", "'").lower() for m in re.findall(r"'((?:[^']|'')*)'", cond)]
    if not lits:
        return False
    return any(term and any(term in lit for lit in lits) for term in search_terms)


def base_filters_info(ds: Dict[str, Any], search_terms: Optional[List[str]] = None) -> Tuple[List[str], bool]:
    """Row-hygiene conditions the dashboard's charts apply (deleted rows, archived rows, test rows).
    Returns (conditions, relaxed_any). When an explicit text search overlaps the quoted literals of
    a literal-exclusion ('NOT IN ...') filter, only that conflicting exclusion is omitted."""
    norm_terms = [t.strip().lower() for t in (search_terms or []) if str(t).strip()]
    out: List[str] = []
    relaxed = False
    for key, rx in _HYGIENE.items():
        seen: Dict[str, int] = {}
        for f in ds.get("chart_filters") or []:
            for c in f.get("where") or []:
                if rx.search(c):
                    seen[c] = seen.get(c, 0) + 1
        if seen:
            chosen = max(sorted(seen), key=lambda k: seen[k])
            if key == "test_rows" and _filter_conflicts_with_search(chosen, norm_terms):
                relaxed = True
                continue
            out.append(chosen)
    return out, relaxed


def base_filters(ds: Dict[str, Any], search_terms: Optional[List[str]] = None) -> List[str]:
    """Row-hygiene conditions the dashboard's charts apply (deleted rows, archived rows, test rows)."""
    conds, _ = base_filters_info(ds, search_terms=search_terms)
    return conds


def table_source(ds: Dict[str, Any], search_terms: Optional[List[str]] = None) -> str:
    """The dataset's real source, wrapped in its row-hygiene filters (what a short table name stands for)."""
    token = _table_token(ds)
    real = re.sub(r"\s+AS\s+virtual_table\s*$", "", str(ds.get("from_clause") or token).strip(), flags=re.IGNORECASE)
    conds = base_filters(ds, search_terms=search_terms)
    if conds:
        return f"(SELECT * FROM {real} AS v WHERE {' AND '.join(f'({c})' for c in conds)})"
    return real if real.startswith("(") else f"(SELECT * FROM {real})"


def n8n_rules(schema_ctx: Dict[str, Any], intent: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Everything the n8n 'Prepare SQL' node needs to make the model's SQL exact (same rules as Python)."""
    search_terms = _search_terms_from_intent(intent)
    valid: Dict[str, Dict[str, str]] = {}
    relaxed_any = False
    tables = []
    for ds in schema_ctx.get("datasets") or []:
        for col, vals in (ds.get("categorical_values") or {}).items():
            d = valid.setdefault(col.lower(), {})
            for v in vals:
                if v is not None and str(v).strip():
                    d.setdefault(str(v).strip().upper(), str(v).strip())
        _, relaxed = base_filters_info(ds, search_terms=search_terms)
        relaxed_any = relaxed_any or relaxed
        tables.append({
            "token": _table_token(ds),
            "schema": str(ds.get("schema") or ""),
            "db": str(ds.get("db") or ""),
            "source": table_source(ds, search_terms=search_terms),
            "relaxed_hygiene": relaxed,
        })
    return {
        "tables": tables,
        "valid_values": {k: list(v.values()) for k, v in valid.items()},
        "blocked": [str(c) for c in schema_ctx.get("blocked_columns") or []],
        "relaxed_hygiene": relaxed_any,
    }


def expand_tables(sql: str, schema_ctx: Dict[str, Any], search_terms: Optional[List[str]] = None) -> str:
    """Replace the short table names with the dataset's real source, wrapped in its base filters."""
    for ds in schema_ctx.get("datasets") or []:
        token = _table_token(ds)
        schema = str(ds.get("schema") or "")
        source = table_source(ds, search_terms=search_terms)

        def sub(m: "re.Match[str]", source=source, token=token) -> str:
            tail = m.group("tail") or ""
            has_alias = bool(re.match(r"\s+(?:AS\s+)?(?!(?:WHERE|GROUP|ORDER|LIMIT|JOIN|LEFT|RIGHT|INNER|ON|UNION|HAVING)\b)\w+", tail, re.IGNORECASE))
            return f"{m.group('kw')} {source}" + ("" if has_alias else f" AS {token}") + tail

        pre = rf"(?:\"?{re.escape(schema)}\"?\.)?" if schema else ""
        pat = rf"(?P<kw>\bFROM|\bJOIN)\s+{pre}\"?{re.escape(token)}\"?\b(?P<tail>\s*[^\s,)]*)?"
        sql = re.sub(pat, sub, sql, flags=re.IGNORECASE)
    return sql


_PRED_RE = re.compile(
    r"(?<![\w.])(?P<qual>\w+\.)?(?P<col>[A-Za-z_]\w*)\s*(?P<op>=|<>|!=|\bNOT\s+IN\b|\bIN\b)\s*"
    r"(?P<val>\((?:\s*'(?:[^']|'')*'\s*,?)+\)|'(?:[^']|'')*')", re.IGNORECASE)
_LIKE_RE = re.compile(
    r"(?<![\w.(])(?P<qual>\w+\.)?(?P<col>[A-Za-z_]\w*)\s+(?P<op>(?:NOT\s+)?I?LIKE)\s+(?P<val>'(?:[^']|'')*')",
    re.IGNORECASE,
)


def normalize_predicates(sql: str, schema_ctx: Dict[str, Any]) -> Tuple[str, str]:
    """Make text comparisons case/space-insensitive (the data has 'mAlE', 'Male', 'MALE') and check every
    literal against the real values of that column. Returns (sql, error); error is fed back to the model."""
    valid: Dict[str, Dict[str, str]] = {}
    for ds in schema_ctx.get("datasets") or []:
        for col, vals in (ds.get("categorical_values") or {}).items():
            d = valid.setdefault(col.lower(), {})
            for v in vals:
                if v is not None and str(v).strip():
                    d.setdefault(str(v).strip().upper(), str(v).strip())
    problems: List[str] = []

    def fix(m: "re.Match[str]") -> str:
        col = m.group("col").lower()
        if col not in valid:
            return m.group(0)
        lits = re.findall(r"'((?:[^']|'')*)'", m.group("val"))
        bad = [x for x in lits if x.replace("''", "'").strip().upper() not in valid[col]]
        if bad:
            ex = " | ".join(list(valid[col].values())[:30])
            problems.append(f"'{bad[0]}' is not a value of column {col}; valid values are: {ex}")
            return m.group(0)
        lhs = f"UPPER(TRIM(CAST({(m.group('qual') or '')}{m.group('col')} AS TEXT)))"
        rhs = re.sub(r"'((?:[^']|'')*)'", lambda x: "'" + x.group(1).strip().upper() + "'", m.group("val"))
        return f"{lhs} {m.group('op').upper()} {rhs}"

    def fix_like(m: "re.Match[str]") -> str:
        op = "NOT LIKE" if re.match(r"NOT\s+", m.group("op"), re.IGNORECASE) else "LIKE"
        lhs = f"UPPER(TRIM(CAST({(m.group('qual') or '')}{m.group('col')} AS TEXT)))"
        rhs = re.sub(r"'((?:[^']|'')*)'", lambda x: "'" + x.group(1).upper() + "'", m.group("val"))
        return f"{lhs} {op} {rhs}"

    out = _PRED_RE.sub(fix, sql)
    out = _LIKE_RE.sub(fix_like, out)
    return out, "; ".join(problems)


_schema_text_cache: Tuple[int, str] = (0, "")


def _static_prefix(schema_ctx: Dict[str, Any], region: str) -> str:
    global _schema_text_cache
    text = compact_schema(schema_ctx)
    blocked = ", ".join(sorted(str(c) for c in schema_ctx.get("blocked_columns") or []))
    return (
        f"PostgreSQL for the SamarthX dashboard ({region}). Write ONE read-only SELECT using only the TABLE names below, without schema prefix.\n"
        "Reply format: first line 'DATABASE: <name in brackets>', then the SQL. No commentary.\n"
        "If a needed field is not in cols, reply only 'OUT_OF_SCOPE: <missing field>'. Never guess columns, never drop a condition.\n"
        "Text filters: use UPPER(TRIM(CAST(col AS TEXT))) = 'VALUE' ONLY for listed values. "
        "For name/substring searches use UPPER(TRIM(CAST(col AS TEXT))) LIKE '%TEXT%' (no unrequested status/equality filters). "
        "Never JOIN tables from different [db] databases. 'how many' = COUNT(*).\n"
        + (f"Forbidden columns: {blocked}.\n" if blocked else "")
        + "SCHEMA\n" + text
    )


def named_values(question: str) -> List[Tuple[str, str]]:
    """(column, value) pairs the question names, matched against real dimension values
    ("government schools" -> school_type = 'Govt School')."""
    try:
        try:
            from ai_integration.agents.filter_agent import interpret  # type: ignore
        except ImportError:
            from agents.filter_agent import interpret  # type: ignore
        out: List[Tuple[str, str]] = []
        for m in interpret(question).matches:
            col = str(m.dim.key).split("|")[-1]
            if col and m.value is not None and (col, str(m.value)) not in out:
                out.append((col, str(m.value)))
        return out
    except Exception:
        return []


def build_prompt(question: str, history: List[Dict[str, Any]], schema_ctx: Dict[str, Any],
                 region: str, intent: Optional[Dict[str, Any]] = None, error: str = "", prev_sql: str = "") -> str:
    hints: List[str] = []
    it = intent or {}
    if it.get("numeric"):
        hints.append("Apply these limits exactly (same numbers and direction): " + "; ".join(it["numeric"]))
    if it.get("negations"):
        hints.append("The question negates a condition: use NOT / <> / NOT IN.")
    gc = it.get("group_condition") or ""
    if gc == "approx_equal":
        hints.append(
            "This asks about GROUPS where two subgroup counts/ratios are nearly equal (NOT the overall total or overall ratio). "
            "Use a subquery or CTE: GROUP BY the group column (excluding NULL/blank), require both counts > 0, and use "
            "HAVING ABS(COUNT(*) FILTER (WHERE <cond A>) - COUNT(*) FILTER (WHERE <cond B>)) <= 1 "
            "or a ratio condition BETWEEN 0.9 AND 1.1. "
            "If the question asks 'how many', wrap that subquery in SELECT COUNT(*) FROM (...)."
        )
    elif gc == "equal":
        hints.append(
            "This asks about GROUPS where two subgroup counts/ratios are equal (NOT the overall total or overall ratio). "
            "Use a subquery or CTE: GROUP BY the group column (excluding NULL/blank), use "
            "HAVING COUNT(*) FILTER (WHERE <cond A>) = COUNT(*) FILTER (WHERE <cond B>) "
            "AND COUNT(*) FILTER (WHERE <cond A>) > 0 (so 0=0 groups are excluded). "
            "If the question asks 'how many', wrap that subquery in SELECT COUNT(*) FROM (...)."
        )
    elif gc == "comparative":
        hints.append(
            "This asks about GROUPS comparing two subgroup counts within each group (NOT the overall total or overall ratio). "
            "Use a subquery or CTE: GROUP BY the group column (excluding NULL/blank) with "
            "HAVING COUNT(*) FILTER (WHERE <cond A>) > (or <) COUNT(*) FILTER (WHERE <cond B>). "
            "If the question asks 'how many', wrap that subquery in SELECT COUNT(*) FROM (...)."
        )
    elif gc in ("nested_clause", "per_group_ratio"):
        hints.append(
            "This evaluates a condition or ratio PER GROUP (NOT across the whole table). "
            "Use GROUP BY on the group column with HAVING / per-group FILTER aggregates in a subquery or CTE; "
            "if the question asks 'how many <groups>', wrap it in SELECT COUNT(*) FROM (...)."
        )
    if it.get("text_searches"):
        hints.append(
            "Apply these text searches case-insensitively on the matching text column "
            "(use UPPER(TRIM(CAST(col AS TEXT))) LIKE ...; do not add unrequested status filters): "
            + "; ".join(f"'{t['pattern']}' -> {t['sql_like']}" for t in it["text_searches"])
        )
    if it.get("named_values"):
        hints.append("The question names these real values; filter on them exactly: " + "; ".join(
            f"{c} = '{v}' (UPPER(TRIM(CAST({c} AS TEXT))) = '{v.upper()}')" for c, v in it["named_values"]))
    if it.get("asks_for_rows"):
        hints.append("The user wants rows, not a total: select the relevant columns, LIMIT 100.")
    if it.get("kind") == "breakdown":
        hints.append("One row per category with COUNT(*), ordered by count DESC.")
    hist = " | ".join(str(m.get("content", ""))[:100] for m in (history or [])[-2:]
                      if isinstance(m, dict) and str(m.get("role", "")).lower() == "user")
    retry = (
        f"Previous SQL failed: {prev_sql}\nError: {error}\n"
        "Fix the error above without repeating the previous mistake.\n"
        if error else ""
    )
    # everything that changes between questions goes AFTER the static prefix (prompt-cache friendly)
    return (_static_prefix(schema_ctx, region) + "\n---\n" + "".join(h + "\n" for h in hints)
            + (f"Earlier: {hist}\n" if hist else "") + retry + f"Question: {question}\n")


def warm_up(schema_ctx: Dict[str, Any], region: str) -> float:
    """Load the model and cache the static prefix so the first real question is fast. Returns seconds."""
    t0 = time.time()
    try:
        _call_model(build_prompt("how many records are there?", [], schema_ctx, region), num_predict=8)
    except LocalSQLUnavailable as e:
        logger.warning(f"[local_sql] warm-up failed: {e}")
    return round(time.time() - t0, 1)


# ── Model call and parsing ───────────────────────────────────────────────────

def _model_installed(target: str, installed: List[str]) -> bool:
    """Return True if target matches an installed Ollama model tag (exact, or implicit ':latest')."""
    want = (target or "").strip().lower()
    if not want:
        return False
    candidates = {want}
    if ":" not in want:
        candidates.add(f"{want}:latest")
    elif want.endswith(":latest"):
        candidates.add(want[:-len(":latest")])
    return any(str(name or "").strip().lower() in candidates for name in installed)


def check_ollama_ready(timeout: float = 2.5) -> Tuple[bool, str]:
    """Lightweight pre-flight check against Ollama /api/tags.

    Returns (True, "") when Ollama is reachable and MODEL is installed;
    otherwise (False, user-facing diagnostic message naming OLLAMA_URL / MODEL).
    """
    url = f"{OLLAMA_URL.rstrip('/')}/api/tags"
    try:
        r = requests.get(url, timeout=timeout)
        r.raise_for_status()
        payload = r.json() if r.content else {}
    except (requests.exceptions.RequestException, ValueError) as e:
        return (
            False,
            f"Local SQL model (Ollama) is not reachable at {OLLAMA_URL}. "
            f"Please start Ollama ('ollama serve') and ensure model '{MODEL}' is installed. "
            f"(Details: {e.__class__.__name__}: {str(e)[:160]})",
        )
    models = payload.get("models") if isinstance(payload, dict) else None
    if isinstance(models, list):
        names = [str(m.get("name") or m.get("model") or "") for m in models if isinstance(m, dict)]
        if not _model_installed(MODEL, names):
            return (
                False,
                f"Local SQL model '{MODEL}' is not installed in Ollama at {OLLAMA_URL}. "
                f"Please run 'ollama pull {MODEL}' and try again.",
            )
    return (True, "")


def _call_model(prompt: str, num_predict: int = 300) -> str:
    try:
        r = requests.post(
            f"{OLLAMA_URL}/api/generate",
            json={"model": MODEL, "prompt": prompt, "stream": False, "keep_alive": "30m",
                  "options": {"temperature": 0.0, "num_predict": num_predict, "num_ctx": 4096}},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        return str(r.json().get("response", "")).strip()
    except requests.exceptions.RequestException as e:
        raise LocalSQLUnavailable(f"{e.__class__.__name__}: {e}") from e


def parse_model_output(raw: str) -> Tuple[str, str, str]:
    """(db, sql, out_of_scope_reason). Exactly one of sql / reason is non-empty on success."""
    text = re.sub(r"```(?:sql)?", "", raw or "", flags=re.IGNORECASE).strip()
    # reasoning models may wrap thoughts in <think> blocks
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE).strip()
    m = re.search(r"OUT_OF_SCOPE:\s*(.*)", text, flags=re.IGNORECASE | re.DOTALL)
    if m:
        return "", "", (m.group(1).strip().splitlines() or [""])[0] or "Requested field is not available."
    db_m = re.search(r"DATABASE:\s*([A-Za-z0-9_]+)", text, flags=re.IGNORECASE)
    sql_m = re.search(r"\b((?:WITH|SELECT)\b[\s\S]*)", text, flags=re.IGNORECASE)
    sql = sql_m.group(1).strip().rstrip(";").strip() if sql_m else ""
    return (db_m.group(1).lower() if db_m else ""), sql, ""


def _db_for(sql: str, declared: str, schema_ctx: Dict[str, Any]) -> str:
    """The database that owns the table the SQL reads (the model's DATABASE line is only a hint)."""
    low = sql.lower()
    for ds in schema_ctx.get("datasets") or []:
        fc = str(ds.get("from_clause") or "").lower().replace('"', "")
        tn = str(ds.get("table_name") or "").lower()
        if (fc and fc in low.replace('"', "")) or (tn and re.search(rf"\b{re.escape(tn)}\b", low)):
            return str(ds.get("db") or declared or "employee_db")
    return declared or "employee_db"


# ── Answer text from rows ────────────────────────────────────────────────────

def _fmt(v: Any) -> str:
    if isinstance(v, bool) or v is None:
        return "-" if v is None else str(v)
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    return str(v).strip()


def format_rows(question: str, rows: List[Tuple], columns: List[str], relaxed_hygiene: bool = False) -> str:
    """Plain, faithful wording of the rows the database returned."""
    note = "\n(Note: includes records normally excluded by default chart filters.)" if relaxed_hygiene else ""
    if not rows:
        return "No records match this question in the database (the query ran and returned 0 rows)." + note
    if len(rows) == 1 and len(rows[0]) == 1:
        v = rows[0][0]
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return f"There are **{_fmt(v)}** records matching this question in the database." + note
        return f"The result is **{_fmt(v)}**." + note
    numeric_last = all(isinstance(r[-1], (int, float)) and not isinstance(r[-1], bool) for r in rows) and len(columns) >= 2
    if numeric_last and len(rows) <= 40:
        label = ", ".join(c.replace("_", " ") for c in columns[:-1])
        total = sum(r[-1] for r in rows)
        lines = [f"- **{' / '.join(_fmt(x) for x in r[:-1])}**: {_fmt(r[-1])}" for r in rows]
        return f"Breakdown by {label} (total {_fmt(total)}):\n" + "\n".join(lines) + note
    shown = rows[:MAX_ROWS]
    head = " | ".join(c.replace("_", " ") for c in columns)
    body = "\n".join("- " + " | ".join(_fmt(x) for x in r) for r in shown)
    more = f"\n(showing the first {len(shown)} of {len(rows)} rows)" if len(rows) > len(shown) else ""
    return f"{len(rows)} record(s) found. Columns: {head}\n{body}{more}" + note


# ── Entry point ──────────────────────────────────────────────────────────────

def answer_with_local_sql(
    question: str,
    history: List[Dict[str, Any]],
    schema_ctx: Dict[str, Any],
    region: str,
    intent: Optional[Dict[str, Any]],
    validate_fn,                      # (sql) -> (ok, reason)
    verify_fn=None,                   # (sql) -> reason or None  (limits / negations of the question)
    run_fn=None,                      # (sql, db) -> (rows, columns)
) -> Dict[str, Any]:
    """Returns {"answer", "sql", "db"} or {"out_of_scope": True, "answer": reason}.

    Raises LocalSQLUnavailable if the model is down, DatabaseQueryError if the database fails twice."""
    t0 = time.time()
    search_terms = _search_terms_from_intent(intent)
    named = named_values(question)
    intent = dict(intent or {}, named_values=named)
    error, prev_sql = "", ""
    attempts = 3
    for attempt in range(1, attempts + 1):
        raw = _call_model(build_prompt(question, history, schema_ctx, region, intent, error, prev_sql))
        declared, sql, oos = parse_model_output(raw)
        logger.info(f"[local_sql] attempt {attempt} ({round(time.time() - t0, 1)}s): {sql or oos!r}")
        if oos:
            return {"out_of_scope": True, "answer": f"OUT_OF_SCOPE: {oos}"}
        if not sql:
            error, prev_sql = "no SQL statement was returned", raw[:200]
            continue
        sql, bad_values = normalize_predicates(sql, schema_ctx)
        if bad_values:
            error, prev_sql = bad_values, sql
            continue
        missing = [f"{c} = '{v}'" for c, v in named if v.upper() not in sql.upper()]
        if missing:
            error, prev_sql = ("The question names " + ", ".join(missing)
                               + " but the SQL does not filter on it; use exactly that value."), sql
            continue
        relaxed_used = any(
            base_filters_info(ds, search_terms=search_terms)[1]
            for ds in (schema_ctx.get("datasets") or [])
            if re.search(rf"\b{re.escape(_table_token(ds))}\b", sql, re.IGNORECASE)
        )
        sql = expand_tables(raw_sql := sql, schema_ctx, search_terms=search_terms)
        ok, why = validate_fn(sql)
        if ok and verify_fn:
            why = verify_fn(sql) or ""
            ok = not why
        if not ok:
            error, prev_sql = why, raw_sql
            continue
        db = _db_for(sql, declared, schema_ctx)
        try:
            rows, cols = run_fn(sql, db)
        except DatabaseQueryError as e:
            error, prev_sql = str(e)[:300], sql
            if attempt == attempts:
                raise
            continue
        return {"answer": format_rows(question, rows, cols, relaxed_hygiene=relaxed_used), "sql": sql, "db": db,
                "rows": len(rows), "latency_s": round(time.time() - t0, 1)}
    return {"answer": "", "sql": "", "db": "", "failed": error}


def answer_via_n8n(
    question: str,
    history: List[Dict[str, Any]],
    schema_ctx: Dict[str, Any],
    region: str,
    intent: Optional[Dict[str, Any]],
    post_fn,                          # (extra_payload) -> (status, response text)   [the n8n webhook]
    validate_fn,                      # (sql) -> (ok, reason)
    verify_fn=None,                   # (sql) -> reason or None
) -> Tuple[int, str]:
    """The n8n workflow writes (local model), validates, executes and formats; Python supplies the prompt and
    the exactness rules, retries with the error as feedback, and checks the SQL n8n ran against the question.

    Returns (status, json text) in the n8n response shape. A non-200 status means n8n itself is unavailable."""
    rules = n8n_rules(schema_ctx, intent=intent)
    named = named_values(question)
    intent = dict(intent or {}, named_values=named)
    error, prev_sql = "", ""
    attempts = 3
    for attempt in range(1, attempts + 1):
        status, text = post_fn({
            "sql_prompt": build_prompt(question, history, schema_ctx, region, intent, error, prev_sql),
            "rules": rules, "model": MODEL,
        })
        if status != 200 or not (text or "").strip():
            return status if status != 200 else -1, text or "empty response from n8n"
        try:
            data = json.loads(text)
        except ValueError:
            return -1, f"n8n returned non-JSON: {text[:120]}"
        if not isinstance(data, dict):
            return -1, "n8n returned an unexpected payload"
        if data.get("out_of_scope") or str(data.get("answer", "")).strip().startswith("OUT_OF_SCOPE:"):
            return 200, json.dumps(data)
        if data.get("failed") or not str(data.get("sql") or "").strip():
            error, prev_sql = str(data.get("failed") or "no SQL was run"), str(data.get("sql") or "")
            logger.info(f"[n8n-sql] attempt {attempt} rejected inside n8n: {error[:160]}")
            continue
        sql = str(data["sql"])
        ok, why = validate_fn(sql)
        missing = [f"{c} = '{v}'" for c, v in named if v.upper() not in sql.upper()]
        if ok and missing:
            ok, why = False, ("The question names " + ", ".join(missing)
                              + " but the SQL does not filter on it; use exactly that value.")
        if ok and verify_fn:
            why = verify_fn(sql) or ""
            ok = not why
        if not ok:
            error, prev_sql = why, sql
            logger.info(f"[n8n-sql] attempt {attempt} rejected by pipeline checks: {why[:160]}")
            continue
        return 200, json.dumps(data, default=str)
    return 200, json.dumps({"answer": "", "sql": "", "db": "", "failed": error})
