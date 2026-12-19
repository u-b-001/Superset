# Chapter 1: Introduction

[Index](00-index.md) | [Next: System Architecture](chapter-02-architecture.md)

## 1.1 Purpose

SamarthX Dashboards gives education officials in Goa a single place to view workforce and school-onboarding statistics. Users can read the prepared dashboards or ask a question in plain English without knowing SQL.

![SamarthX sign-in page](images/login.png)

*SamarthX sign-in page*

## 1.2 Key features

| Feature | Description | Chapter |
|---|---|---|
| Employee dashboard | 10 charts on staff numbers, gender, social category, experience and designation | [5](chapter-05-dashboards.md) |
| School dashboard | 6 charts on onboarding, school type, management and education level | [5](chapter-05-dashboards.md) |
| AI assistant | Floating panel that answers plain-English questions on any dashboard page | [6](chapter-06-ai-assistant.md) |
| Live chart sync | Highlights and annotates the chart that an answer refers to | [6](chapter-06-ai-assistant.md) |
| Activity log | Searchable record of each question and its processing steps, with JSON export | [6](chapter-06-ai-assistant.md) |
| Specialist agents | Timeline, staff, school and catalog agents aligned with the dashboard charts | [7](chapter-07-agents-and-query-engine.md) |
| Date understanding | Single days, ranges, "as of" dates, first and latest, peaks and trends | [7](chapter-07-agents-and-query-engine.md) |
| Automatic chart discovery | New Superset charts are picked up from the metadata database | [7](chapter-07-agents-and-query-engine.md) |
| Input guardrail | Pattern rules plus a local language model screen each question | [8](chapter-08-guardrails-and-security.md) |
| Text-to-SQL fallback | Questions no chart can apply go to an n8n workflow that uses a local model, with every result verified | [9](chapter-09-n8n-workflow.md) |
| Real-time link | A WebSocket carries questions, progress, answers and chart updates | [10](chapter-10-real-time-services.md) |
| Self-healing services | A watchdog restarts n8n and the WebSocket server when they stop | [10](chapter-10-real-time-services.md) |
| SamarthX branding | Logo, favicon, colour palettes and chart styling, with light and dark themes | [4](chapter-04-configuration.md) |
| Embedding | Dashboards can be embedded in the SamarthX portal | [4](chapter-04-configuration.md) |

## 1.3 Users

| User | Typical use |
|---|---|
| Department officials | Read dashboards and ask questions |
| Data administrators | Maintain charts, datasets and permissions in Superset |
| Developers | Extend agents, guardrails and the assistant interface |
| System administrators | Deploy, back up and monitor the services |

## 1.4 Terminology

| Term | Meaning |
|---|---|
| Slice | Superset's internal name for a chart |
| Dataset | A table or SQL query that charts read from |
| Metadata database | Superset's own database of dashboards, charts, users and connections |
| Data databases | `employee_db` and `org_db`, which hold the education records |
| Agent | A component that answers one group of questions |
| Guardrail | The checks applied to a question before it is processed |
| SLM | Small language model, run locally with Ollama |
| Onboarding | Registration of a school on SamarthX |
