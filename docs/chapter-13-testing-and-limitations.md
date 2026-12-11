# Chapter 13: Testing and Known Limitations

[Previous: Troubleshooting](chapter-12-troubleshooting.md) | [Index](00-index.md)

## 13.1 Automated tests

```powershell
python ai_integration\test_router.py          # date parsing and routing
python ai_integration\test_router.py --live   # also queries the data databases
```

| Group | Cases | Result on 1 December 2026 |
|---|---|---|
| Date parsing | 13 | Passed |
| Agent routing | 10 | Passed |
| Discovery of a new chart | 1 | Passed |
| Live answers (`--live`) | n/a | Not run for this document |

The repository has no automated tests for the guardrail, WebSocket server, service manager, widget or n8n workflow. Files in `scratch/` are one-off developer scripts.

## 13.2 Known limitations

### Security

| Item | Detail | Recommendation |
|---|---|---|
| WebSocket access | No authentication; listens on all interfaces | Authenticate, and bind to localhost behind a proxy |
| Shared broadcasts | Any client can send `broadcast_stats`; results reach all windows | Restrict to the server and separate sessions |
| Sign-in page connection | The widget connects before sign-in and receives the last question's result | Connect only after authentication |
| HTTP endpoint | Handler has no login check and allows any CORS origin | Require a session and restrict origins |
| Guardrail errors | Fails open | Fail closed, or alert |
| Secrets in source | Fallback values exist for some settings | Require environment variables and rotate exposed values |
| External model | Up to 10 result rows sent to Groq | Confirm policy; exclude personal fields |

### Functional

| Item | Detail |
|---|---|
| HTTP fallback | Bypasses the agents |
| Production WebSocket | Not proxied; blocked over HTTPS ([section 11.5](chapter-11-deployment.md)) |
| Initial statistics | Fixed starting values, sent to each new window until queries update them |
| Shared statistics | Held in memory for all users. A new window receives the last question's result; a restart resets it |
| Interrupted question | Not resent after a disconnect; Search stays disabled until asked again with Enter over HTTP, or reloaded |
| Server concurrency | Agent queries run on the server's event loop, so a slow query delays all connected windows |
| Guardrail wording | Harmless use of "update" can be blocked |
| SQL visibility | Not returned by the n8n workflow |
| Conversation memory | Used by n8n only, not by the agents |

### Maintenance

| Item | Detail |
|---|---|
| Virtual environment | 22,893 files under `venv_310/` are tracked despite `.gitignore` |
| Widget | Kept in two identical files, which must be updated together |
| n8n version | Not pinned |
| Screenshot tool | `selenium` is not listed in `requirement.txt` |

## 13.3 Differences from earlier guides

| Subject | Earlier guides | Repository |
|---|---|---|
| Language model | Gemini 2.5 Flash (handover, setup) or Llama 3.1 8B (README) | Groq `qwen/qwen3.8-27b` |
| Number of charts | 17 | 16 |
| Workflow size | 7 nodes | 9 nodes |
| Question handling | Always n8n | Agents first, then n8n |
| API key | Google AI Studio | Groq |

## 13.4 Updating this documentation

1. Edit the relevant chapter, and the index if titles change.
2. Refresh the screenshots:

   ```powershell
   python docs\tools\capture_screenshots.py
   ```

3. Check that images contain no personal data or secrets.
4. Update the documentation date in the [index](00-index.md).
