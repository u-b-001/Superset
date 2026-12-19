"""
SamarthX Superset - High-Performance Real-Time WebSocket Server
═══════════════════════════════════════════════════════════════════════════════
Provides bidirectional WebSocket communication for:
1. Real-time AI Chatbot streaming & progressive pipeline steps
2. Rich visual pipeline & Text-to-SQL terminal execution trace
3. Live dashboard KPI card synchronization & broadcast
═══════════════════════════════════════════════════════════════════════════════
"""

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Set

# Ensure UTF-8 stdout formatting for Windows Terminal
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# Add project root and ai_integration to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
AI_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
if str(AI_DIR) not in sys.path:
    sys.path.insert(0, str(AI_DIR))

try:
    from ai_integration.env_loader import load_project_env
except ImportError:
    from env_loader import load_project_env

load_project_env()

import websockets  # type: ignore

try:
    from websockets.asyncio.server import ServerConnection, serve as ws_serve  # type: ignore

    WS_CONNECTION_TYPE = ServerConnection
except (ImportError, AttributeError):
    try:
        from websockets.server import serve as ws_serve  # type: ignore
    except (ImportError, AttributeError):
        ws_serve = getattr(websockets, "serve", None)  # type: ignore
    WS_CONNECTION_TYPE = Any

try:
    from ai_integration.service_manager import ensure_n8n_running  # type: ignore
except ImportError:
    try:
        from service_manager import ensure_n8n_running  # type: ignore
    except ImportError:
        ensure_n8n_running = None

try:
    from ai_integration.query_pipeline import (  # type: ignore
        default_stats_state,
        extract_stats_from_output,
        format_authentic_response,
        generate_human_readable_intent,
        run_query_pipeline,
    )
except ImportError:
    from query_pipeline import (  # type: ignore
        default_stats_state,
        extract_stats_from_output,
        format_authentic_response,
        generate_human_readable_intent,
        run_query_pipeline,
    )

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [WS-Server] %(message)s",
)
logger = logging.getLogger("samarthx.websocket")
logging.getLogger("websockets.server").setLevel(logging.CRITICAL)
logging.getLogger("websockets.asyncio.server").setLevel(logging.CRITICAL)

WS_HOST = os.environ.get("WS_HOST", "0.0.0.0")
WS_PORT = int(os.environ.get("WS_PORT", "5001"))
N8N_URL = os.environ.get("N8N_WEBHOOK_URL", "http://127.0.0.1:5678/webhook/ai-chat")

# Active connected client websockets
connected_clients: Set[Any] = set()

# Current live dashboard stats state (populated only by live query execution)
current_stats: Dict[str, Any] = default_stats_state()


def _extract_client_ip(websocket: Any) -> str:
    req = getattr(websocket, "request", None)
    headers = getattr(req, "headers", None)
    if headers:
        forwarded = headers.get("X-Forwarded-For") or headers.get("X-Real-IP")
        if forwarded:
            return str(forwarded).split(",")[0].strip()
    remote = getattr(websocket, "remote_address", None)
    return str(remote[0]) if remote else "browser_client"


