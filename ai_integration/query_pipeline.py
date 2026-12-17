"""
SamarthX Superset - Shared AI Query Execution Pipeline
═══════════════════════════════════════════════════════════════════════════════
Single source of truth used by both:
1. Real-time WebSocket server (`websocket_server.py`)
2. Superset HTTP fallback proxy (`/api/ai-chat` in `superset_config.py`)

Ensures identical security guardrails, multi-agent chart routing, comparison
ratios, scope gating, live PostgreSQL querying, n8n fallback, and KPI payload
extraction regardless of transport.
═══════════════════════════════════════════════════════════════════════════════
"""

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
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
    from ai_integration.scope import check_scope  # type: ignore
except ImportError:
    try:
        from scope import check_scope  # type: ignore
    except ImportError:
        check_scope = None

try:
    from ai_integration.term_check import check_question_terms  # type: ignore
except ImportError:
    try:
        from term_check import check_question_terms  # type: ignore
    except ImportError:
        check_question_terms = None

try:
    from ai_integration.service_manager import ensure_n8n_running, is_n8n_http_ready  # type: ignore
except ImportError:
    try:
        from service_manager import ensure_n8n_running, is_n8n_http_ready  # type: ignore
    except ImportError:
        ensure_n8n_running = None
        is_n8n_http_ready = None

logger = logging.getLogger("samarthx.query_pipeline")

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
    """Translate query and extracted metric metadata into a clear intent summary."""
    if extracted_metric and extracted_metric.get("intent_summary"):
        return {
            "intent_summary": extracted_metric["intent_summary"],
            "target_category": extracted_metric.get("category", "Departmental Records"),
            "target_kpi": extracted_metric.get("target_kpi", "kpi_metric"),
        }

    q_lower = question.lower()
    category = extracted_metric.get("category", "General Demographic")
    target_kpi = extracted_metric.get("title", "Workforce Metric")
    intent_summary = f"Inquiry for {category.lower()} across Goa education system."

    if "female" in q_lower and "regular" in q_lower:
        intent_summary = "Demographic count of female regular teaching staff across all Goa schools."
    elif "male" in q_lower and "regular" in q_lower:
        intent_summary = "Demographic count of male regular teaching staff across all Goa schools."
    elif "non-regular" in q_lower or "contract" in q_lower:
        intent_summary = "Count of contract, temporary, and non-regular teachers."
    elif "regular" in q_lower and ("teacher" in q_lower or "staff" in q_lower):
        intent_summary = "Total count of permanent and regular teaching personnel."
    elif "teaching" in q_lower and "non-teaching" not in q_lower:
        intent_summary = "Count of active teaching faculty in Goa institutions."
    elif "non-teaching" in q_lower or "non teaching" in q_lower:
        intent_summary = "Count of administrative and non-teaching support employees."
    elif "school" in q_lower:
        if "govt" in q_lower or "government" in q_lower:
            intent_summary = "Demographic count of Government-operated schools in Goa."
        else:
            intent_summary = "Total institutional count of schools across Goa state."
    elif "employee" in q_lower or "staff" in q_lower:
        intent_summary = "Total workforce count across Goa Education Department."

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
        )
        clean_ans = re.sub(r"(?:\r?\n)+\s*[•\-\*]\s*.*", "", clean_ans, flags=re.DOTALL).strip()
        if clean_ans:
            return clean_ans

    val = extracted_metric.get("value", "")
    if val and val != "Verified":
        return f"There are **{val}** records matching this inquiry in the database."

    return "No records were found matching your inquiry."


