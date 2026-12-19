# Chapter 13: Testing and Known Limitations

[Previous: Troubleshooting](chapter-12-troubleshooting.md) | [Index](00-index.md)

## 13.1 Automated tests

```powershell
python -m unittest ai_integration.test_question_intent ai_integration.test_local_sql `
                   ai_integration.test_n8n_nodes ai_integration.test_production_fixes
python ai_integration\test_router.py          # routing and date parsing
python ai_integration\test_router.py --live   # also queries the data databases
```

| Suite | Tests | Covers |
|---|---|---|
| `test_question_intent.py` | 11 | Question type, numeric limits, negations, time windows, SQL-vs-question verification, the pipeline never answering a list with a chart total, unverified SQL being rejected |
| `test_local_sql.py` | 13 | Prompt contents, case-insensitive matching, invented-value rejection, row-hygiene filters, model-output parsing, answer text, n8n retry loop and fallbacks |
| `test_n8n_nodes.py` | 7 | Runs the workflow's real JavaScript with Node and checks it produces the same SQL and answer text as Python |
| `test_production_fixes.py` | 14 | CSP, database errors never becoming zero, pipeline payloads, HTTP and WebSocket parity, service manager, widget parity, hybrid guardrail, schema scope, n8n out-of-scope handling |
| `test_router.py` | script | Date parsing, agent routing, wording-independence, rankings, discovery of a new chart |

`test_n8n_nodes.py` needs Node.js. `test_production_fixes.py` and the pipeline tests use the live Superset catalog and
the data databases, so they need the VPN. They pin the SQL backend to n8n and mock the webhook, so the local model is not called.

**Known failures in `test_router.py`** (present before the question-intent work, confirmed by running with the intent
gate disabled): "which gender has the most teachers" (answered by `staff`, expected `ranking`), "how many female
teachers" (answered by `staff`, expected `filter`), and the "Zephyr Renewals" new-chart timeline case (answered by `catalog`).

There are no automated tests for the WebSocket server, service manager or widget behaviour in a browser.
Files in `scratch/` are one-off developer scripts.

## 13.2 Known limitations

### Accuracy and speed

| Item | Detail |
|---|---|
| Local model quality | A 7B model sometimes writes SQL that fails the checks (for example choosing a school type that does not exist). The answer is then "could not verify", never a wrong number. A larger model reduces this |
| Speed | Without a GPU, a question that needs SQL takes about 20-60 s, and the first after a restart a minute or two. Chart answers are instant |
| Test-school filter | SQL answers exclude test schools and deleted rows. The Total Employees chart only excludes deleted rows, so a SQL count of all employees can differ slightly from that chart |
| Age and similar | There is no age field (date of birth is a protected column), so age questions are declined |
| Conversation memory | Used to complete follow-ups and as a hint to the SQL model; chart agents see the completed question only |

### Security

| Item | Detail | Recommendation |
|---|---|---|
| WebSocket access | No authentication; listens on all interfaces | Authenticate, and bind to localhost behind a proxy |
| Shared broadcasts | Any client can send `broadcast_stats`; results reach all windows | Restrict to the server and separate sessions |
| Sign-in page connection | The widget connects before sign-in and receives the last question's result | Connect only after authentication |
| HTTP endpoint | Handler has no login check and allows any CORS origin | Require a session and restrict origins |
| Secrets in source | Fallback database values exist in `chart_engine.py` and `dynamic_catalog.py` | Require environment variables and rotate exposed values |
| List questions | Allowed to reach verified SQL where the data supports them, so staff names could be returned | Confirm policy, or decline all row-level requests in `question_intent.assess` |

The guardrail now **fails closed**: an error in it, or no model with `strict` mode, blocks the question.

### Functional

| Item | Detail |
|---|---|
| Production WebSocket | Not proxied; blocked over HTTPS ([section 11.5](chapter-11-deployment.md)) |
| Initial statistics | Fixed starting values, sent to each new window until queries update them |
| Shared statistics | Held in memory for all users; a restart resets them |
| Interrupted question | Not resent after a disconnect |
| Server concurrency | Agent queries run on the event loop, so a slow query delays all windows |

### Maintenance

| Item | Detail |
|---|---|
| Virtual environment | Files under `venv_310/` are tracked despite `.gitignore` |
| Widget | Kept in two identical files, which must be updated together |
| n8n version | Not pinned. After changing `n8n_nodes/*.js`, run `build_n8n_workflow.py` and re-import |
| Screenshot tool | `selenium` is not listed in `requirement.txt` |

## 13.3 Changes from earlier guides

| Subject | Earlier guides | Now |
|---|---|---|
| SQL model | Gemini 2.5 Flash, Llama 3.1 8B or Groq `qwen/qwen3.8-27b` | Local `qwen2.5-coder:7b` via Ollama; no API key |
| Workflow | 7 or 9 nodes, model wrote the answer text | 11 nodes; the answer is written by code from the returned rows |
| Question handling | Always n8n, or agents then n8n | Intent check, agents, then n8n/local SQL, always verified |
| Unanswerable questions | A nearby chart figure or "No records were found" | An explanation, or "could not verify" |
| Guardrail failure | Fails open | Fails closed |

## 13.4 Updating this documentation

1. Edit the relevant chapter, and the index if titles change.
2. Refresh the screenshots:

   ```powershell
   python docs\tools\capture_screenshots.py
   ```

3. Check that images contain no personal data or secrets.
4. Update the documentation date in the [index](00-index.md).
