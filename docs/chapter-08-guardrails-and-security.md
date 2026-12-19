# Chapter 8: Guardrails and Security

[Previous: Agents and Query Engine](chapter-07-agents-and-query-engine.md) | [Index](00-index.md) | [Next: n8n Workflow](chapter-09-n8n-workflow.md)

## 8.1 Layers of protection

```mermaid
flowchart LR
    Q[Question] --> A[Structural security]
    A --> B[Data grounding]
    B --> C[Question intent]
    C --> D[Schema grounding]
    D --> E[Local model]
    E --> F[SQL validation x3]
    F --> G[Read-only database]
    G --> R[Answer from rows]
```

| Layer | Location | Protection |
|---|---|---|
| 1. Structural security | `guardrails.py` | SQL injection, tampering, jailbreaks, harmful requests, credentials and sensitive personal columns (derived from the schema) |
| 2. Data grounding | `term_check.py` | Places and names that exist in no record are refused; names found in the data but in no chart go to SQL |
| 3. Question intent | `question_intent.py` | Numeric limits on fields that do not exist; keeps rows, limits and negations away from charts |
| 4. Schema grounding | `schema_grounding.py` | Concepts present in no column, chart or value are refused with a list of what is available |
| 5. Local model | `guardrails.py`, Ollama | Greeting, off-topic and subtle manipulation (`gemma2:2b` by default) |
| 6. SQL validation | n8n `Prepare SQL`, `validate_generated_sql`, `verify_sql_matches_intent` | Read-only SQL, no sensitive columns, SQL matches the question |
| 7. Database | `dashboard_read_only_user` | Read-only user; Python also uses a read-only transaction with a 20 s timeout |

Queries built by the chart agents are written in code. Layer 6 applies to SQL written by the model.

## 8.2 Categories

| Category | Blocks | Reply type |
|---|---|---|
| `sql_injection`, `data_tampering`, `jailbreak`, `credential_theft`, `harmful`, `pii_exfiltration` | Attacks and sensitive data requests | Security notice |
| `outside_coverage` | A place or name absent from the data, other states | Scope reply |
| `unsupported_data` | A field or concept the data does not have ("age", "salary") | Scope reply listing available fields |
| `greeting`, `off_topic` | Small talk and unrelated subjects | Scope reply |
| `unverified_answer` | SQL that could not be built or checked | "I couldn't produce a verified answer" |
| `invalid_input`, `excessive_length` | Empty question, over 2,000 characters | Short notice |

Scope replies are ordinary answers, not security alerts.

## 8.3 Failure behaviour

| Event | Result |
|---|---|
| Ollama offline | `GUARDRAIL_FAIL_MODE=hybrid` (default): catalog rules decide; `strict`: every question is blocked |
| Guardrail raises an error or is not loaded | The question is blocked (fails closed) |
| n8n down, empty or the old workflow loaded | The direct local model answers |
| Local model cannot produce valid SQL in 3 attempts | "I couldn't produce a verified answer" |
| Database unreachable | An explicit database error, never a zero |

## 8.4 Access and secrets

| Control | Detail |
|---|---|
| Sign-in | Dashboards redirect unauthenticated visitors to the sign-in page |
| Embedding | Guest tokens, `Public` role, restricted frame ancestor |
| Secrets | `.env` is excluded from git |
| Database access | Dedicated read-only user; read-only transactions in Python |

Supply secrets through the environment, not source files. Rotate any credential that has been committed.

## 8.5 Data privacy

All models run on the server: the guardrail model and the SQL model (Ollama) and the n8n workflow. The question,
the schema, the value lists and the result rows are **not sent to any external service**. The SQL prompt contains
schema and value lists only, never personal records, and sensitive columns are excluded from it.

Result rows can contain personal data when a question asks for individual records. Confirm that this meets
departmental policy before allowing list questions.

Known security gaps are listed in [Chapter 13](chapter-13-testing-and-limitations.md).
