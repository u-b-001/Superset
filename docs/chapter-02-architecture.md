# Chapter 2: System Architecture

[Previous: Introduction](chapter-01-introduction.md) | [Index](00-index.md) | [Next: Installation](chapter-03-installation.md)

## 2.1 Overview

```mermaid
flowchart TD
    U[Browser: dashboards and assistant] -->|HTTP 5000| S[Superset 6.0.0]
    U <-->|WebSocket 5001| W[WebSocket server]
    W --> G{Guardrail}
    G -->|blocked| U
    G -->|allowed| R[Agent router]
    G -.->|semantic check| O[Ollama 11434]
    R -->|chart match| D[(employee_db / org_db)]
    R -->|no match| N[n8n 5678]
    N -->|SQL and wording| L[Groq API]
    N --> D
    R -.->|chart definitions| M[(Superset metadata DB)]
    S --> M
    S --> D
    S -->|HTTP fallback| N
```

## 2.2 Components

| Component | Port | Responsibility | Source |
|---|---|---|---|
| Superset | 5000 (local), 8088 (production) | Dashboards, sign-in, `/api/ai-chat` proxy | `superset_config.py`, `run_superset.py` |
| WebSocket server | 5001 | Assistant messages, progress steps, live statistics | `ai_integration/websocket_server.py` |
| n8n | 5678 | Text-to-SQL workflow | `ai_integration/n8n_workflow.json` |
| Ollama | 11434 | Local guardrail model, `gemma2:2b` by default | `ai_integration/guardrails.py` |
| Metadata database | 5432 (local) | Superset dashboards, charts, users | `DATABASE_URI` |
| Data databases | 5432 on 172.16.0.119 | Education records, read-only user | `ai_integration/chart_engine.py` |
| Groq API | 443 | Language model used by n8n | `ai_integration/n8n_workflow.json` |

## 2.3 How a question is answered

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as WebSocket server
    participant G as Guardrail
    participant A as Agent router
    participant N as n8n
    B->>W: chat_query (question, history, dashboard context)
    W->>G: evaluate question
    alt Blocked
        W-->>B: chat_response (guardrail_blocked)
    else Allowed
        W->>A: resolve_query
        alt An agent returns a figure
            A-->>W: answer, SQL, chart id
        else No agent matches
            W->>N: POST /webhook/ai-chat
            N-->>W: answer
        end
        W-->>B: stats_broadcast (all open windows)
        W-->>B: chat_response
    end
```

1. The assistant sends the question with recent messages and the current dashboard.
2. The guardrail applies pattern rules, then asks the local model.
3. The agents rank the question. The first agent that returns a result answers it.
4. If no agent can answer, n8n generates and runs SQL.
5. The result is broadcast to all open windows and returned to the user.

**Role of the WebSocket.** The WebSocket is a permanent two-way connection between the browser and the assistant. It carries the question, reports progress, returns the answer and pushes chart updates to every open window. Superset's own charts still load over HTTP. See [Chapter 10](chapter-10-real-time-services.md).

**HTTP fallback.** When the WebSocket is unavailable, the browser posts to `/api/ai-chat`. This path runs the guardrail and n8n only. It does not use the agents.

## 2.4 Repository layout

```text
Superset/
├── superset_config.py               Superset configuration and /api/ai-chat
├── run_superset.py                  Starts services, then the Superset CLI
├── requirement.txt                  Pinned Python dependencies
├── start_dev.ps1                    Local development launcher
├── start_background_services.*      Background launchers (PowerShell, VBScript)
├── start_n8n.*                      n8n launchers
├── start_production.ps1             Gunicorn launcher
├── open_query_terminal.*            Live query trace window
├── ai_integration/
│   ├── websocket_server.py          Real-time bridge
│   ├── dynamic_router.py            Agent supervisor
│   ├── agents/                      Timeline, staff, school, catalog agents
│   ├── chart_engine.py              Staff and school queries
│   ├── dynamic_catalog.py           Live catalog of Superset charts
│   ├── guardrails.py                Input guardrail
│   ├── service_manager.py           Service control and watchdog
│   ├── n8n_workflow.json            Importable workflow
│   ├── chat_widget.html             Assistant interface (reference copy)
│   └── test_router.py               Test suite
├── custom_templates/                Templates copied into Superset
├── static/assets/                   Logo and favicon
├── scratch/                         One-off developer scripts
├── docs/                            This documentation
└── logs/                            Runtime logs (not in git)
```

## 2.5 Technology stack

| Layer | Technology | Version |
|---|---|---|
| BI platform | Apache Superset | 6.0.0 |
| Runtime | Python | 3.10 |
| Web framework | Flask | 2.3.3 |
| Production server | Gunicorn | 23.0.0 |
| Database driver | psycopg2-binary | 2.9.11 |
| Real-time | websockets | 16.1.1 |
| Encryption | cryptography | 44.0.3 |
| Workflow engine | n8n on Node.js | Not pinned |
| Language models | Groq `qwen/qwen3.8-27b`; Ollama `gemma2:2b` | Configurable |
