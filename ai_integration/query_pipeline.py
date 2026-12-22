"""
SamarthX Superset - Shared AI Query Execution Pipeline
═══════════════════════════════════════════════════════════════════════════════
Single source of truth used by both:
1. Real-time WebSocket server (`websocket_server.py`)
2. Superset HTTP fallback proxy (`/api/ai-chat` in `superset_config.py`)

Ensures identical guardrails, multi-agent chart routing, comparison ratios,
live PostgreSQL querying, n8n fallback, and KPI payload extraction regardless of
transport. Every block (attacks, off-topic, greetings, places outside the data)
is decided by the guardrail in `guardrails.py`; nothing else here refuses a question.
═══════════════════════════════════════════════════════════════════════════════
"""

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    from ai_integration.env_loader import DatabaseQueryError, load_project_env
except ImportError:
    from env_loader import DatabaseQueryError, load_project_env

load_project_env()

try:
    from ai_integration.guardrails import guardrail  # type: ignore
except ImportError:
    try:
        from guardrails import guardrail  # type: ignore
    except ImportError:
        guardrail = None

try:
    from ai_integration.dynamic_router import normalize_query_text, resolve_query  # type: ignore
except ImportError:
    try:
        from dynamic_router import normalize_query_text, resolve_query  # type: ignore
    except ImportError:
        resolve_query = None
        normalize_query_text = None

try:
    from ai_integration.chart_engine import align_query_to_charts  # type: ignore
except ImportError:
    try:
        from chart_engine import align_query_to_charts  # type: ignore
    except ImportError:
        align_query_to_charts = None

try:
    from ai_integration.service_manager import ensure_n8n_running, is_n8n_http_ready  # type: ignore
except ImportError:
    try:
        from service_manager import ensure_n8n_running, is_n8n_http_ready  # type: ignore
    except ImportError:
        ensure_n8n_running = None
        is_n8n_http_ready = None

try:
    from ai_integration.dynamic_catalog import dynamic_catalog as catalog  # type: ignore
except ImportError:
    try:
        from dynamic_catalog import dynamic_catalog as catalog  # type: ignore
    except ImportError:
        catalog = None

try:
    from ai_integration.term_check import coverage_label  # type: ignore
except ImportError:
    try:
        from term_check import coverage_label  # type: ignore
    except ImportError:
        def coverage_label() -> str:
            return "this deployment"

try:
    from ai_integration.context_resolver import resolve_followup_question  # type: ignore
except ImportError:
    try:
        from context_resolver import resolve_followup_question  # type: ignore
    except ImportError:
        resolve_followup_question = None

try:
    from ai_integration.schema_grounding import format_capabilities_summary, numeric_constraints_match_chart_buckets  # type: ignore
except ImportError:
    try:
        from schema_grounding import format_capabilities_summary, numeric_constraints_match_chart_buckets  # type: ignore
    except ImportError:
        def format_capabilities_summary(missing_terms: Optional[List[str]] = None) -> str:
            return "Sorry, I can't answer that because those fields are not available in these dashboard datasets."
        numeric_constraints_match_chart_buckets = None

try:
    from ai_integration.question_intent import (  # type: ignore
        analyze_intent, assess as assess_intent, unverified_message, verify_sql_matches_intent,
    )
except ImportError:
    from question_intent import (  # type: ignore
        analyze_intent, assess as assess_intent, unverified_message, verify_sql_matches_intent,
    )

try:
    from ai_integration import local_sql  # type: ignore
    from ai_integration.chart_engine import execute_readonly_with_columns  # type: ignore
except ImportError:
    import local_sql  # type: ignore
    from chart_engine import execute_readonly_with_columns  # type: ignore

logger = logging.getLogger("samarthx.query_pipeline")

# "n8n" (default): the n8n workflow runs the local model + Postgres, direct local path as fallback; "local"; "n8n_only".
SQL_BACKEND = os.environ.get("SQL_BACKEND", "n8n").strip().lower()

_READONLY_SQL_FORBIDDEN_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|EXECUTE|COPY)\b"
    r"|\b(INFORMATION_SCHEMA|PG_CATALOG|PG_SHADOW|PG_AUTHID)\b"
    r"|--|/\*",
    re.IGNORECASE,
)


