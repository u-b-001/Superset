# SamarthX AI Chat Integration

Ask questions about the SamarthX dashboards in plain English and get answers that are **exact, checked and
never guessed**. Chart questions are answered from the dashboard's own charts. Everything else is turned into SQL
by a **local model (Ollama)**, run through an **n8n workflow**, checked again in Python, and phrased from the rows
the database returned. No hosted LLM and no API key are needed, so there are no rate limits.

---

## How a question is answered

```
Chat widget (Superset)  --WebSocket-->  websocket_server.py
        |
1. Follow-up resolver     context_resolver.py   "and females?" -> a full question
2. Guardrail              guardrails.py
     a. security patterns (SQL injection, jailbreak, tampering, PII)
     b. data grounding    (a place/name that exists in no record is refused)
     c. question intent   question_intent.py   rows? numeric limit? negation? field exists?
     d. schema grounding  (a concept that is in no column, chart or value is refused)
     e. local model       gemma2:2b via Ollama (greeting / off-topic / data question)
3. Chart agents           dynamic_router.py + agents/   (instant, equals the dashboard)
     timeline, filter, breakdown, ranking, compare, staff, school, catalog
4. SQL path (only if no chart can apply the question)    query_pipeline.py
     n8n workflow -> local model writes SQL -> validated -> Postgres -> answer from rows
     (fallback: the same steps run directly from Python in local_sql.py)
5. Python re-checks the SQL against the question, then the widget shows answer + SQL + KPI sync
```

What the assistant will **not** do: answer a list/"who" question with a total, drop a numeric limit ("under 18")
or a negation ("not male"), answer about a field the data does not have (age, salary), or present an unverified
number. In those cases it says what it cannot do and, where possible, suggests a question it can answer.

---

## Files in this folder

| File | Purpose |
|------|---------|
| `websocket_server.py` | Real-time bridge to the widget; warms the local SQL model at startup |
| `query_pipeline.py` | The single pipeline used by WebSocket and the `/api/ai-chat` HTTP fallback |
| `guardrails.py`, `term_check.py`, `schema_grounding.py` | Input guardrail layers |
| `question_intent.py` | Question type, numeric limits, negations; checks the SQL against them |
| `context_resolver.py` | Resolves follow-up questions from chat history |
| `dynamic_router.py`, `agents/` | Chart agents (timeline, filter, breakdown, ranking, staff, school, catalog) |
| `compare_engine.py`, `chart_engine.py`, `dynamic_catalog.py` | Comparisons, chart SQL, live Superset catalog |
| `local_sql.py` | Local text-to-SQL: prompt, exactness rules, retries, read-only execution |
| `n8n_workflow.json` | The n8n workflow (local model). Built from `n8n_nodes/` |
| `n8n_nodes/*.js`, `build_n8n_workflow.py` | Source of the workflow's code nodes and the builder |
| `n8n_workflow_groq.json` | Previous Groq-based workflow, kept for reference |
| `n8n_workflow_guide.md` | How to import, configure and test the workflow |
| `schema_prompt.md` | Data quirks and how the SQL prompt is generated |
| `service_manager.py` | Starts and watches n8n and the WebSocket server |
| `chat_widget.html` | Chat UI embedded in Superset |
| `test_*.py` | Test suites (see Testing) |

---

## Setup order

1. **Install Ollama** and pull the models:
   ```bash
   ollama pull gemma2:2b            # guardrail
   ollama pull qwen2.5-coder:7b     # text-to-SQL
   ```
2. **Start n8n** (`n8n start`, http://localhost:5678) and **import** `n8n_workflow.json`. Create the two Postgres
   credentials (`SamarthX Data DB`, `SamarthX Org DB`) and set the workflow **Active**. See `n8n_workflow_guide.md`.
3. **Configure `.env`** (all optional, defaults shown):

   | Variable | Default | Meaning |
   |---|---|---|
   | `SQL_BACKEND` | `n8n` | `n8n` = n8n first, direct local model as fallback; `local` = direct first; `n8n_only` |
   | `LOCAL_SQL_MODEL` | `qwen2.5-coder:7b` | Model that writes SQL |
   | `LOCAL_SQL_TIMEOUT` | `180` | Seconds per model call (CPU-only machines are slow) |
   | `LOCAL_SQL_MAX_ROWS` | `25` | Rows shown for a list answer |
   | `OLLAMA_URL` | `http://127.0.0.1:11434` | Ollama address |
   | `N8N_WEBHOOK_URL` | `http://127.0.0.1:5678/webhook/ai-chat` | Workflow address |
   | `SLM_GUARDRAIL_MODEL` | `gemma2:2b` | Guardrail model |
   | `GUARDRAIL_FAIL_MODE` | `hybrid` | `hybrid` degrades to catalog rules if Ollama is down; `strict` blocks |
   | `ENABLE_SLM_GUARDRAIL` | `true` | Turn the model layer off (catalog rules still apply) |

4. **Start everything**: `python run_superset.py` (starts n8n and the WebSocket server, warms the SQL model).
5. **Test** the webhook:
   ```bash
   curl -X POST http://localhost:5678/webhook/ai-chat -H "Content-Type: application/json" \
     -d '{"question":"How many employees are not male?","sql_prompt":"...","rules":{}}'
   ```
   Normally you test through the chat widget, since Python supplies the prompt and rules.

---

## Safety summary

1. **Structural security patterns** block injection, jailbreaks, tampering and PII/credential requests in <1 ms.
2. **Data grounding** refuses places/names that exist in no record; **schema grounding** refuses unknown concepts.
3. **Question intent** refuses numeric limits on fields that do not exist and keeps list/limit/negation questions
   away from charts.
4. **SQL is checked three times**: in the n8n `Prepare SQL` node, in `validate_generated_sql`, and against the
   question (`verify_sql_matches_intent`). Sensitive columns are blocked everywhere.
5. **Read-only everywhere**: n8n uses the read-only Postgres credentials; Python runs read-only transactions
   with a 20 s statement timeout.
6. **Answers come from rows**: the reply is written by code from the returned rows, not by a language model.
7. **Privacy**: question, schema and results stay on your machine. Nothing is sent to an external LLM.

---

## Performance notes

On a CPU-only machine the local models are slow: about 8 tokens/s for prompt reading and 3 tokens/s for writing.
The SQL prompt is kept short and identical between calls so Ollama reuses its cache, and the model is warmed at
server start. Expect an instant answer for chart questions and roughly 20-60 s for questions that need SQL.
A GPU or a smaller/faster model improves this directly.

---

## Testing

```bash
python -m unittest ai_integration.test_question_intent ai_integration.test_local_sql \
                   ai_integration.test_n8n_nodes ai_integration.test_production_fixes
python ai_integration/test_router.py          # routing and date parsing (3 known failures, see docs ch. 13)
```

`test_n8n_nodes` runs the workflow's real JavaScript with Node and checks it matches the Python rules.

---

## Production deployment

See `DEPLOYMENT_GUIDE.md`. In short: install Ollama and both models on the server, import `n8n_workflow.json`,
activate it, and keep `OLLAMA_URL` reachable from n8n (use `host.docker.internal` if n8n runs in Docker).
