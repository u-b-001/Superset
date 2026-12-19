# SamarthX Dashboards: Project Documentation

SamarthX Dashboards is a customised Apache Superset 6.0.0 application for Goa State education data. It combines two branded dashboards with a natural-language assistant that answers questions about employees and schools.

| | |
|---|---|
| **Platform** | Apache Superset 6.0.0, Python 3.10 |
| **Dashboards** | Employees on SamarthX : Goa State; SamarthX School Onboarding: Goa |
| **Charts** | 16 (10 employee, 6 school) |
| **Data sources** | PostgreSQL: `employee_db` and `org_db` |
| **Assistant** | Chart-aware agents; questions no chart can apply go to an n8n workflow with a local model; every answer is verified |
| **Documentation date** | 19 December 2026 |

## Contents

### Part I: Overview

| Chapter | Title | What it covers |
|---|---|---|
| 1 | [Introduction](chapter-01-introduction.md) | Purpose, features, users, terminology |
| 2 | [System Architecture](chapter-02-architecture.md) | Components, ports, request flow, repository layout |

### Part II: Setup

| Chapter | Title | What it covers |
|---|---|---|
| 3 | [Installation and Local Setup](chapter-03-installation.md) | Prerequisites, database restore, branding, first start |
| 4 | [Configuration](chapter-04-configuration.md) | Environment variables, feature flags, branding, security settings |

### Part III: Features

| Chapter | Title | What it covers |
|---|---|---|
| 5 | [Dashboards and Charts](chapter-05-dashboards.md) | Both dashboards, every chart, data rules |
| 6 | [Using the AI Assistant](chapter-06-ai-assistant.md) | Asking questions, live chart sync, activity log |

### Part IV: How the assistant works

| Chapter | Title | What it covers |
|---|---|---|
| 7 | [Question Intent, Agents and Query Engine](chapter-07-agents-and-query-engine.md) | Follow-ups, question intent, routing, specialist agents, SQL path |
| 8 | [Guardrails and Security](chapter-08-guardrails-and-security.md) | Input checks, SQL validation, access control, privacy |
| 9 | [n8n Text-to-SQL Workflow](chapter-09-n8n-workflow.md) | Workflow nodes, local model, exactness rules, setup |
| 10 | [Real-Time Services](chapter-10-real-time-services.md) | Role of the WebSocket, connection lifecycle, messages, service manager, watchdog |

### Part V: Operations

| Chapter | Title | What it covers |
|---|---|---|
| 11 | [Production Deployment](chapter-11-deployment.md) | Linux server, Gunicorn, systemd, Nginx, backups |
| 12 | [Troubleshooting](chapter-12-troubleshooting.md) | Symptoms, causes, fixes, recovery |
| 13 | [Testing and Known Limitations](chapter-13-testing-and-limitations.md) | Test suite, open issues, documentation differences |

## Where to start

| Reader | Chapters |
|---|---|
| Dashboard user | 1, 5, 6 |
| New developer | 1 to 4, then 7 to 10 |
| System administrator | 2, 4, 11, 12 |
| Security reviewer | 2, 8, 13 |

## Conventions

- Commands are for Windows PowerShell unless marked as Linux.
- File paths are relative to the repository root.
- Secrets are never shown. Values written as `<value>` must be obtained from the project owner.
- Where older guides and the source code disagree, these chapters follow the source code. Differences are listed in [Chapter 13](chapter-13-testing-and-limitations.md).
- Screenshots are produced with a headless browser by [tools/capture_screenshots.py](tools/capture_screenshots.py).
