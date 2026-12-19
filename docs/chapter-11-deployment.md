# Chapter 11: Production Deployment

[Previous: Real-Time Services](chapter-10-real-time-services.md) | [Index](00-index.md) | [Next: Troubleshooting](chapter-12-troubleshooting.md)

This chapter summarises the Linux deployment. The full command listing is in [DEPLOYMENT_GUIDE.md](../DEPLOYMENT_GUIDE.md).

## 11.1 Environment

| Item | Value |
|---|---|
| Server | 172.16.0.106 |
| Domain | bot.demosamarthx.du.ac.in |
| Application | `/opt/superset` |
| Virtual environment | `/opt/superset/venv` |
| Service | `superset.service` |
| Internal address | `127.0.0.1:8088` |
| Logs | `/opt/superset/logs/` |
| Backups | `/var/backups/superset/` |

## 11.2 Topology

```mermaid
flowchart LR
    U[User] -->|HTTPS 443| N[Nginx]
    N -->|8088| G[Gunicorn and Superset]
    G --> M[(Metadata DB)]
    G --> D[(Data DBs on 172.16.0.119)]
    G --> W[n8n 5678]
    W --> O[Ollama 11434]
```

## 11.3 Procedure

1. Prepare the server: Git, Nginx, PostgreSQL, Python 3.10.
2. Clone the repository to `/opt/superset`.
3. Create the virtual environment and install `requirement.txt`.
4. Copy the custom templates, logo and favicon into the Superset package.
5. Create the database and restore the backup.
6. Create `.env` with `SUPERSET_ENV=production` and restrict its permissions.
7. Start Gunicorn manually and check `/health`.
8. Install and enable the systemd service.
9. Configure Nginx and obtain a certificate with Certbot.
10. Install Ollama and pull `gemma2:2b` and `qwen2.5-coder:7b`; install n8n, import the workflow and set credentials ([Chapter 9](chapter-09-n8n-workflow.md)).
11. Schedule backups.

## 11.4 Gunicorn settings

| Setting | Value |
|---|---|
| Workers | 4, class `gthread` |
| Threads | 4 |
| Timeout | 300 seconds |
| Keep-alive | 5 seconds |
| Max requests | 1,000, jitter 100 |
| Application | `superset.app:create_app()` |

Gunicorn requires a Unix-like system, so `start_production.ps1` cannot serve the application on native Windows.

## 11.5 Assistant in production

The documented Nginx configuration forwards requests to port 8088 only, while the assistant connects to `ws://<host>:5001`. Browsers block an insecure WebSocket from an HTTPS page, and the production Content Security Policy does not list it. Without changes, the assistant uses the HTTP fallback, which has no specialist agents or live chart sync.

To enable the full assistant:

1. Proxy a secure WebSocket path through Nginx to port 5001.
2. Update `getWsUrl` in the widget to use `wss://`.
3. Add the `wss://` address to `connect-src`.
4. Add authentication before exposing the WebSocket server.

## 11.6 Backup

The deployment guide schedules a daily `pg_dump` at 02:00 with compression and 14-day retention.

```bash
# Linux: manual backup
pg_dump -U superset_user -h localhost superset > superset_backup_$(date +%Y%m%d).sql
```

## 11.7 Critical rules

1. Never change `SUPERSET_SECRET_KEY`.
2. Never run `superset db upgrade` or `superset init` after restoring a backup.
3. Keep Superset at 6.0.0.
4. Back up before any database change.
5. Never commit `.env` or a database dump.
6. Test changes outside production first.
