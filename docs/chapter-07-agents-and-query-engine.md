# Chapter 7: Question Intent, Agents and Query Engine

[Previous: Using the AI Assistant](chapter-06-ai-assistant.md) | [Index](00-index.md) | [Next: Guardrails and Security](chapter-08-guardrails-and-security.md)

This chapter describes how a question that passed the guardrail is understood and answered.

```mermaid
flowchart TD
    Q[Question] --> F[Follow-up resolver]
    F --> I[Question intent: type, numeric limits, negations]
    I -->|row request, numeric limit or negation| S[SQL path]
    I -->|plain question| R[Agent router]
    R -->|a chart can apply every filter| C[Chart answer]
    R -->|no agent can| S
    S --> V[Python verifies the SQL against the question]
    V --> A[Answer written from rows]
```

## 7.1 Follow-up resolution

`context_resolver.py` completes elliptical follow-ups from the earlier turns and the live catalog dimensions, with no
fixed question templates. "What about secondary?" after a question about primary schools, or "only female" after
"how many regular teachers", become full questions. The guardrail checks both the original text and the completed one.

## 7.2 Question intent

`question_intent.py` reads what the question asks, independent of which words exist in the data.

| Property | Meaning | Examples |
|---|---|---|
| `kind` | count, list, breakdown, ranking, ratio, average, trend, comparison | "how many", "gender wise", "which has the most" |
| `asks_for_rows` | The user wants records, not a number | "list of employees", "who are the teachers in..." |
| `numeric` | Limits with a direction | "less than 18", "more than 10 years", "between 20 and 30", "5 or more" |
| `negations` | Words that flip a filter | "not", "except", "excluding", "other than", "without" |

Time windows such as "over the last 6 months" are **not** numeric limits; the timeline agent handles them.
"Non-regular" is a data value, not a negation.

Why it matters: every word in "list of employees under the age of 18" exists in the data, so charts used to answer it
with Total Employees. Now:

| Situation | Behaviour |
|---|---|
| Numeric limit on a measure that is not a real column ("age", "salary") | Declined by the guardrail with an explanation |
| Row request, numeric limit or negation | Charts are skipped; the SQL path answers |
| The SQL path returns SQL that misses a limit, direction or negation, or a bare total for a list | Rejected ("could not verify") |

For dates, a limit such as "more than 10 years of experience" is correctly accepted as a date comparison
(`joined on or before today minus 10 years`), so direction is not checked on date-based SQL.

## 7.3 Agent routing

`dynamic_router.py` is the supervisor. Before any agent runs it applies the intent rules above and the schema
coverage check. Agents then score the question from 0 to 1; the highest-scoring agent that returns a result answers.

| Agent | Handles | Source of truth |
|---|---|---|
| Timeline | Dates, ranges, "as of", trends on any time-series chart | The chart's own query |
| Filter | Counts for any combination of chart dimension values, in any wording | The chart(s) showing those dimensions, with their base filters |
| Breakdown | Breakdowns, bifurcations, distributions, ratios | A chart dimension |
| Ranking | Which value has the most or least records | A chart dimension |
| Compare engine | Ratios and comparisons across charts (regular vs non-regular) | Two chart queries |
| Staff, School, Catalog | Legacy routes and any other Superset chart | `chart_engine.py` / catalog |

The **filter interpreter** matches the question against the real values of every dimension the charts use. The most
specific value wins ("State Govt" over "Govt School", "Upper Primary" over "Primary"). An agent answers only if it can
apply **every** filter the question names; otherwise it declines and the question moves on, ending at the SQL path.

Questions that name a place or name found in the records but in no chart ("schools in Margao") go to SQL, because a chart
would silently ignore the filter.

## 7.4 Timeline agent and dates

The timeline agent has no chart-specific rules. It lists the time-series charts, picks the best match, rebuilds the
chart's query (filters, metric, grain, rolling window) and runs it. `agents/date_parser.py` resolves phrases to three modes:

| Mode | Meaning | Examples |
|---|---|---|
| `day` | One day | 5th April 2025; yesterday |
| `range` | Start to end | in May 2025; last 6 months; April to June 2025 |
| `until` | Everything before | before 1 June 2025; by Oct 27 2025 |

## 7.5 The SQL path

When no chart can answer, the question is answered by text-to-SQL. Chapter 9 describes the workflow in detail.

1. `query_pipeline.call_sql_backend` builds a short prompt and exactness rules from the live catalog (`local_sql.py`).
2. The **n8n workflow** (default) or the direct local path asks the local model (`qwen2.5-coder:7b`) for one SELECT.
3. The SQL is made exact: case-insensitive text matching, only values that exist, the charts' row-hygiene filters, read-only checks.
4. It runs on a read-only connection; the reply is written from the returned rows.
5. Python verifies the SQL against the question; on a mismatch it retries with the error (up to 3 attempts) and otherwise answers
   "I couldn't produce a verified answer".

## 7.6 Dynamic catalog

`dynamic_catalog.py` reads dashboards, charts, datasets, columns, metrics and low-variety column values from the Superset
metadata database and the data, so new charts and datasets need no code.

| Cache | Duration |
|---|---|
| Chart catalog | 180 seconds |
| Query results | 60 seconds |
| Column values | 10 minutes |

## 7.7 Adding an agent

1. Create a class in `ai_integration/agents/` extending `BaseAgent` with `score(ctx)` and `handle(ctx)`.
2. Export it from `agents/__init__.py`.
3. Add it to `PRIMARY_AGENTS` or `FALLBACK_AGENTS` in `dynamic_router.py` (order breaks ties).
4. Add routing cases to `test_router.py`.

A new chart that fits an existing agent needs no code: save it on a dashboard and it is discovered at the next refresh.

## 7.8 Result fields

| Field | Description |
|---|---|
| `value`, `numeric_value` | Formatted and numeric figure |
| `title`, `category`, `auth_text` | Chart name, group and the text shown |
| `sql`, `db` | Query and database |
| `slice_id`, `dashboard_id` | Chart to highlight, when known |
| `agent`, `routing` | Agent used and all scores |
| `intent` | Question type, limits and negations (blocked or unverified replies) |
