"""Assemble n8n_workflow.json from the Code-node sources in n8n_nodes/ (edit the .js files, then run this).

Pipeline:  Webhook -> Build Prompt -> Ollama Generate SQL (local model) -> Prepare SQL (validate, make exact, route)
           -> SQL OK? -> Is School Query -> Postgres (org_db / employee_db) -> Format Answer -> Respond
                      \\-> Respond Failed
The previous Groq workflow is kept as n8n_workflow_groq.json.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
src = json.loads((HERE / "n8n_workflow_groq.json").read_text(encoding="utf-8"))
nodes = {n["name"]: n for n in src["nodes"]}
js = lambda name: (HERE / "n8n_nodes" / name).read_text(encoding="utf-8")

webhook = nodes["Webhook"]
if_school = nodes["Is School Query"]
pg_org, pg_emp = nodes["Query Org DB"], nodes["Query Employee DB"]
for pg in (pg_org, pg_emp):
    pg["alwaysOutputData"] = True          # a query with 0 rows must still reach "Format Answer"
    pg["position"] = [pg["position"][0] + 220, pg["position"][1]]
if_school["position"] = [1260, 300]
pg_org["position"], pg_emp["position"] = [1480, 200], [1480, 400]

code = lambda id_, name, file, pos: {"parameters": {"jsCode": js(file)}, "id": id_, "name": name,
                                      "type": "n8n-nodes-base.code", "typeVersion": 2, "position": pos}
respond = lambda id_, name, pos: {"parameters": {"respondWith": "json", "responseBody": "={{ JSON.stringify($json) }}"},
                                   "id": id_, "name": name, "type": "n8n-nodes-base.respondToWebhook", "typeVersion": 1, "position": pos}

ollama = {
    "parameters": {
        "method": "POST", "url": "http://127.0.0.1:11434/api/generate", "authentication": "none",
        "sendHeaders": True, "headerParameters": {"parameters": [{"name": "Content-Type", "value": "application/json"}]},
        "sendBody": True, "specifyBody": "json",
        "jsonBody": "={{ JSON.stringify({ model: $json.model, prompt: $json.fullPrompt, stream: false, keep_alive: '30m', "
                    "options: { temperature: 0, num_predict: 300, num_ctx: 4096 } }) }}",
        "options": {"timeout": 600000},
    },
    "id": "ollama-sql", "name": "Ollama Generate SQL", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2,
    "position": [640, 300],
}
sql_ok = {
    "parameters": {"conditions": {"options": {"caseSensitive": True, "typeValidation": "loose"},
                                  "conditions": [{"id": "ok1", "leftValue": "={{ $json.ok }}", "rightValue": "true",
                                                  "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
                                  "combinator": "and"}, "options": {}},
    "id": "sql-ok", "name": "SQL OK?", "type": "n8n-nodes-base.if", "typeVersion": 2.2, "position": [1040, 300],
}
webhook["position"] = [240, 300]
new_nodes = [
    webhook,
    code("build-prompt", "Build Prompt", "build_prompt.js", [440, 300]),
    ollama,
    code("prepare-sql", "Prepare SQL", "prepare_sql.js", [840, 300]),
    sql_ok, if_school, pg_org, pg_emp,
    code("format-answer", "Format Answer", "format_answer.js", [1700, 300]),
    respond("respond", "Respond", [1920, 300]),
    respond("respond-failed", "Respond Failed", [1260, 560]),
]
main = lambda *targets: {"main": [[{"node": t, "type": "main", "index": 0}] for t in targets]}
conn = {
    "Webhook": main("Build Prompt"),
    "Build Prompt": main("Ollama Generate SQL"),
    "Ollama Generate SQL": main("Prepare SQL"),
    "Prepare SQL": main("SQL OK?"),
    "SQL OK?": main("Is School Query", "Respond Failed"),
    "Is School Query": main("Query Org DB", "Query Employee DB"),
    "Query Org DB": main("Format Answer"),
    "Query Employee DB": main("Format Answer"),
    "Format Answer": main("Respond"),
}
out = dict(src, nodes=new_nodes, connections=conn, name="SamarthX AI Chat - Text to SQL (local model)")
(HERE / "n8n_workflow.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
print("wrote n8n_workflow.json with", len(new_nodes), "nodes")
