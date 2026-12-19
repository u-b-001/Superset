# n8n Workflow Guide: Text-to-SQL with a Local Model

The workflow **SamarthX AI Chat - Text to SQL (local model)** in `n8n_workflow.json` answers the questions that
the dashboard charts cannot apply (negations, numeric limits, lists, values no chart uses). It uses the local
**Ollama** model, so no API key is needed and there are no rate limits.

The previous Groq-based version is kept as `n8n_workflow_groq.json`.

---

## Prerequisites

- [ ] n8n running on port 5678
- [ ] Ollama running (`http://127.0.0.1:11434`) with `qwen2.5-coder:7b` pulled
- [ ] Read-only PostgreSQL access to the data server (172.16.0.119) over the VPN
- [ ] Node.js (needed by n8n, and by `test_n8n_nodes.py`)

---

## Flow

```
Webhook -> Build Prompt -> Ollama Generate SQL -> Prepare SQL -> SQL OK?
                                                                   |-- yes -> Is School Query -> Query Org DB / Query Employee DB
                                                                   |                                  -> Format Answer -> Respond
                                                                   |-- no  -> Respond Failed
```

| Node | What it does |
|---|---|
| **Webhook** | `POST /webhook/ai-chat`. Receives `question`, `history`, `intent`, and from Python the ready `sql_prompt`, the `rules` and the `model` |
| **Build Prompt** | Uses the prompt Python sent (short and identical between calls so Ollama can reuse its cache). Without one, builds a generic prompt from `schema_context` |
| **Ollama Generate SQL** | `POST http://127.0.0.1:11434/api/generate`, temperature 0, 600 s timeout, model kept loaded 30 min |
| **Prepare SQL** | Parses the reply (`DATABASE:` line, SQL, or `OUT_OF_SCOPE:`), then see below |
| **SQL OK?** | Valid SQL continues; anything else goes to **Respond Failed** |
| **Is School Query** | Routes `org_db` to the school database, everything else to the employee database |
| **Query Org DB / Query Employee DB** | Run the SQL with the read-only credentials. `Always Output Data` is on so a 0-row result still reaches the next node |
| **Format Answer** | Plain code (no language model) that writes the answer from the rows: one number, a breakdown, or up to 25 rows |
| **Respond** | Returns `{answer, sql, db, rows}` |
| **Respond Failed** | Returns `{failed, sql}` or `{out_of_scope, answer}` |

### What "Prepare SQL" does

1. Text comparisons become case/space-insensitive (`gender <> 'male'` becomes `UPPER(TRIM(CAST(gender AS TEXT))) <> 'MALE'`),
   because the data contains `mAlE`, `Male`, `MALE`.
2. Every literal must be a real value of that column. An invented one ("State Govt School") is returned as an error
   listing the valid values, and Python retries the model with that feedback (up to 3 attempts).
3. The short table names the model uses (`employees`, `schools`) are replaced by the real source, wrapped in the
   row-hygiene filters the charts use (deleted rows, archived rows, test schools).
4. Safety: one statement, `SELECT`/`WITH` only, forbidden keywords and comments rejected, sensitive columns blocked,
   `LIMIT 100` added to non-aggregate queries.

The Python side (`local_sql.py`) implements the same rules; `test_n8n_nodes.py` verifies both give identical SQL.

---

## Setup

1. **Import** (replace the old workflow of the same name first):
   ```bash
   n8n import:workflow --input=ai_integration/n8n_workflow.json
   ```
   or use *Workflows > Import from file* in the n8n UI.
2. **Create two Postgres credentials** and select them in the two query nodes:

   | Name | Database | Host | User | Port |
   |---|---|---|---|---|
   | `SamarthX Data DB` | `employee_db` | 172.16.0.119 | `dashboard_read_only_user` | 5432 |
   | `SamarthX Org DB` | `org_db` | 172.16.0.119 | `dashboard_read_only_user` | 5432 |
3. If n8n runs in **Docker**, change the URL in *Ollama Generate SQL* to `http://host.docker.internal:11434/api/generate`.
4. **Activate** the workflow (toggle top-right).

## Changing the workflow

The code nodes live in `ai_integration/n8n_nodes/` (`build_prompt.js`, `prepare_sql.js`, `format_answer.js`).
Edit them, then regenerate and re-import:

```bash
python ai_integration/build_n8n_workflow.py
```

Do not edit the JSON by hand. `python -m unittest ai_integration.test_n8n_nodes` checks the code nodes.

---

## How Python uses the workflow

`query_pipeline.call_sql_backend` (set `SQL_BACKEND` in `.env`):

| Value | Behaviour |
|---|---|
| `n8n` (default) | n8n workflow first; if n8n is down, empty or the old workflow is loaded, the direct local path (`local_sql.py`) answers |
| `local` | Direct local path first, n8n as the fallback |
| `n8n_only` | n8n only, no fallback |

For each question Python sends the prompt and rules, receives the result, and **re-checks** it: the SQL must be
valid read-only SQL and must contain the question's numbers, direction and negation. If not, it retries with the
error as feedback, then gives up with "I couldn't produce a verified answer".

## Test

Through the chat widget, or directly (Python normally supplies `sql_prompt` and `rules`):

```bash
curl -X POST http://localhost:5678/webhook/ai-chat -H "Content-Type: application/json" \
  -d '{"question":"How many schools have Konkani as medium of instruction?",
       "sql_prompt":"...","rules":{"tables":[],"valid_values":{},"blocked":[]}}'
```

## Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| Every SQL question says "can't verify" or is slow | n8n workflow not imported or inactive, so the direct local path is used | Import and activate the new workflow |
| Empty reply from the webhook | Old Groq workflow still loaded (it ignores the new fields) | Replace it with the new `n8n_workflow.json` |
| Ollama node fails | Ollama not running or not reachable from n8n | `ollama serve`; use `host.docker.internal` in Docker |
| First question after a restart is very slow | The model is loading (30 s+) and reading the schema prompt | The server warms the model at startup; wait or pre-warm |
| "not a value of column ..." repeated | The model keeps choosing a value that does not exist | A larger model (for example `qwen2.5-coder:14b`) reduces this |
| 0-row answers never appear | `Always Output Data` is off on a Postgres node | Turn it on |