def call_n8n_with_retry(
    question: str,
    history: List[Dict[str, Any]],
    dashboard_context: Dict[str, Any],
    on_step: Optional[StepCallback] = None,
    ensure_n8n_fn: Optional[Callable[..., Any]] = None,
    max_attempts: int = 3,
    retry_delay: float = 2.0,
) -> Tuple[int, str]:
    """POST the query payload to n8n with test-webhook fallback and bounded retries."""
    n8n_url = get_n8n_webhook_url()
    req_data = json.dumps({
        "question": question,
        "history": history,
        "dashboard_context": dashboard_context,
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


def _out_of_scope_result(
    question: str,
    reply: str,
    guard_info: Dict[str, Any],
    start_time: float,
    intent_summary: str,
) -> Dict[str, Any]:
    """A polite refusal that queries nothing and is not broadcast to other windows."""
    total_time = round((time.time() - start_time) * 1000, 1)
    logger.info(f"[scope] {question!r} is out of scope; replied without querying ({total_time} ms)")
    return {
        "status_code": 200,
        "should_broadcast": False,
        "payload": {
            "type": "chat_response",
            "question": question,
            "answer": reply,
            "out_of_scope": True,
            "sql": "",
            "db": "Not queried",
            "guardrail": guard_info,
            "intent_meta": {
                "intent_summary": intent_summary,
                "target_category": "Out of scope",
            },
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
                "answer": "Please enter a question about SamarthX schools or employees.",
            },
        }

    question = _normalize_question(cleaned_raw)
    start_time = time.time()
    stats_state["total_queries_processed"] = int(stats_state.get("total_queries_processed", 0)) + 1

    # Step 1: Security & Policy Validation
    _emit_step(on_step, {
        "type": "step",
        "step_id": 1,
        "stage": "guardrail_check",
        "message": "Step 1: Validating query parameters...",
    })

    guard_info: Dict[str, Any] = {
        "status": "SAFE",
        "allowed": True,
        "model": "Security Policy Inspector",
        "check_type": "security_policy",
        "latency_ms": 0.0,
    }
    if guardrail:
        try:
            guard_result = guardrail.evaluate(question)
            guard_info = guard_result.to_dict()
        except Exception as ge:
            logger.warning(f"Guardrail evaluation error: {ge}")

    if not guard_info.get("allowed", True):
        total_time = round((time.time() - start_time) * 1000, 1)
        stats_state["guardrail_status"] = "BLOCKED"
        return {
            "status_code": 200,
            "should_broadcast": False,
            "payload": {
                "type": "chat_response",
                "question": question,
                "answer": str(guard_info.get("message") or "Query was blocked by security guardrails."),
                "guardrail_blocked": True,
                "category": guard_info.get("category", "safety"),
                "guardrail": guard_info,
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

    # Filter-term check, driven by the Superset catalog and the live data (term_check.py).
    # A place or name that is in no record ("schools in Pune") is refused. One that is in
    # the records but in no chart ("schools in Margao") skips the chart agents, which would
    # ignore it and return the overall total, and goes to text-to-SQL instead.
    term_result: Optional[Dict[str, Any]] = None
    if check_question_terms:
        try:
            term_result = check_question_terms(question)
        except Exception as te:
            logger.warning(f"Filter-term check error: {te}")
    if term_result and term_result.get("action") == "refuse":
        return _out_of_scope_result(
            question, term_result["message"], guard_info, start_time,
            "Asks about a place or name that is not in the SamarthX data.",
        )
    use_chart_agents = not (term_result and term_result.get("action") == "adhoc")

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
            logger.info(f"Skipping chart agents: {term_result.get('terms')} must be filtered by text-to-SQL")
        elif resolve_query:
            aligned_chart = resolve_query(question, dashboard_context=dashboard_context)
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

    # Scope gate: reject greetings/off-topic queries without hitting n8n
    scope_reply = check_scope(question) if check_scope else None
    if scope_reply:
        return _out_of_scope_result(
            question, scope_reply, guard_info, start_time,
            "Outside the scope of SamarthX school and employee data.",
        )

    # Step 3: Ad-hoc Text-to-SQL via n8n
    _emit_step(on_step, {
        "type": "step",
        "step_id": 3,
        "stage": "executing_query",
        "message": "Step 3: Querying database & calculating metrics...",
    })

    status_code, resp_content = call_n8n_with_retry(
        question=question,
        history=history,
        dashboard_context=dashboard_context,
        on_step=on_step,
        ensure_n8n_fn=ensure_n8n_fn,
        max_attempts=n8n_max_attempts,
    )
    total_time = round((time.time() - start_time) * 1000, 1)

    if status_code != 200:
        logger.warning(f"n8n query returned status {status_code}: {resp_content}.")
        if db_error_detail:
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

    resp_json: Dict[str, Any] = {}
    try:
        parsed_json = json.loads(resp_content)
        if isinstance(parsed_json, dict):
            resp_json = parsed_json
        else:
            resp_json = {"answer": resp_content}
    except Exception:
        resp_json = {"answer": resp_content}

    answer_text = str(resp_json.get("answer", ""))
    sql_text = str(resp_json.get("sql", ""))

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