def validate_generated_sql(
    sql: str,
    blocked_columns: Optional[List[str]] = None,
    table_dbs: Optional[Dict[str, str]] = None,
) -> Tuple[bool, str]:
    """Ensure SQL returned by external Text-to-SQL is strictly single-statement read-only, non-PII, and single-DB."""
    raw = (sql or "").strip()
    if not raw or raw.startswith("-- Live dynamic query"):
        return True, ""
    stripped = raw.rstrip(";").strip()
    if ";" in stripped:
        return False, "Multiple SQL statements are not allowed."
    if not re.match(r"^(?:SELECT|WITH)\b", stripped, re.IGNORECASE):
        return False, "Only SELECT / WITH read-only SQL queries are permitted."
    m = _READONLY_SQL_FORBIDDEN_RE.search(stripped)
    if m:
        return False, f"Forbidden SQL operation or system catalog reference: {m.group(0)}"
    if blocked_columns:
        for col in blocked_columns:
            c_clean = str(col).strip()
            if c_clean and re.search(rf"\b{re.escape(c_clean)}\b", stripped, re.IGNORECASE):
                return False, f"Query references restricted sensitive column: {c_clean}"
    if table_dbs:
        used_dbs: Dict[str, str] = {}
        for tbl in re.findall(r"\b(?:FROM|JOIN)\s+(?:\"?[\w]+\"?\.)?\"?([A-Za-z_]\w*)\"?", stripped, re.IGNORECASE):
            key = tbl.lower()
            if key in table_dbs:
                used_dbs[key] = table_dbs[key]
        unique_dbs = sorted(set(used_dbs.values()))
        if len(unique_dbs) > 1:
            by_db = "; ".join(
                f"{db}: {', '.join(sorted(k for k, v in used_dbs.items() if v == db))}"
                for db in unique_dbs
            )
            return (
                False,
                f"Cross-database JOIN is not allowed ({by_db}). "
                "Do NOT JOIN across databases; rewrite the query against ONE table from ONE database using a column listed on that table.",
            )
    return True, ""

ORG_DB_CATEGORIES = frozenset({
    "School Type",
    "Management Type",
    "Management by Education Level",
    "School Type with Level",
    "School Infrastructure",
    "Education Level",
    "Total Schools",
    "Onboarding Timeline",
    "Timeline",
})

_SCHOOL_KEYWORDS = ("school", "trust", "society", "aided", "unaided")
_STAFF_KEYWORDS = (
    "teacher",
    "employee",
    "staff",
    "teaching",
    "head",
    "hoi",
    "designation",
    "experience",
)

StepCallback = Callable[[Dict[str, Any]], None]


def get_n8n_webhook_url() -> str:
    """Resolve the n8n webhook URL at call time so .env changes take effect."""
    return os.environ.get("N8N_WEBHOOK_URL", "http://127.0.0.1:5678/webhook/ai-chat")


def default_stats_state() -> Dict[str, Any]:
    """Return a clean stats container without fabricated static KPI metrics."""
    return {
        "last_query_metric": None,
        "guardrail_status": "SAFE",
        "last_latency_ms": 0,
        "total_queries_processed": 0,
    }


def _emit_step(on_step: Optional[StepCallback], step_payload: Dict[str, Any]) -> None:
    if on_step:
        try:
            on_step(step_payload)
        except Exception as ex:
            logger.debug(f"Step callback error: {ex}")


def _normalize_question(raw_question: str) -> str:
    q = normalize_query_text(raw_question) if normalize_query_text else raw_question.strip()
    q = re.sub(r"\bhow\s+man\b", "how many", q, flags=re.IGNORECASE)
    q = re.sub(r"\bmanagd\b", "managed", q, flags=re.IGNORECASE)
    return q.strip()


def _infer_db_name(question: str, category: str, explicit_db: str = "") -> str:
    if explicit_db and explicit_db != "PostgreSQL (employee_db)":
        return explicit_db
    if category in ORG_DB_CATEGORIES:
        return "PostgreSQL (org_db)"
    if category:
        return "PostgreSQL (employee_db)"
    q_lower = question.lower()
    if any(k in q_lower for k in _SCHOOL_KEYWORDS) and not any(e in q_lower for e in _STAFF_KEYWORDS):
        return "PostgreSQL (org_db)"
    return "PostgreSQL (employee_db)"


