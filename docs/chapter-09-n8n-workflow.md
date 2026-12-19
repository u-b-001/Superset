# Chapter 9: n8n Text-to-SQL Workflow

[Previous: Guardrails and Security](chapter-08-guardrails-and-security.md) | [Index](00-index.md) | [Next: Real-Time Services](chapter-10-real-time-services.md)

The workflow **SamarthX AI Chat - Text to SQL (local model)** answers questions that no chart can apply: negations,
numeric limits, lists and values no chart uses. It is stored in `ai_integration/n8n_workflow.json` and is generated from
the code nodes in `ai_integration/n8n_nodes/` by `build_n8n_workflow.py`. It uses the **local Ollama model**, so
there is no API key and no rate limit. The earlier Groq version is kept as `n8n_workflow_groq.json`.

## 9.1 Flow

```mermaid
flowchart LR
    A[Webhook] --> B[Build Prompt] --> C[Ollama Generate SQL] --> D[Prepare SQL] --> K{SQL OK?}
    K -->|no| X[Respond Failed]
    K -->|yes| E{Is School Query}
    E -->|org_db| F[Query Org DB]
    E -->|otherwise| G[Query Employee DB]
    F --> H[Format Answer]
    G --> H
    H --> I[Respond]
```

## 9.2 Nodes

| Node | Function |
|---|---|
| Webhook | Accepts `POST /webhook/ai-chat` with `question`, `history`, `intent`, `sql_prompt`, `rules`, `model` |
| Build Prompt | Uses the prompt Python sends; builds a generic one from `schema_context` if none is sent |
| Ollama Generate SQL | `POST /api/generate` on the local model, temperature 0, 600 s timeout |
| Prepare SQL | Parses the reply and makes the SQL exact and safe (section 9.3) |
| SQL OK? | Sends invalid SQL to Respond Failed |
| Is School Query | Chooses the database |
| Query Org DB, Query Employee DB | Run the SQL with read-only credentials; Always Output Data is on |
| Format Answer | Writes the answer from the rows with plain code, no language model |
| Respond, Respond Failed | Return `{answer, sql, db, rows}` or `{failed, sql}` / `{out_of_scope, answer}` |

## 9.3 What "Prepare SQL" enforces

1. Text comparisons are case/space-insensitive (the data holds `mAlE`, `Male`, `MALE`).
2. Every literal must be a real value of that column. An invented value is returned as an error with the valid values,
   and Python retries the model with that feedback.
3. Short table names become the real source, wrapped in the filters the charts use (deleted rows, archived rows, test schools).
4. One statement, `SELECT`/`WITH` only, forbidden keywords and comments rejected, sensitive columns blocked,
   `LIMIT 100` added to non-aggregate queries.

`local_sql.py` implements the same rules in Python for the fallback path, and `test_n8n_nodes.py` checks both give identical SQL.

## 9.4 How Python uses it

`SQL_BACKEND` in `.env` selects the route.

| Value | Behaviour |
|---|---|
| `n8n` (default) | The workflow first. If n8n is down, empty or the old workflow is loaded, the direct local path answers |
| `local` | Direct local path first, n8n as the fallback |
| `n8n_only` | n8n only |

For each attempt (maximum 3) Python sends the prompt and rules, then checks the result: valid read-only SQL that
contains the question's numbers, direction and negation, and for a list question more than a bare total. On a miss it
retries with the error as feedback; after 3 misses the user is told the answer could not be verified.

## 9.5 Setup

1. Install Ollama and `ollama pull qwen2.5-coder:7b`.
2. Import the workflow (replace any existing workflow of the same name):

   ```powershell
   n8n import:workflow --input=ai_integration\n8n_workflow.json
   ```

3. Create two Postgres credentials and select them in the query nodes:

   | Name | Database | Host | User | Port |
   |---|---|---|---|---|
   | `SamarthX Data DB` | `employee_db` | 172.16.0.119 | `dashboard_read_only_user` | 5432 |
   | `SamarthX Org DB` | `org_db` | 172.16.0.119 | `dashboard_read_only_user` | 5432 |

4. If n8n runs in Docker, set the Ollama node URL to `http://host.docker.internal:11434/api/generate`.
5. Activate the workflow.

## 9.6 Editing

Edit `ai_integration/n8n_nodes/*.js`, run `python ai_integration\build_n8n_workflow.py`, and re-import.
Do not edit the JSON by hand. `python -m unittest ai_integration.test_n8n_nodes` runs the code nodes with Node.

## 9.7 Performance

On a CPU-only machine the 7B model reads about 8 tokens/s and writes about 3 tokens/s, so a question that needs SQL
takes roughly 20-60 s once the model is warm and the first one after a restart can take a minute or two. The prompt is kept
short and identical between calls so Ollama reuses its cache, and the WebSocket server warms the model at startup.
A GPU or a faster model improves this directly. Chart answers are instant.
