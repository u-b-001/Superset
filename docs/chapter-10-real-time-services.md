# Chapter 10: Real-Time Services

[Previous: n8n Workflow](chapter-09-n8n-workflow.md) | [Index](00-index.md) | [Next: Production Deployment](chapter-11-deployment.md)

## 10.1 Role of the WebSocket

The WebSocket is the live link between the dashboard in the browser and the assistant on the server. The browser opens one connection per page to port 5001 and keeps it open, so either side can send a message at any time. It is a separate service from Superset and does not carry Superset's own chart data, which is loaded over HTTP.

| Role | What the WebSocket does |
|---|---|
| Transport | Carries questions to the server and answers back |
| Context | Sends the open dashboard and its visible charts with each question, so the agents can favour them |
| Orchestration | The server behind it runs the guardrail, then the agents, then the SQL path (n8n) if needed |
| Progress | Reports each processing step as it happens |
| Chart sync | Sends the answer's chart and values, which the browser uses to highlight and update cards |
| Broadcast | Pushes the latest result to every connected window, including those that did not ask |
| Service recovery | Starts n8n if it is offline and tells the user that it is warming up |

The language model and databases are never reached by the browser directly. The WebSocket server calls n8n over HTTP and the databases through the agents.

### Why a WebSocket is used

| Need | WebSocket | HTTP fallback (`/api/ai-chat`) |
|---|---|---|
| Step-by-step progress | Yes | No, one response at the end |
| Specialist agents | Yes | Yes, same pipeline |
| Chart sync in the asking window | Yes | No, the response carries no statistics |
| Updates to other windows | Yes | No |
| Connection | Stays open | One request per question |

## 10.2 Connection lifecycle

```mermaid
stateDiagram-v2
    [*] --> Connecting: page opens
    Connecting --> Connected: connection_ack
    Connecting --> Offline: error
    Connected --> Offline: connection closed
    Offline --> Connecting: automatic retry or status badge selected
```

| Stage | Behaviour |
|---|---|
| Address | `ws://<dashboard host>:5001`. On localhost, retries alternate between `127.0.0.1` and `localhost` |
| Opening | The server sends `connection_ack` with the current statistics, and the browser applies them to the dashboard |
| Sign-in page | The panel is hidden, but the 4-second check still opens a connection and receives the current statistics |
| Keep-alive | The browser sends `ping` every 4 seconds. The server also checks each connection every 20 seconds |
| Reconnecting | Retries start after 1 second and lengthen to at most 5. The 4-second check, regaining focus or coming back online also triggers a retry |
| Status | The panel header shows "Connected" or "WS: Offline". Selecting it reconnects |
| Closing | The server removes the window from its broadcast list |

A question asked while the connection is offline goes over HTTP. A question already in progress when the connection drops is not resent, and the Search button stays disabled. Press Enter to ask again, or reload the page.

## 10.3 A question over the WebSocket

```mermaid
sequenceDiagram
    participant B as Asking window
    participant W as WebSocket server
    participant O as Other windows
    B->>W: chat_query
    W-->>B: step: guardrail_check
    alt Blocked
        W-->>B: chat_response (guardrail_blocked)
    else Allowed
        W-->>B: step: guardrail_passed
        W-->>B: step: generating_sql
        opt No agent answered
            W-->>B: step: executing_query
            W-->>B: step: warming_up or retrying, if n8n is unavailable
        end
        W-->>B: stats_broadcast
        W-->>O: stats_broadcast
        W-->>B: chat_response
    end
```

| Stage | Meaning |
|---|---|
| `guardrail_check` | The question is being screened |
| `guardrail_passed` | The question is allowed |
| `generating_sql` | The agents are looking for a matching chart |
| `executing_query` | The question was passed to n8n |
| `warming_up` | n8n is being started |
| `retrying` | A connection to n8n failed and is being retried |

Each connection processes one question at a time. Blocked questions and failed queries are not broadcast.

## 10.4 Message reference

`ai_integration/websocket_server.py` implements the server. Messages are JSON, up to 10 MB.

### Client messages

| Type | Purpose |
|---|---|
| `chat_query`, `chat_message` | Ask a question, with `history` and `dashboard_context` |
| `get_stats` | Request current statistics |
| `broadcast_stats` | Update statistics for all clients |
| `ping` | Connection check |

### Server messages

| Type | Purpose |
|---|---|
| `connection_ack` | Connected; includes current statistics |
| `step` | Progress of the current question |
| `chat_response` | Final or blocked answer |
| `stats_broadcast` | Update sent to all windows |
| `stats_update` | Reply to `get_stats` |
| `pong`, `error` | Connection reply; error |

### Example

```json
{
  "type": "chat_query",
  "question": "How many aided schools?",
  "history": [],
  "dashboard_context": { "dashboard_id": 2 }
}
```

The browser currently sends only `chat_query` and `ping`. The server also accepts plain text as a question.

### n8n retries

If n8n is unreachable, the server starts it and makes up to eight attempts, 2.5 seconds apart. If the request still fails, the server attempts a chart-aligned answer before reporting the failure.

## 10.5 HTTP endpoint

| Method | `/api/ai-chat` |
|---|---|
| `GET` | Health status |
| `POST` | The shared pipeline: guardrail, agents, then SQL path |
| `OPTIONS` | CORS preflight |

## 10.6 Service manager

```powershell
python -m ai_integration.service_manager <command>
```

| Command | Action |
|---|---|
| `status` | Shows service state |
| `start` | Starts missing services |
| `stop` | Stops both services |
| `restart` | Restarts both services |
| `watchdog` | Starts services and monitors them until interrupted |

The watchdog checks both services every five seconds and restarts one that does not respond. It is a thread inside the process that started it, so it stops when that process ends. Use `run_superset.py` or the `watchdog` command for continuous monitoring.

> **Caution:** A forced restart terminates whatever process is using the service's port.

## 10.7 Launchers

| Script | Use |
|---|---|
| `start_dev.ps1` | Services and Superset |
| `start_background_services.ps1` | Services only |
| `start_background_services.vbs` | Services only, with no window |
| `start_n8n.ps1`, `start_n8n.bat` | n8n only |
| `open_query_terminal.ps1`, `.bat` | Moves the WebSocket server to a visible window with a live trace |

## 10.8 Logs

| File | Contents |
|---|---|
| `logs/websocket_server.log` | Questions, SQL, answers and routing |
| `logs/n8n.log` | n8n output |

Logs contain user questions and are excluded from git.