def extract_stats_from_output(
    question: str,
    answer: str,
    sql: str = "",
    dashboard_context: Optional[Dict[str, Any]] = None,
    align_to_charts: bool = True,
) -> Dict[str, Any]:
    """
    Extract KPI numbers, entity mappings, filter tags, and categorical breakdown
    using the dynamic chart alignment engine. Raises DatabaseQueryError if the
    database itself failed.

    Pass ``align_to_charts=False`` when the question filters on something no chart
    applies; the chart's figure would otherwise replace the n8n answer.
    """
    q_norm = normalize_query_text(question) if normalize_query_text else question
    q_lower = q_norm.lower()

    numbers_found = re.findall(r"\b\d{1,3}(?:,\d{3})+\b|\b\d+\b", answer or "")
    primary_num = None
    if numbers_found:
        valid_nums = [
            n for n in numbers_found if n not in ("2023", "2024", "2025", "2026") or len(numbers_found) == 1
        ]
        primary_num = valid_nums[0] if valid_nums else numbers_found[0]

    if primary_num:
        try:
            num_clean = int(primary_num.replace(",", ""))
            formatted_value = f"{num_clean:,}"
            raw_numeric: Optional[int] = num_clean
        except Exception:
            formatted_value = primary_num
            raw_numeric = None
    else:
        formatted_value = "Verified"
        raw_numeric = None

    aligned = None
    try:
        if not align_to_charts:
            pass
        elif resolve_query:
            aligned = resolve_query(question, raw_numeric, dashboard_context=dashboard_context)
        elif align_query_to_charts:
            aligned = align_query_to_charts(question, raw_numeric, dashboard_context=dashboard_context)
    except DatabaseQueryError:
        raise
    except Exception as e:
        logger.warning(f"Dynamic chart alignment error: {e}")

    keywords = [w for w in q_lower.replace("?", "").replace(",", "").split() if len(w) > 2]

    if aligned:
        target_kpi = aligned.get("target_kpi")
        matched_slices = dict(aligned.get("matched_slices") or {})
        entities: Dict[str, Any] = {}
        if target_kpi:
            entities[target_kpi] = aligned.get("numeric_value")
        for k, v in matched_slices.items():
            entities[k.lower().replace(" ", "_")] = v

        return {
            "title": aligned["title"],
            "value": aligned["value"],
            "numeric_value": aligned["numeric_value"],
            "category": aligned["category"],
            "target_kpi": target_kpi,
            "filter_tag": aligned["filter_tag"],
            "entities": entities,
            "matched_slices": matched_slices,
            "auth_text": aligned.get("auth_text", ""),
            "db": aligned.get("db"),
            "slice_id": aligned.get("slice_id"),
            "dashboard_id": aligned.get("dashboard_id"),
            "question": question,
            "keywords": keywords,
            "timestamp": time.time(),
            "extracted_numbers": numbers_found[:6],
        }

    if "school" in q_lower:
        category = "School Inquiry"
        title = "School Data"
    elif any(w in q_lower for w in ["teacher", "employee", "staff"]):
        category = "Staff Inquiry"
        title = "Employee Data"
    else:
        category = "Database Query"
        title = "Query Result"

    entities = {"result": raw_numeric} if raw_numeric is not None else {}
    return {
        "title": title,
        "value": formatted_value,
        "numeric_value": raw_numeric,
        "category": category,
        "target_kpi": "adhoc_query",
        "filter_tag": "Live Database Record",
        "entities": entities,
        "matched_slices": {},
        "auth_text": "",
        "question": question,
        "keywords": keywords,
        "timestamp": time.time(),
        "extracted_numbers": numbers_found[:6],
    }


def generate_human_readable_intent(
    question: str,
    extracted_metric: Dict[str, Any],
    guard_info: Dict[str, Any],
) -> Dict[str, Any]:
    """Translate query and extracted metric metadata into a clear dynamic intent summary."""
    if extracted_metric and extracted_metric.get("intent_summary"):
        return {
            "intent_summary": extracted_metric["intent_summary"],
            "target_category": extracted_metric.get("category", "Departmental Records"),
            "target_kpi": extracted_metric.get("target_kpi", "kpi_metric"),
        }

    region = coverage_label()
    category = str(extracted_metric.get("category") or "Dashboard Inquiry")
    target_kpi = str(extracted_metric.get("title") or "Dashboard Metric")
    filter_tag = str(extracted_metric.get("filter_tag") or "").strip()

    if filter_tag and filter_tag.lower() != target_kpi.lower():
        intent_summary = f"Inquiry for {filter_tag} ({target_kpi}) across {region} records."
    else:
        intent_summary = f"Inquiry for {target_kpi} ({category}) across {region} records."

    return {
        "intent_summary": intent_summary,
        "target_category": category,
        "target_kpi": target_kpi,
    }


def format_authentic_response(
    question: str,
    raw_answer: str,
    extracted_metric: Dict[str, Any],
    sql: str = "",
) -> str:
    """Produce executive-ready text from aligned chart metrics or n8n answers."""
    if extracted_metric and extracted_metric.get("auth_text"):
        return extracted_metric["auth_text"]

    if raw_answer and raw_answer.strip():
        clean_ans = raw_answer.strip()
        clean_ans = re.sub(
            r"^(?:According to (?:the )?(?:database|records|verified records)[,\s]*)+",
            "",
            clean_ans,
            flags=re.IGNORECASE,
        ).strip()
        if clean_ans:
            return clean_ans

    val = extracted_metric.get("value", "")
    if val and val != "Verified":
        return f"There are **{val}** records matching this inquiry in the database."

    return unverified_message("the query service returned no answer text")