def print_terminal_pipeline_trace(
    question: str,
    guard_info: Dict[str, Any],
    sql: str,
    db: str,
    answer: str,
    extracted_metric: Dict[str, Any],
    total_latency_ms: float,
) -> None:
    """Print a visual pipeline trace to the WebSocket server log/terminal."""
    g_latency = guard_info.get("latency_ms", 0.0)
    g_reason = guard_info.get("reason", "Verified read-only query policy compliance")
    is_safe = guard_info.get("allowed", True)
    metric_val = extracted_metric.get("value", "N/A")
    metric_title = extracted_metric.get("title", "KPI")
    metric_cat = extracted_metric.get("category", "General")

    print("\n" + "=" * 78, flush=True)
    print(" +--------------------------------------------------------------------------+", flush=True)
    print(" |                   SAMARTHX QUERY PIPELINE & EXECUTION TRACE              |", flush=True)
    print(" +--------------------------------------------------------------------------+", flush=True)
    print(" [1] INCOMING USER QUERY:", flush=True)
    print(f'     "{question}"', flush=True)
    print("-" * 78, flush=True)
    print(" [2] QUERY VALIDATION & SECURITY AUDIT:", flush=True)
    print(f"     * Status   : {'VERIFIED (READ-ONLY)' if is_safe else 'RESTRICTED'}", flush=True)
    print(f"     * Latency  : {g_latency} ms", flush=True)
    print(f"     * Policy   : {g_reason}", flush=True)
    print("-" * 78, flush=True)

    if is_safe:
        print(" [3] DATABASE ROUTING & EXECUTION:", flush=True)
        print(f"     * Database : {db}", flush=True)
        if sql:
            print(f"     * SQL Query:\n       {sql}", flush=True)
        else:
            print("     * SQL Query: Verified Relational Aggregation Query", flush=True)
        print("-" * 78, flush=True)
        print(" [4] OFFICIAL RECORD SUMMARY:", flush=True)
        ans_preview = (answer or "").replace("\n", " ").strip()
        if len(ans_preview) > 160:
            ans_preview = ans_preview[:160] + "..."
        print(f'     "{ans_preview}"', flush=True)
        print("-" * 78, flush=True)
        print(" [5] LIVE DASHBOARD SYNC:", flush=True)
        print(f"     * Extracted KPI Value : {metric_val}", flush=True)
        print(f"     * Target KPI Metric   : {metric_title} ({metric_cat})", flush=True)
        print(f"     * Total Execution Time: {total_latency_ms} ms", flush=True)
        print(f"     * Active WS Clients   : {len(connected_clients)} dashboard window(s) updated", flush=True)
    else:
        print(" [3] BLOCKED ACTION:", flush=True)
        print("     Security policy prevented query execution.", flush=True)

    print("=" * 78 + "\n", flush=True)


