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
    R -->|no chart can answer| N[n8n 5678]
    N -->|writes SQL| O
    N -->|read-only SQL| D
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
| n8n | 5678 | Text-to-SQL workflow (local model, validation, execution, formatting) | `ai_integration/n8n_workflow.json` |
| Ollama | 11434 | Guardrail model (`gemma2:2b`) and SQL model (`qwen2.5-coder:7b`) | `guardrails.py`, `local_sql.py` |
| Metadata database | 5432 (local) | Superset dashboards, charts, users | `DATABASE_URI` |
| Data databases | 5432 on 172.16.0.119 | Education records, read-only user | `ai_integration/chart_engine.py` |

## 2.3 How a question is answered

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as WebSocket server
    participant G as Guardrail
    participant A as Agent router
    participant N as n8n
    participant O as Ollama
    B->>W: chat_query (question, history, dashboard context)
    W->>G: evaluate question
    alt Blocked
        W-->>B: chat_response (guardrail_blocked)
    else Allowed
        W->>A: resolve_query
        alt An agent returns a figure
            A-->>W: answer, SQL, chart id
        else No chart can apply the question
            W->>N: POST /webhook/ai-chat (prompt, rules)
            N->>O: write SQL
            N-->>W: answer from rows, SQL
            W->>W: verify SQL against the question
        end
        W-->>B: stats_broadcast (all open windows)
        W-->>B: chat_response
    end
```

1. The assistant sends the question with recent messages and the current dashboard.
2. The follow-up resolver completes the question; the guardrail applies security patterns, data and schema grounding, the question-intent check, then asks the local model.
3. Plain questions go to the agents, which rank the question; the first that can apply every filter answers from the charts.
4. Questions with a numeric limit, a negation, a list request or a value no chart uses, and questions no agent can answer, go to the n8n workflow. The local model writes SQL, n8n makes it exact and runs it read-only, and the reply is written from the rows.
5. Python verifies that the SQL matches the question (numbers, direction, negation). If not, it retries, then declines to answer.
6. The result is broadcast to all open windows and returned to the user.

**Role of the WebSocket.** The WebSocket is a permanent two-way connection between the browser and the assistant. It carries the question, reports progress, returns the answer and pushes chart updates to every open window. Superset's own charts still load over HTTP. See [Chapter 10](chapter-10-real-time-services.md).

**HTTP fallback.** When the WebSocket is unavailable, the browser posts to `/api/ai-chat`. It runs the same shared pipeline (`query_pipeline.py`), so answers are identical, but it has no step-by-step progress and no live chart sync.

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
│   ├── query_pipeline.py            Shared pipeline (WebSocket and HTTP)
│   ├── question_intent.py           Question type, numeric limits, negations
│   ├── context_resolver.py          Follow-up questions
│   ├── schema_grounding.py, term_check.py  Guardrail grounding layers
│   ├── local_sql.py                 Local text-to-SQL, retries, read-only execution
│   ├── dynamic_router.py            Agent supervisor
│   ├── agents/                      Timeline, filter, breakdown, ranking, staff, school, catalog agents
│   ├── chart_engine.py              Staff and school queries
│   ├── dynamic_catalog.py           Live catalog of Superset charts
│   ├── guardrails.py                Input guardrail
│   ├── service_manager.py           Service control and watchdog
│   ├── n8n_workflow.json            Importable workflow (built from n8n_nodes/)
│   ├── n8n_nodes/, build_n8n_workflow.py  Source of the workflow's code nodes
│   ├── chat_widget.html             Assistant interface (reference copy)
│   └── test_*.py                    Test suites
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
| Language models (all local, via Ollama) | `qwen2.5-coder:7b` (SQL), `gemma2:2b` (guardrail) | Configurable |
