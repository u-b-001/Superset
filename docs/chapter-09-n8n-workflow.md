# Chapter 9: n8n Text-to-SQL Workflow

[Previous: Guardrails and Security](chapter-08-guardrails-and-security.md) | [Index](00-index.md) | [Next: Real-Time Services](chapter-10-real-time-services.md)

The workflow **SamarthX AI Chat - Text to SQL** answers questions that no agent can handle. It is stored in `ai_integration/n8n_workflow.json`. This chapter describes that file. The workflow running in a given n8n instance may have been edited since.

## 9.1 Flow

```mermaid
flowchart LR
    A[Webhook] --> B[Build Prompt] --> C[Groq Generate SQL] --> D[Validate and Route]
    D --> E{Is School Query}
    E -->|yes| F[Query Org DB]
    E -->|no| G[Query Employee DB]
    F --> H[Groq Format Answer]
    G --> H
    H --> I[Respond]
```

## 9.2 Nodes

| Node | Function |
|---|---|
| Webhook | Accepts `POST /webhook/ai-chat` |
| Build Prompt | Combines schema, business rules, history and question |
| Groq Generate SQL | Returns a database name and one SQL query; temperature 0 |
| Validate and Route | Extracts the query, rejects unsafe SQL, adds `LIMIT 1000` where needed |
| Is School Query | Selects the database |
| Query Org DB, Query Employee DB | Run the query |
| Groq Format Answer | Writes the answer from up to 10 rows; temperature 0.2 |
| Respond | Returns `{"answer": "..."}` |

Both Groq nodes use `qwen/qwen3.8-27b` with a 30-second timeout.

## 9.3 SQL validation

- Rejects INSERT, UPDATE, DELETE, DROP, ALTER, TRUNCATE, CREATE, GRANT, REVOKE and EXECUTE.
- Requires the query to begin with SELECT.
- Keeps only the text up to the first semicolon.
- Adds `LIMIT 1000` unless the query has a limit, an aggregate or GROUP BY.

## 9.4 Setup

1. Import the workflow:

   ```powershell
   n8n import:workflow --input=ai_integration\n8n_workflow.json
   ```

2. Open `http://localhost:5678` and create two Postgres credentials:

   | Name | Database | Host | User | Port |
   |---|---|---|---|---|
   | `SamarthX Data DB` | `employee_db` | 172.16.0.119 | `dashboard_read_only_user` | 5432 |
   | `SamarthX Org DB` | `org_db` | 172.16.0.119 | `dashboard_read_only_user` | 5432 |

3. Select the credentials in the two query nodes.
4. Enter the Groq API key in the Authorization header of both Groq nodes. The exported file contains a placeholder.
5. Save and activate the workflow.

## 9.5 Test

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:5678/webhook/ai-chat `
  -ContentType "application/json" -Body '{"question": "How many teachers are in Goa?"}'
```

The response contains an `answer` field. Do not commit an exported workflow that contains a real API key.