async def broadcast_stats_update(stats_data: Dict[str, Any], origin_client: Any = None) -> None:
    """Broadcast updated live stats to all connected dashboard/chat clients."""
    if not connected_clients:
        return

    payload = json.dumps({
        "type": "stats_broadcast",
        "stats": stats_data,
        "timestamp": time.time(),
        "active_connections": len(connected_clients),
    })
    tasks = []
    for client in list(connected_clients):
        try:
            tasks.append(client.send(payload))
        except Exception as e:
            logger.warning(f"Error preparing broadcast for client: {e}")

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def process_chat_query(websocket: Any, payload: Dict[str, Any]) -> None:
    """Run the shared AI pipeline in a worker thread while streaming step updates over WS."""
    raw_question = str(payload.get("question", "")).strip()
    if not raw_question:
        await websocket.send(json.dumps({"type": "error", "message": "Question cannot be empty."}))
        return

    history = payload.get("history", [])
    dashboard_context = payload.get("dashboard_context", {})
    loop = asyncio.get_running_loop()

    def _emit_step(step_payload: Dict[str, Any]) -> None:
        try:
            asyncio.run_coroutine_threadsafe(websocket.send(json.dumps(step_payload)), loop)
        except Exception:
            pass

    managed_externally = os.environ.get("AI_SERVICES_MANAGED_EXTERNALLY", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    result = await asyncio.to_thread(
        run_query_pipeline,
        raw_question=raw_question,
        history=history if isinstance(history, list) else [],
        dashboard_context=dashboard_context if isinstance(dashboard_context, dict) else {},
        stats_state=current_stats,
        on_step=_emit_step,
        ensure_n8n_fn=None if managed_externally else ensure_n8n_running,
        n8n_max_attempts=8,
    )

    resp_payload = result["payload"]
    print_terminal_pipeline_trace(
        question=resp_payload.get("question", raw_question),
        guard_info=resp_payload.get("guardrail", {}),
        sql=resp_payload.get("sql", ""),
        db=resp_payload.get("db", ""),
        answer=resp_payload.get("answer", ""),
        extracted_metric=resp_payload.get("extracted_metric", {}),
        total_latency_ms=float(resp_payload.get("total_latency_ms", 0.0)),
    )

    if result.get("should_broadcast"):
        await broadcast_stats_update(current_stats, origin_client=websocket)

    await websocket.send(json.dumps(resp_payload))


async def handle_client(websocket: Any) -> None:
    """Handle a single WebSocket client lifecycle."""
    connected_clients.add(websocket)
    client_ip = _extract_client_ip(websocket)
    logger.info(f"Connected: {client_ip} | Active Dashboard/Chat Windows: {len(connected_clients)}")

    try:
        await websocket.send(json.dumps({
            "type": "connection_ack",
            "status": "connected",
            "server": "SamarthX AI WebSocket Bridge",
            "port": WS_PORT,
            "stats": current_stats,
            "active_clients": len(connected_clients),
        }))
    except Exception as e:
        logger.warning(f"Failed to send connection_ack: {e}")

    try:
        async for message in websocket:
            try:
                data = json.loads(message)
            except Exception:
                data = {"type": "chat_message", "question": str(message)}

            msg_type = data.get("type", "chat_message")
            if msg_type == "ping":
                await websocket.send(json.dumps({"type": "pong", "timestamp": time.time()}))
            elif msg_type == "get_stats":
                await websocket.send(json.dumps({
                    "type": "stats_update",
                    "stats": current_stats,
                    "timestamp": time.time(),
                }))
            elif msg_type == "broadcast_stats":
                incoming_stats = data.get("stats", {})
                if isinstance(incoming_stats, dict):
                    current_stats.update(incoming_stats)
                await broadcast_stats_update(current_stats, origin_client=websocket)
            elif msg_type in ("chat_message", "chat_query"):
                await process_chat_query(websocket, data)
            else:
                logger.info(f"Received custom message: {msg_type}")
    except (
        websockets.exceptions.ConnectionClosed,
        websockets.exceptions.ConnectionClosedOK,
        websockets.exceptions.ConnectionClosedError,
    ):
        pass
    except Exception as e:
        logger.error(f"WebSocket client communication error: {e}")
    finally:
        connected_clients.discard(websocket)
        logger.info(f"Disconnected: {client_ip} | Active Windows: {len(connected_clients)}")


async def main() -> None:
    print("\n" + "=" * 78, flush=True)
    print(" ╔══════════════════════════════════════════════════════════════════════════╗", flush=True)
    print(f" ║   🚀 SAMARTHX DATA INTEGRATION BRIDGE ACTIVE ON ws://{WS_HOST}:{WS_PORT}        ║", flush=True)
    print(" ║   • Department Query Engine      : Relational Data Pipeline Active       ║", flush=True)
    print(" ║   • Superset Dashboard Binding   : Live KPI Card Sync Active             ║", flush=True)
    print(" ╚══════════════════════════════════════════════════════════════════════════╝", flush=True)
    print("=" * 78 + "\n", flush=True)

    if ws_serve is None:
        raise RuntimeError("websockets.serve is not available. Please ensure websockets is installed.")

    bind_hosts = [None, "0.0.0.0", "127.0.0.1"]
    server = None
    for h in bind_hosts:
        try:
            server = await ws_serve(
                handle_client,
                h,
                WS_PORT,
                ping_interval=20,
                ping_timeout=20,
                max_size=10 * 1024 * 1024,
            )
            logger.info(f"WebSocket server listening on {h or 'all interfaces (dual-stack)'}:{WS_PORT}")
            break
        except Exception as e:
            logger.warning(f"Could not bind WebSocket server to {h}:{WS_PORT}: {e}")

    if server is None:
        raise RuntimeError(f"Failed to bind WebSocket server on port {WS_PORT}")

    managed_externally = os.environ.get("AI_SERVICES_MANAGED_EXTERNALLY", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if ensure_n8n_running and not managed_externally:
        asyncio.create_task(asyncio.to_thread(ensure_n8n_running, 30.0))

    # Load the local SQL model and cache its schema prompt in the background so the first
    # real question that needs SQL does not pay the 30s+ cold start.
    if os.environ.get("SQL_BACKEND", "n8n").strip().lower() in ("local", "n8n"):
        try:
            from ai_integration import query_pipeline as _qp  # type: ignore
        except ImportError:
            import query_pipeline as _qp  # type: ignore

        def _warm() -> None:
            try:
                ctx = _qp._build_n8n_schema_payload({})
                secs = _qp.local_sql.warm_up(ctx, _qp.coverage_label())
                logger.info(f"Local SQL model warm ({_qp.local_sql.MODEL}, {secs}s)")
            except Exception as e:
                logger.warning(f"Local SQL warm-up skipped: {e}")

        asyncio.create_task(asyncio.to_thread(_warm))

    await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("WebSocket server stopped by user.")
