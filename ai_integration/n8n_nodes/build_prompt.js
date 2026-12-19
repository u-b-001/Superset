// n8n Code node "Build Prompt". The pipeline sends a ready prompt (compact, prompt-cache friendly) and the rules
// to enforce; without it (old clients) a generic prompt is built from the schema context.
const body = $input.first().json.body || {};
const question = String(body.question || '').trim();
const rules = (body.rules && typeof body.rules === 'object') ? body.rules : {};
const model = String(body.model || 'qwen2.5-coder:7b');
if (body.sql_prompt) {
  return [{ json: { question, rules, model, fullPrompt: String(body.sql_prompt) } }];
}
const schemaCtx = (body.schema_context && typeof body.schema_context === 'object') ? body.schema_context : {};
const datasets = Array.isArray(schemaCtx.datasets) ? schemaCtx.datasets : [];
const blocked = Array.isArray(schemaCtx.blocked_columns) ? schemaCtx.blocked_columns : [];
const schemaText = datasets.map(ds => `DATABASE ${ds.db} | FROM ${ds.from_clause}\ncolumns: ${(ds.columns || []).map(c => c.name).join(', ')}`).join('\n\n');
const fullPrompt = [
  `You write PostgreSQL for the SamarthX dashboard (${body.coverage_region || 'this deployment'}). Write ONE read-only SELECT.`,
  "Reply format: first line 'DATABASE: <name>', then the SQL. If a needed field is not listed, reply only 'OUT_OF_SCOPE: <missing field>'.",
  blocked.length ? `Forbidden columns: ${blocked.join(', ')}.` : '', 'SCHEMA', schemaText, '---', `Question: ${question}`
].filter(Boolean).join('\n');
return [{ json: { question, rules: { blocked }, model, fullPrompt } }];
