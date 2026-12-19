# Chapter 4: Configuration

[Previous: Installation](chapter-03-installation.md) | [Index](00-index.md) | [Next: Dashboards and Charts](chapter-05-dashboards.md)

Superset is configured in `superset_config.py`, which reads secrets from the environment.

## 4.1 Superset environment variables

| Variable | Purpose | Set in production |
|---|---|---|
| `SUPERSET_ENV` | `development` or `production` | Yes |
| `SUPERSET_SECRET_KEY` | Signs sessions and encrypts stored passwords | Yes |
| `GUEST_TOKEN_JWT_SECRET` | Signs guest tokens for embedding | Yes |
| `DATABASE_URI` | Metadata database connection | Yes |
| `EMBEDDED_PORTAL_ORIGIN` | Portal allowed to embed dashboards | Yes |
| `SUPERSET_CONFIG_PATH` | Path to `superset_config.py` | Yes |
| `MAPBOX_API_KEY` | Listed in `.env`; the configuration currently sets an empty key | No |

## 4.2 Assistant environment variables

| Variable | Default | Purpose |
|---|---|---|
| `EMPLOYEE_DB_HOST`, `EMPLOYEE_DB_PORT` | 172.16.0.119, 5432 | Employee database address |
| `ORG_DB_HOST`, `ORG_DB_PORT` | 172.16.0.119, 5432 | School database address |
| `DB_USER` | `dashboard_read_only_user` | Data database user |
| `DB_PASSWORD` | Set explicitly | Data database password |
| `N8N_WEBHOOK_URL` | `http://127.0.0.1:5678/webhook/ai-chat` | Workflow address |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Ollama address |
| `SLM_GUARDRAIL_MODEL` | `gemma2:2b` | Guardrail model |
| `ENABLE_SLM_GUARDRAIL` | `true` | Enables the semantic check |
| `SLM_GUARDRAIL_TIMEOUT` | `45` | Timeout in seconds |
| `GUARDRAIL_FAIL_MODE` | `hybrid` | `hybrid`: catalog rules decide if Ollama is down. `strict`: block every question |
| `GUARDRAIL_MAX_QUESTION_CHARS` | `2000` | Longest accepted question |
| `SQL_BACKEND` | `n8n` | `n8n`: workflow first, direct local model as fallback. `local`: direct first. `n8n_only` |
| `LOCAL_SQL_MODEL` | `qwen2.5-coder:7b` | Model that writes SQL |
| `LOCAL_SQL_TIMEOUT` | `180` | Seconds per model call; CPU-only servers are slow |
| `LOCAL_SQL_MAX_ROWS` | `25` | Rows shown for a list answer |
| `WS_PORT` | `5001` | WebSocket server port. The widget and service manager assume 5001 |

`WS_HOST` affects only the startup banner. The server listens on all interfaces.

## 4.3 Development and production modes

| Setting | Development | Production |
|---|---|---|
| CSRF protection | Off | On (`/api/ai-chat` exempt) |
| Session cookie | `SameSite=Lax` | `SameSite=None; Secure` |
| Talisman, HTTPS and HSTS | Off | On |
| Content Security Policy | None | Enabled, with the portal allowed as a frame ancestor |
| CORS origins | Local ports | Portal origin only |

`/api/ai-chat` sets its own CORS headers, which allow any origin in both modes.

## 4.4 Feature flags

| Flag | Value |
|---|---|
| `EMBEDDED_SUPERSET` | On |
| `DASHBOARD_NATIVE_FILTERS` | On |
| `DASHBOARD_CROSS_FILTERS` | On |
| `ENABLE_TEMPLATE_PROCESSING` | On |
| `ALERT_REPORTS` | On |
| `DYNAMIC_PLUGINS` | Off |

`ROW_LIMIT` is set to 5,000.

## 4.5 Embedding

Guest users receive the `Public` role. Guest tokens are signed with `GUEST_TOKEN_JWT_SECRET`, and production allows embedding only from `EMBEDDED_PORTAL_ORIGIN`.

## 4.6 Branding

| Element | Setting or file |
|---|---|
| Application name | `APP_NAME` = SamarthX Dashboards |
| Logo | `static/assets/samarthx_logo.png`, `APP_ICON`, `brandLogoUrl` |
| Favicon | `static/assets/SXfavicon.svg` |
| Themes | `THEME_DEFAULT` (light), `THEME_DARK` (dark) |
| Categorical palette | SamarthX eGov, 10 colours, default |
| Sequential palette | SamarthX Blue, 7 colours |
| Component styling | `OVERRIDE_CSS`: rounded charts, branded tables, tooltips and KPIs |
| Logo alignment | `custom_templates/head_custom_extra.html` |
| Logo replacement and assistant | `custom_templates/tail_js_custom_extra.html` |

![Branded navigation bar with the assistant button](images/navigation.png)

*Branded navigation bar with the assistant button*
