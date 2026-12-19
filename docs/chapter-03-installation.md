# Chapter 3: Installation and Local Setup

[Previous: System Architecture](chapter-02-architecture.md) | [Index](00-index.md) | [Next: Configuration](chapter-04-configuration.md)

## 3.1 Prerequisites

| Software | Version | Required for |
|---|---|---|
| Python | 3.10 | Superset |
| PostgreSQL | 16 or later (18 recommended) | Metadata database |
| Node.js | LTS | n8n |
| Git | Latest | Source code |
| Ollama with `gemma2:2b` | Latest | Guardrail semantic check (optional) |
| Ollama | Current | Guardrail and SQL models: `gemma2:2b`, `qwen2.5-coder:7b` |

Obtain these from the project owner through a secure channel:

- The `.env` file
- The latest `superset_backup_PRODUCTION_READY_*.sql`
- The password for `dashboard_read_only_user`

Access to `172.16.0.119:5432` is required. Connect to the VPN when off-site.

## 3.2 Clone and install

```powershell
git clone <repository-url> superset
cd superset
python -m venv venv_310
.\venv_310\Scripts\Activate.ps1
python -m pip install --upgrade pip setuptools wheel
pip install -r requirement.txt
pip show apache-superset   # Version: 6.0.0
```

## 3.3 Create the environment file

Place the received `.env` file in the repository root. Its variables are described in [Chapter 4](chapter-04-configuration.md).

> **Important:** `SUPERSET_SECRET_KEY` must be the exact value supplied. It decrypts the stored database passwords.

## 3.4 Restore the metadata database

```sql
-- psql -U postgres
CREATE USER superset_user WITH PASSWORD '<password>';
CREATE DATABASE superset OWNER superset_user;
GRANT ALL PRIVILEGES ON DATABASE superset TO superset_user;
```

```powershell
psql -U superset_user -h localhost -d superset -f "<backup-file>.sql"
psql -U superset_user -h localhost -d superset -c "SELECT COUNT(*) FROM dashboards;"   # 2
```

> **Warning:** Do not run `superset db upgrade` or `superset init` after restoring. The project guides warn that they break the restored state.

## 3.5 Apply branding and the assistant

```powershell
copy custom_templates\*.html venv_310\Lib\site-packages\superset\templates\
copy static\assets\samarthx_logo.png venv_310\Lib\site-packages\superset\static\assets\images\
copy static\assets\SXfavicon.svg venv_310\Lib\site-packages\superset\static\assets\images\
```

Repeat this step after reinstalling Superset or changing a template.

## 3.6 Set up the assistant services

```powershell
npm install -g n8n
n8n import:workflow --input=ai_integration\n8n_workflow.json
ollama pull gemma2:2b
```

Then create the n8n credentials and activate the workflow as described in [Chapter 9](chapter-09-n8n-workflow.md). No API key is needed: install Ollama and run `ollama pull gemma2:2b` and `ollama pull qwen2.5-coder:7b`.

## 3.7 Start the application

```powershell
.\start_dev.ps1
```

Or start it directly:

```powershell
.\venv_310\Scripts\Activate.ps1
python run_superset.py run -p 5000 --with-threads --reload
```

Both commands start n8n and the WebSocket server when they are not already running.

## 3.8 Verify the installation

| Check | Expected result |
|---|---|
| Open `http://127.0.0.1:5000` | SamarthX sign-in page |
| Sign in and open the dashboard list | Two dashboards |
| Open a dashboard | Charts show data |
| `python -m ai_integration.service_manager status` | n8n and WebSocket `ONLINE` |
| Assistant button, bottom-right | Panel opens with status "Connected" |