def _build_n8n_schema_payload(dashboard_context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Assemble live non-PII database schema & chart filter context from Superset catalog."""
    if not catalog or not hasattr(catalog, "build_text_to_sql_context"):
        return {}
    try:
        active_id = None
        if isinstance(dashboard_context, dict):
            raw_id = dashboard_context.get("dashboard_id")
            try:
                active_id = int(raw_id) if raw_id is not None else None
            except (TypeError, ValueError):
                active_id = None
        return catalog.build_text_to_sql_context(active_dashboard_id=active_id)
    except Exception as ex:
        logger.debug(f"Could not attach dynamic schema_context for n8n: {ex}")
        return {}


def call_n8n_with_retry(
    question: str,
    history: List[Dict[str, Any]],
    dashboard_context: Dict[str, Any],
    intent: Optional[Dict[str, Any]] = None,
    extra_payload: Optional[Dict[str, Any]] = None,
    on_step: Optional[StepCallback] = None,
    ensure_n8n_fn: Optional[Callable[..., Any]] = None,
    max_attempts: int = 3,
    retry_delay: float = 2.0,
) -> Tuple[int, str]:
    """POST the query payload + live Superset schema metadata to n8n with bounded retries."""
    n8n_url = get_n8n_webhook_url()
    schema_context = _build_n8n_schema_payload(dashboard_context)
    req_data = json.dumps({
        "question": question,
        "history": history,
        "dashboard_context": dashboard_context,
        "coverage_region": coverage_label(),
        "schema_context": schema_context,
        "intent": intent or {},
        **(extra_payload or {}),
    }).encode("utf-8")

    last_error = ""
    if ensure_n8n_fn and is_n8n_http_ready and not is_n8n_http_ready(timeout=0.8):
        logger.info("n8n is offline or warming up. Notifying client and ensuring service...")
        _emit_step(on_step, {
            "type": "step",
            "step_id": 3,
            "stage": "warming_up",
            "message": "Step 3: Initializing query engine (n8n warming up, please wait)...",
        })
        try:
            ensure_n8n_fn(60.0)
        except Exception as ex:
            logger.warning(f"n8n warm-up helper error: {ex}")

    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(
            n8n_url,
            data=req_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=600) as response:
                return (200, response.read().decode("utf-8", errors="ignore"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                test_url = n8n_url.replace("/webhook/", "/webhook-test/")
                try:
                    test_req = urllib.request.Request(
                        test_url,
                        data=req_data,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(test_req, timeout=600) as t_resp:
                        return (200, t_resp.read().decode("utf-8", errors="ignore"))
                except Exception:
                    pass
            body = e.read().decode("utf-8", errors="ignore") if hasattr(e, "read") else ""
            return (e.code, body or str(e) or f"HTTP {e.code}")
        except urllib.error.URLError as ue:
            reason = str(ue.reason) if hasattr(ue, "reason") else str(ue)
            status, content = (-1, f"Connection error: {reason}")
        except Exception as ex:
            err_msg = str(ex)
            if not err_msg and ex.__class__.__name__ == "RemoteDisconnected":
                err_msg = "Query service closed connection unexpectedly during startup"
            status, content = (-1, err_msg or ex.__class__.__name__)

        last_error = content
        if status == -1 and attempt < max_attempts:
            logger.warning(f"Query attempt {attempt}/{max_attempts} failed: {content}. Retrying in {retry_delay}s...")
            _emit_step(on_step, {
                "type": "step",
                "step_id": 3,
                "stage": "retrying",
                "message": f"Step 3: Connecting to database query engine (attempt {attempt + 1}/{max_attempts})...",
            })
            if ensure_n8n_fn:
                try:
                    ensure_n8n_fn(30.0)
                except Exception:
                    pass
            time.sleep(retry_delay)
        else:
            return (status, content)

    return (-1, last_error)


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _should_probe_ollama() -> bool:
    if SQL_BACKEND == "local":
        return True
    return (not _is_loopback_url(local_sql.OLLAMA_URL)) or _is_loopback_url(get_n8n_webhook_url())


def call_sql_backend(
    question: str,
    history: List[Dict[str, Any]],
    dashboard_context: Dict[str, Any],
    intent: Optional[Dict[str, Any]],
    question_intent: Any,
    on_step: Optional[StepCallback],
    ensure_n8n_fn: Optional[Callable[..., Any]],
    max_attempts: int,
) -> Tuple[int, str]:
    """(status, json text) in the n8n response shape.

    SQL_BACKEND=n8n (default): the n8n workflow (local Ollama model, validation, execution, formatting) runs the
        question; if n8n is down or empty, the direct local path below answers instead.
    SQL_BACKEND=local: the direct local path first, n8n as the fallback.
    SQL_BACKEND=n8n_only: n8n only (no fallback)."""
    schema_ctx = _build_n8n_schema_payload(dashboard_context)
    if not schema_ctx.get("datasets") or not any((ds.get("categorical_values") or {}) for ds in schema_ctx["datasets"]):
        # Without the catalog there are no real column values to check a generated query against.
        return (-1, "The data catalog could not be loaded, so a SQL query cannot be verified.")

    # Pre-flight check Ollama before invoking n8n: the n8n workflow's Ollama node has no error
    # branch, so if Ollama is down or missing the model, n8n returns an empty response instead.
    probe_ollama = _should_probe_ollama()
    if probe_ollama:
        ollama_ok, ollama_err = local_sql.check_ollama_ready()
        if not ollama_ok:
            logger.warning(f"Ollama pre-flight check failed before SQL generation: {ollama_err}")
            return (-2, ollama_err)

    blocked: List[str] = [str(c) for c in schema_ctx.get("blocked_columns") or []]
    table_dbs: Dict[str, str] = {
        str(ds.get("table_name") or "").strip().lower(): str(ds.get("db") or "")
        for ds in (schema_ctx.get("datasets") or [])
        if ds.get("table_name") and ds.get("db")
    }
    validate = lambda q: validate_generated_sql(q, blocked_columns=blocked, table_dbs=table_dbs)
    verify = lambda q: verify_sql_matches_intent(question_intent, q)

    def via_n8n() -> Tuple[int, str]:
        return local_sql.answer_via_n8n(
            question, history, schema_ctx, coverage_label(), intent,
            post_fn=lambda extra: call_n8n_with_retry(
                question=question, history=history, dashboard_context=dashboard_context, intent=intent,
                extra_payload=extra, on_step=on_step, ensure_n8n_fn=ensure_n8n_fn, max_attempts=max_attempts),
            validate_fn=validate, verify_fn=verify,
        )

    local_unavailable_reason: Optional[str] = None

    def direct_local() -> Optional[Tuple[int, str]]:
        nonlocal local_unavailable_reason
        try:
            out = local_sql.answer_with_local_sql(
                question, history, schema_ctx, coverage_label(), intent,
                validate_fn=validate, verify_fn=verify,
                run_fn=lambda q, db: execute_readonly_with_columns(q, db),
            )
            return (200, json.dumps(out, default=str))
        except local_sql.LocalSQLUnavailable as ex:
            local_unavailable_reason = str(ex)
            logger.warning(f"Local SQL model unavailable ({ex})")
        except DatabaseQueryError as ex:
            return (200, json.dumps({"answer": "", "sql": "", "db_error": str(ex)}))
        return None

    def _unreachable_result(n8n_status: int, n8n_text: str) -> Tuple[int, str]:
        if local_unavailable_reason:
            return (
                -2,
                f"Local SQL model (Ollama) is not reachable at {local_sql.OLLAMA_URL}. "
                f"Please start Ollama ('ollama serve') and ensure model '{local_sql.MODEL}' is installed. "
                f"(Details: n8n replied '{str(n8n_text)[:120]}'; Ollama error: {local_unavailable_reason[:160]})",
            )
        return n8n_status, n8n_text

    if SQL_BACKEND == "local":
        got = direct_local()
        if got is not None:
            return got
        status, text = via_n8n()
        return (status, text) if status == 200 else _unreachable_result(status, text)

    status, text = via_n8n()
    if status == 200:
        return status, text
    if SQL_BACKEND == "n8n_only":
        if probe_ollama and "OUT_OF_SCOPE:" not in str(text or ""):
            ollama_ok, ollama_err = local_sql.check_ollama_ready()
            if not ollama_ok:
                logger.warning(f"Ollama became unavailable during n8n request: {ollama_err}")
                return (-2, f"{ollama_err} (n8n replied: '{str(text)[:120]}')")
        return status, text
    logger.warning(f"n8n SQL path unavailable (status {status}: {str(text)[:120]}); using the direct local model")
    got = direct_local()
    return got if got is not None else _unreachable_result(status, text)


def _record_stats(stats_state: Dict[str, Any], extracted_metric: Dict[str, Any], total_time: float) -> None:
    stats_state["last_query_metric"] = extracted_metric
    stats_state["last_latency_ms"] = total_time
    stats_state["guardrail_status"] = "SAFE"

    kpi = extracted_metric.get("target_kpi")
    val = extracted_metric.get("value")
    if val and val != "Verified":
        if kpi == "teaching_staff":
            stats_state["teaching_staff"] = val
        elif kpi in ("total_schools", "total_schools_onboarded"):
            stats_state["total_schools"] = val
        elif kpi == "non_teaching_staff":
            stats_state["non_teaching_staff"] = val


def _db_error_result(question: str, guard_info: Dict[str, Any], total_time: float) -> Dict[str, Any]:
    return {
        "status_code": 200,
        "should_broadcast": False,
        "payload": {
            "type": "chat_response",
            "question": question,
            "answer": (
                "Unable to reach the SamarthX live PostgreSQL database right now, "
                "so I cannot verify the count. Please check database connectivity "
                "and n8n service status on the server."
            ),
            "db_error": True,
            "guardrail": guard_info,
            "total_latency_ms": total_time,
            "timestamp": time.time(),
        },
    }


def run_query_pipeline(
    raw_question: str,
    history: Optional[List[Dict[str, Any]]] = None,
    dashboard_context: Optional[Dict[str, Any]] = None,
    stats_state: Optional[Dict[str, Any]] = None,
    on_step: Optional[StepCallback] = None,
    ensure_n8n_fn: Optional[Callable[..., Any]] = ensure_n8n_running,
    n8n_max_attempts: int = 3,
) -> Dict[str, Any]:
    """
    Execute the complete SamarthX query pipeline and return a transport-neutral
    result dict containing `status_code`, `should_broadcast`, and `payload`.
    """
    history = history or []
    dashboard_context = dashboard_context or {}
    stats_state = stats_state if stats_state is not None else default_stats_state()

    cleaned_raw = (raw_question or "").strip()
    if not cleaned_raw:
        return {
            "status_code": 400,
            "should_broadcast": False,
            "payload": {
                "type": "error",
                "message": "Question cannot be empty.",
                "answer": "Please enter a question about SamarthX dashboard data.",
            },
        }

    followup = resolve_followup_question(cleaned_raw, history) if resolve_followup_question else None
    question = _normalize_question(followup.resolved_question if followup else cleaned_raw)
    start_time = time.time()
    stats_state["total_queries_processed"] = int(stats_state.get("total_queries_processed", 0)) + 1

    # Step 1: Security & Policy Validation
    _emit_step(on_step, {
        "type": "step",
        "step_id": 1,
        "stage": "guardrail_check",
        "message": "Step 1: Validating query parameters...",
    })

    # The guardrail is the only place a question is blocked (guardrails.py). It fails
    # closed if unavailable or raising unexpectedly; hybrid/strict behavior lives inside guardrail.
    unavailable_info: Dict[str, Any] = {
        "status": "BLOCKED",
        "allowed": False,
        "kind": "unavailable",
        "category": "guardrail_unavailable",
        "message": ("The safety check is unavailable right now, so I can't answer this question. "
                    "Please try again in a moment."),
        "model": "Guardrail",
        "check_type": "unavailable",
        "latency_ms": 0.0,
    }
    if guardrail:
        try:
            guard_info: Dict[str, Any] = guardrail.evaluate(
                cleaned_raw,
                history=history,
                resolved_text=question,
            ).to_dict()
        except Exception as ge:
            logger.error(f"Guardrail evaluation error, blocking the question: {ge}")
            guard_info = dict(unavailable_info, reason=f"Guardrail error: {ge}")
    else:
        logger.error("Guardrail module is not available, blocking the question")
        guard_info = dict(unavailable_info, reason="Guardrail module not loaded")

    if not guard_info.get("allowed", False):
        total_time = round((time.time() - start_time) * 1000, 1)
        stats_state["guardrail_status"] = "BLOCKED"
        return {
            "status_code": 200,
            "should_broadcast": False,
            "payload": {
                "type": "chat_response",
                "question": cleaned_raw,
                "answer": str(guard_info.get("message") or "This question was blocked by the guardrail."),
                "guardrail_blocked": True,
                # Scope blocks (greeting, off topic, outside the region) are ordinary replies,
                # not security notices; the widget words them differently.
                "out_of_scope": guard_info.get("kind") == "scope",
                "category": guard_info.get("category", "safety"),
                "guardrail": guard_info,
                "total_latency_ms": total_time,
                "timestamp": time.time(),
            },
        }

    question_intent = analyze_intent(question)
    verdict = assess_intent(question, question_intent)
    if not verdict.ok:
        total_time = round((time.time() - start_time) * 1000, 1)
        stats_state["guardrail_status"] = "BLOCKED"
        guard_info = dict(guard_info, status="BLOCKED", allowed=False, kind="scope", category=verdict.category,
                          reason=verdict.reason, message=verdict.message, check_type="intent")
        return {
            "status_code": 200,
            "should_broadcast": False,
            "payload": {
                "type": "chat_response",
                "question": cleaned_raw,
                "answer": verdict.message,
                "guardrail_blocked": True,
                "out_of_scope": True,
                "category": verdict.category,
                "guardrail": guard_info,
                "intent": question_intent.to_dict(),
                "total_latency_ms": total_time,
                "timestamp": time.time(),
            },
        }

    _emit_step(on_step, {
        "type": "step",
        "step_id": 1,
        "stage": "guardrail_passed",
        "status": "SAFE",
        "message": f"Step 1: Query validated ({guard_info.get('latency_ms', 0)}ms)",
        "guardrail": guard_info,
    })

    # The guardrail's data grounding reports names that are in the records but in no chart
    # ("schools in Margao"). The chart agents would ignore such a filter and return the
    # overall total, so the question goes to text-to-SQL instead.
    adhoc_terms = guard_info.get("adhoc_terms") or []
    # A numeric limit ("more than 10") or a negation ("not male") cannot be applied by a chart
    # unless every numeric limit matches an exact live chart bucket (e.g. a CASE range bucket).
    bucket_covered = bool(
        question_intent.numeric
        and numeric_constraints_match_chart_buckets
        and numeric_constraints_match_chart_buckets(question, question_intent)
    )
    use_chart_agents = (
        not adhoc_terms
        and not question_intent.asks_for_rows
        and (not question_intent.needs_sql_filter or bucket_covered)
    )

    # Step 2: Deterministic Subagent / Chart-Aligned SQL Resolution
    _emit_step(on_step, {
        "type": "step",
        "step_id": 2,
        "stage": "generating_sql",
        "message": "Step 2: Preparing query & routing schema...",
    })

    aligned_chart = None
    db_error_detail: Optional[str] = None
    try:
        if not use_chart_agents:
            logger.info(f"Skipping chart agents: {adhoc_terms or question_intent.to_dict()} must be filtered by text-to-SQL")
        elif resolve_query:
            aligned_chart = resolve_query(question, dashboard_context=dashboard_context, history=history)
        elif align_query_to_charts:
            aligned_chart = align_query_to_charts(question, dashboard_context=dashboard_context)
    except DatabaseQueryError as db_err:
        db_error_detail = str(db_err)
        logger.error(f"Database query error during fast-path resolution: {db_error_detail}")
    except Exception as e:
        logger.warning(f"Fast-path resolver error: {e}")

    if aligned_chart and aligned_chart.get("numeric_value") is not None:
        total_time = round((time.time() - start_time) * 1000, 1)
        authentic_answer = (
            aligned_chart.get("auth_text")
            or f"There are **{aligned_chart['value']}** records identified in the database."
        )
        sql_text = aligned_chart.get("sql") or f"-- Verified query aligned with slice: {aligned_chart.get('title')}"
        db_name = _infer_db_name(
            question,
            aligned_chart.get("category", ""),
            aligned_chart.get("db") or "",
        )
        if aligned_chart.get("agent"):
            logger.info(
                f"Answered by '{aligned_chart['agent']}' subagent (routing scores: {aligned_chart.get('routing')})"
            )

        _record_stats(stats_state, aligned_chart, total_time)
        intent_meta = generate_human_readable_intent(question, aligned_chart, guard_info)
        return {
            "status_code": 200,
            "should_broadcast": True,
            "payload": {
                "type": "chat_response",
                "question": question,
                "answer": authentic_answer,
                "sql": sql_text,
                "db": db_name,
                "guardrail": guard_info,
                "intent_meta": intent_meta,
                "stats": dict(stats_state),
                "extracted_metric": aligned_chart,
                "total_latency_ms": total_time,
                "timestamp": time.time(),
            },
        }

    # Step 3: Ad-hoc Text-to-SQL via n8n
    _emit_step(on_step, {
        "type": "step",
        "step_id": 3,
        "stage": "executing_query",
        "message": "Step 3: Querying database & calculating metrics...",
    })

    status_code, resp_content = call_sql_backend(
        question=question,
        history=history,
        dashboard_context=dashboard_context,
        intent=question_intent.to_dict(),
        question_intent=question_intent,
        on_step=on_step,
        ensure_n8n_fn=ensure_n8n_fn,
        max_attempts=n8n_max_attempts,
    )
    total_time = round((time.time() - start_time) * 1000, 1)

    if status_code != 200:
        logger.warning(f"n8n query returned status {status_code}: {resp_content}.")
        if db_error_detail:
            return _db_error_result(question, guard_info, total_time)

        if status_code == -2:
            return {
                "status_code": 200,
                "should_broadcast": False,
                "payload": {
                    "type": "chat_response",
                    "question": question,
                    "answer": resp_content,
                    "guardrail": guard_info,
                    "total_latency_ms": total_time,
                    "timestamp": time.time(),
                },
            }

        if status_code == -1:
            return {
                "status_code": 200,
                "should_broadcast": False,
                "payload": {
                    "type": "chat_response",
                    "question": question,
                    "answer": f"Could not reach the query service. Please ensure n8n is running on port 5678. (Details: {resp_content})",
                    "guardrail": guard_info,
                    "total_latency_ms": total_time,
                    "timestamp": time.time(),
                },
            }

        if status_code == 404:
            return {
                "status_code": 200,
                "should_broadcast": False,
                "payload": {
                    "type": "chat_response",
                    "question": question,
                    "answer": (
                        "The AI Chat workflow is loaded in n8n, but it is currently inactive. "
                        "Please open n8n (http://localhost:5678), open the 'SamarthX AI Chat' workflow, "
                        "and toggle the 'Active' switch in the top-right corner to ON."
                    ),
                    "guardrail": guard_info,
                    "total_latency_ms": total_time,
                    "timestamp": time.time(),
                },
            }

        error_detail = resp_content
        try:
            err_obj = json.loads(resp_content)
            error_detail = err_obj.get("message", resp_content)
        except Exception:
            pass
        if "OUT_OF_SCOPE:" in (error_detail or ""):
            reason_msg = error_detail.split("OUT_OF_SCOPE:", 1)[-1].strip()
            return {
                "status_code": 200,
                "should_broadcast": False,
                "payload": {
                    "type": "chat_response",
                    "question": cleaned_raw,
                    "answer": reason_msg or format_capabilities_summary(),
                    "guardrail_blocked": True,
                    "out_of_scope": True,
                    "category": "unsupported_data",
                    "guardrail": guard_info,
                    "total_latency_ms": total_time,
                    "timestamp": time.time(),
                },
            }
        return {
            "status_code": 200,
            "should_broadcast": False,
            "payload": {
                "type": "chat_response",
                "question": question,
                "answer": f"Unable to process query at this time. (Service error: {error_detail[:120] if error_detail else f'HTTP {status_code}'})",
                "guardrail": guard_info,
                "total_latency_ms": total_time,
                "timestamp": time.time(),
            },
        }

    if db_error_detail and not (resp_content or "").strip():
        return _db_error_result(question, guard_info, total_time)
    if not (resp_content or "").strip():
        logger.warning(f"n8n returned an empty response for {question!r}")
        return {
            "status_code": 200,
            "should_broadcast": False,
            "payload": {
                "type": "chat_response",
                "question": question,
                "answer": ("The query service returned an empty response, so I can't give a verified answer to this "
                           "question right now. Please check that the n8n 'SamarthX AI Chat' workflow is active and its "
                           "SQL model credentials are set, then try again."),
                "guardrail": guard_info,
                "total_latency_ms": total_time,
                "timestamp": time.time(),
            },
        }

    resp_json: Dict[str, Any] = {}
    try:
        parsed_json = json.loads(resp_content)
        if isinstance(parsed_json, dict):
            resp_json = parsed_json
        else:
            resp_json = {"answer": resp_content}
    except Exception:
        resp_json = {"answer": resp_content}

    if resp_json.get("failed"):
        logger.warning(f"Local SQL could not produce a valid query for {question!r}: {resp_json['failed']}")
        return {
            "status_code": 200,
            "should_broadcast": False,
            "payload": {
                "type": "chat_response",
                "question": cleaned_raw,
                "answer": unverified_message("I could not build a valid database query for it"),
                "guardrail_blocked": True,
                "out_of_scope": True,
                "category": "unverified_answer",
                "guardrail": guard_info,
                "intent": question_intent.to_dict(),
                "total_latency_ms": total_time,
                "timestamp": time.time(),
            },
        }

    if resp_json.get("db_error"):
        return _db_error_result(question, guard_info, total_time)

    if resp_json.get("out_of_scope") or str(resp_json.get("answer", "")).strip().startswith("OUT_OF_SCOPE:"):
        raw_oos = str(resp_json.get("answer", "")).strip()
        clean_oos = raw_oos.split("OUT_OF_SCOPE:", 1)[-1].strip() if "OUT_OF_SCOPE:" in raw_oos else raw_oos
        return {
            "status_code": 200,
            "should_broadcast": False,
            "payload": {
                "type": "chat_response",
                "question": cleaned_raw,
                "answer": clean_oos or format_capabilities_summary(),
                "guardrail_blocked": True,
                "out_of_scope": True,
                "category": "unsupported_data",
                "guardrail": guard_info,
                "total_latency_ms": total_time,
                "timestamp": time.time(),
            },
        }

    answer_text = str(resp_json.get("answer", ""))
    sql_text = str(resp_json.get("sql", ""))

    blocked_cols: List[str] = []
    table_dbs: Dict[str, str] = {}
    if catalog and hasattr(catalog, "sensitive_columns"):
        for ds in catalog.datasets.values():
            blocked_cols.extend(catalog.sensitive_columns(ds))
            tname = str(ds.get("table_name") or "").strip().lower()
            if tname and hasattr(catalog, "db_uri_for"):
                uri = catalog.db_uri_for(ds)
                if "/" in uri:
                    table_dbs[tname] = uri.rsplit("/", 1)[-1].split("?")[0]
    sql_ok, sql_reason = validate_generated_sql(sql_text, blocked_columns=blocked_cols, table_dbs=table_dbs)
    if not sql_ok:
        logger.warning(f"Blocked unsafe generated SQL from n8n ({sql_reason}): {sql_text}")
        return {
            "status_code": 200,
            "should_broadcast": False,
            "payload": {
                "type": "chat_response",
                "question": cleaned_raw,
                "answer": "Security Alert: The generated database query did not pass read-only safety validation and was blocked.",
                "guardrail_blocked": True,
                "out_of_scope": False,
                "category": "sql_validation_failed",
                "guardrail": guard_info,
                "total_latency_ms": total_time,
                "timestamp": time.time(),
            },
        }

    # Never present text-to-SQL output as an answer unless the query really applies what was asked.
    mismatch = verify_sql_matches_intent(question_intent, sql_text)
    if mismatch is None and not sql_text.strip():   # the workflow always returns the SQL it ran
        mismatch = "no database query was run for it, so the figure cannot be verified"
    if mismatch and db_error_detail:
        return _db_error_result(question, guard_info, total_time)
    if mismatch:
        logger.warning(f"Rejected n8n answer for {question!r}: {mismatch} (sql={sql_text!r})")
        return {
            "status_code": 200,
            "should_broadcast": False,
            "payload": {
                "type": "chat_response",
                "question": cleaned_raw,
                "answer": unverified_message(mismatch),
                "guardrail_blocked": True,
                "out_of_scope": True,
                "category": "unverified_answer",
                "guardrail": guard_info,
                "intent": question_intent.to_dict(),
                "total_latency_ms": total_time,
                "timestamp": time.time(),
            },
        }

    try:
        extracted_metric = extract_stats_from_output(
            question,
            answer_text,
            sql_text,
            dashboard_context=dashboard_context,
            align_to_charts=use_chart_agents,
        )
    except DatabaseQueryError:
        extracted_metric = {
            "title": "Database Query",
            "value": "Verified",
            "numeric_value": None,
            "category": "Database Query",
            "target_kpi": "adhoc_query",
            "filter_tag": "Live Database Record",
            "entities": {},
            "matched_slices": {},
            "auth_text": "",
            "question": question,
            "timestamp": time.time(),
        }

    db_name = _infer_db_name(
        question,
        extracted_metric.get("category", ""),
        str(extracted_metric.get("db") or resp_json.get("db", "")),
    )
    authentic_answer = format_authentic_response(question, answer_text, extracted_metric, sql_text)
    _record_stats(stats_state, extracted_metric, total_time)
    intent_meta = generate_human_readable_intent(question, extracted_metric, guard_info)

    return {
        "status_code": 200,
        "should_broadcast": True,
        "payload": {
            "type": "chat_response",
            "question": question,
            "answer": authentic_answer,
            "sql": sql_text,
            "db": db_name,
            "guardrail": guard_info,
            "intent_meta": intent_meta,
            "stats": dict(stats_state),
            "extracted_metric": extracted_metric,
            "total_latency_ms": total_time,
            "timestamp": time.time(),
        },
    }
