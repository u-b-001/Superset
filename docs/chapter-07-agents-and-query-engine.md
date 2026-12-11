# Chapter 7: Agents and Query Engine

[Previous: Using the AI Assistant](chapter-06-ai-assistant.md) | [Index](00-index.md) | [Next: Guardrails and Security](chapter-08-guardrails-and-security.md)

## 7.1 Routing

`dynamic_router.py` is the supervisor. Each agent scores the question from 0 to 1. Agents are tried from the highest score down, and the first that returns a result answers. Agents that score 0 are still tried last.

| Agent | Score when matched | Handles | Database |
|---|---|---|---|
| Timeline | 0.9 | Dates, ranges and trends on any time-series chart | The chart's own |
| Staff | 0.7 | Gender, category, appointment, experience, designation | `employee_db` |
| School | 0.6 | School type, management, level and totals | `org_db` |
| Catalog | 0.1 | Any other Superset chart | The chart's own |

If no agent returns a figure, the question goes to the [n8n workflow](chapter-09-n8n-workflow.md).

## 7.2 Timeline agent

The agent contains no chart-specific rules. For each question it:

1. Lists every time-series chart in the catalog.
2. Selects the best match on chart, metric and dataset names, favouring the dashboard in view.
3. Rebuilds the chart's query from its filters, metric, time grain and rolling window.
4. Adds filters for dataset values named in the question, such as "aided".
5. Runs the query on the chart's database.

Questions that name a specific school, person or place it cannot filter on are left to the other agents and n8n.

## 7.3 Date parsing

`agents/date_parser.py` resolves a phrase to one of three modes.

| Mode | Meaning | Examples |
|---|---|---|
| `day` | One calendar day | 5th April 2025; 27/10/2025; yesterday |
| `range` | Start to end | in May 2025; last month; from April to June 2025 |
| `until` | Everything before a date | before 1 June 2025; by Oct 27 2025 |

When the year is missing, the most recent matching date is used. A weekday, if given, is honoured: as of November 2026, "Saturday April 5" resolves to 2025.

## 7.4 Staff and school routes

`chart_engine.py` contains the queries aligned with the dashboard charts.

| Route | Subject |
|---|---|
| 1 | Teacher designation |
| 2 | Experience |
| 3 | Regular and non-regular appointment |
| 4 | Social category |
| 5 | Gender |
| 6 | Teaching and non-teaching staff |
| 7 | School management, type and education level |
| 8 | Total employees |

The staff agent can use only staff routes, and the school agent only school routes.

## 7.5 Dynamic catalog

`dynamic_catalog.py` reads dashboards, charts, datasets, columns and saved metrics from the Superset metadata database.

| Cache | Duration |
|---|---|
| Chart catalog | 180 seconds |
| Query results | 60 seconds |

## 7.6 Adding an agent

1. Create a class in `ai_integration/agents/` that extends `BaseAgent`.
2. Implement `score(ctx)` and `handle(ctx)`.
3. Export it from `agents/__init__.py`.
4. Add it to `AGENTS` in `dynamic_router.py`. The order breaks ties.
5. Add routing cases to `test_router.py`.

A new chart that fits an existing agent usually needs no code. Save it on a dashboard and it is discovered at the next catalog refresh.

## 7.7 Result fields

| Field | Description |
|---|---|
| `value`, `numeric_value` | Formatted and numeric figure |
| `title`, `category` | Chart name and group |
| `auth_text` | Answer shown to the user |
| `sql`, `db` | Query and database |
| `slice_id`, `dashboard_id` | Chart to highlight, when known |
| `target_kpi`, `filter_tag` | Card and filter label |
| `matched_slices` | Values by category |
| `agent`, `routing` | Agent used and all scores |
