# Chapter 12: Troubleshooting

[Previous: Production Deployment](chapter-11-deployment.md) | [Index](00-index.md) | [Next: Testing and Known Limitations](chapter-13-testing-and-limitations.md)

Detailed production procedures are in [PRODUCTION_TROUBLESHOOTING.md](../PRODUCTION_TROUBLESHOOTING.md).

## 12.1 Application

| Symptom | Likely cause | Action |
|---|---|---|
| Invalid decryption key | Wrong `SUPERSET_SECRET_KEY` | Restore the original key |
| Charts show a database error | Data server unreachable | Check the VPN and port 5432 |
| Logo or assistant missing | Templates not copied | Repeat [section 3.5](chapter-03-installation.md) |
| CSS not loading | Wrong Nginx static path | Remove the static block or correct the path |
| 502 Bad Gateway | Gunicorn stopped | `sudo systemctl restart superset` |
| Permission denied for `access.log` | Logs directory missing | `mkdir -p /opt/superset/logs` |
| Worker timeout | Slow query | Review the query or increase the timeout |
| Address already in use | Port 8088 occupied | Identify the process with `sudo lsof -i :8088` |
| Killed | Out of memory | Reduce the number of workers |

## 12.2 Assistant

| Symptom | Likely cause | Action |
|---|---|---|
| Status is not "Connected" | WebSocket server stopped | `service_manager status`, then `start` |
| Search button stays disabled | Connection lost during a question | Ask again with Enter, or reload the page |
| A card changes without a question | Broadcast from another window | Check the figure in Superset's chart view. Reloading reapplies the last result ([Chapter 10](chapter-10-real-time-services.md)) |
| "Could not reach the query service" | n8n stopped and the local model fallback is unavailable | `service_manager start`; check Ollama |
| Workflow reported inactive | Workflow not activated | Activate it in n8n |
| "The query service returned an empty response" | The old Groq workflow is still loaded, or the workflow failed | Import the new `n8n_workflow.json`, check the n8n execution and credentials |
| "I couldn't produce a verified answer" | The model could not write SQL matching the question after 3 tries | Rephrase using dashboard fields; consider a larger `LOCAL_SQL_MODEL` |
| "can't list individual records" or "do not include 'age'" | The question needs rows or a field that does not exist | Ask for a count or breakdown by an available field |
| SQL questions take a minute or more | The local model is loading or the machine has no GPU | Wait for the warm-up at server start; use a smaller or faster model |
| Valid question blocked | Guardrail false positive | Rephrase, avoiding words such as update, add or remove |
| Off-topic questions answered | Ollama offline (hybrid mode) or not detected by the model | Check Ollama and that `gemma2:2b` is installed |
| New chart not recognised | Catalog not refreshed | Wait three minutes and retry |
| Figure looks outdated | Cached result | Wait one minute and retry |

## 12.3 Diagnostics

```powershell
python -m ai_integration.service_manager status
Test-NetConnection 172.16.0.119 -Port 5432
Get-Content logs\websocket_server.log -Tail 50
Get-Content logs\n8n.log -Tail 50
```

```bash
# Linux
sudo systemctl status superset
sudo journalctl -u superset -n 100 --no-pager
curl http://127.0.0.1:8088/health
```

## 12.4 Recovery

1. Stop the service.
2. Confirm that a usable backup exists.
3. Back up the current database, even if it is damaged.
4. Recreate the database and restore the last known-good backup.
5. Start PostgreSQL, then Superset, then reload Nginx.
6. Check `/health`, sign in and open both dashboards.

> **Warning:** Recreating the database removes all changes made since the backup.

## 12.5 Escalation

Escalate when the service fails within five minutes of starting, the logs show no clear error, or database queries fail consistently. Include service logs, memory and disk usage. Remove secrets before sharing.
