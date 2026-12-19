// n8n Code node "Prepare SQL": parse the local model's reply, make the SQL safe and exact, route it.
// Mirrors ai_integration/local_sql.py (normalize_predicates / expand_tables) so n8n executes the same SQL.
const ctx = $('Build Prompt').first().json;
const rules = ctx.rules || {};
const reply = $input.first().json || {};
let raw = String(reply.response || (reply.choices && reply.choices[0] && reply.choices[0].message && reply.choices[0].message.content) || '').trim();
raw = raw.replace(/<think>[\s\S]*?<\/think>/gi, '').replace(/```(?:sql)?/gi, '').trim();

const fail = (msg, sql) => [{ json: { ok: false, failed: msg, sql: sql || '' } }];

const oos = raw.match(/OUT_OF_SCOPE:\s*([^\n]*)/i);
if (oos) return [{ json: { ok: false, out_of_scope: true, answer: 'OUT_OF_SCOPE: ' + (oos[1].trim() || 'Requested field is not available.'), sql: '' } }];

const dbHint = (raw.match(/DATABASE:\s*([A-Za-z0-9_]+)/i) || [])[1];
const sqlM = raw.match(/\b((?:WITH|SELECT)\b[\s\S]*)/i);
let sql = sqlM ? sqlM[1].trim().replace(/;+\s*$/, '').trim() : '';
if (!sql) return fail('no SQL statement was returned', '');

// 1. text comparisons: case/space-insensitive, and every literal must be a real value of that column
const valid = {};
for (const [col, vals] of Object.entries(rules.valid_values || {})) valid[col.toLowerCase()] = vals;
const problems = [];
const PRED = /(?<![\w.])(?<qual>\w+\.)?(?<col>[A-Za-z_]\w*)\s*(?<op>=|<>|!=|\bNOT\s+IN\b|\bIN\b)\s*(?<val>\((?:\s*'(?:[^']|'')*'\s*,?)+\)|'(?:[^']|'')*')/gi;
sql = sql.replace(PRED, (whole, ...args) => {
  const g = args[args.length - 1];
  const col = g.col.toLowerCase();
  if (!(col in valid)) return whole;
  const lits = [...g.val.matchAll(/'((?:[^']|'')*)'/g)].map(m => m[1]);
  const known = new Set(valid[col].map(v => String(v).trim().toUpperCase()));
  const bad = lits.filter(x => !known.has(x.replace(/''/g, "'").trim().toUpperCase()));
  if (bad.length) { problems.push(`'${bad[0]}' is not a value of column ${col}; valid values are: ${valid[col].slice(0, 30).join(' | ')}`); return whole; }
  const lhs = `UPPER(TRIM(CAST(${g.qual || ''}${g.col} AS TEXT)))`;
  const rhs = g.val.replace(/'((?:[^']|'')*)'/g, (_, s) => `'${s.trim().toUpperCase()}'`);
  return `${lhs} ${g.op.toUpperCase().replace(/\s+/g, ' ')} ${rhs}`;
});
if (problems.length) return fail(problems.join('; '), sql);
const LIKE_PRED = /(?<![\w.(])(?<qual>\w+\.)?(?<col>[A-Za-z_]\w*)\s+(?<op>(?:NOT\s+)?I?LIKE)\s+(?<val>'(?:[^']|'')*')/gi;
sql = sql.replace(LIKE_PRED, (whole, ...args) => {
  const g = args[args.length - 1];
  const op = /^NOT\s+/i.test(g.op) ? 'NOT LIKE' : 'LIKE';
  const lhs = `UPPER(TRIM(CAST(${g.qual || ''}${g.col} AS TEXT)))`;
  const rhs = g.val.replace(/'((?:[^']|'')*)'/g, (_, s) => `'${s.toUpperCase()}'`);
  return `${lhs} ${op} ${rhs}`;
});

// 2. short table names -> the dataset's real source wrapped in its row-hygiene filters
const reEsc = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
let db = '';
let relaxedHygiene = false;
for (const t of rules.tables || []) {
  const pre = t.schema ? `(?:"?${reEsc(t.schema)}"?\\.)?` : '';
  const pat = new RegExp(`(\\bFROM|\\bJOIN)\\s+${pre}"?${reEsc(t.token)}"?\\b(\\s*[^\\s,)]*)?`, 'gi');
  let used = false;
  sql = sql.replace(pat, (_, kw, tail) => {
    used = true;
    tail = tail || '';
    const hasAlias = /^\s+(?:AS\s+)?(?!(?:WHERE|GROUP|ORDER|LIMIT|JOIN|LEFT|RIGHT|INNER|ON|UNION|HAVING)\b)\w+/i.test(tail);
    return `${kw} ${t.source}${hasAlias ? '' : ' AS ' + t.token}${tail}`;
  });
  if (used) {
    if (!db) db = t.db;
    if (t.relaxed_hygiene) relaxedHygiene = true;
  }
}
if (!db) db = (rules.tables || []).length ? '' : (dbHint || '').toLowerCase();
if (!db) db = /schools/i.test(sql) ? 'org_db' : 'employee_db';

// 3. read-only safety
if (sql.includes(';')) return fail('multiple SQL statements are not allowed', sql);
if (!/^\s*(?:SELECT|WITH)\b/i.test(sql)) return fail('only SELECT / WITH queries are allowed', sql);
if (/\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|EXECUTE|COPY|INFORMATION_SCHEMA|PG_CATALOG|PG_SHADOW|PG_AUTHID)\b|--|\/\*/i.test(sql)) return fail('forbidden SQL operation', sql);
for (const col of rules.blocked || []) {
  if (new RegExp('\\b' + reEsc(String(col)) + '\\b', 'i').test(sql)) return fail('restricted sensitive column: ' + col, sql);
}
if (!/\bLIMIT\b/i.test(sql) && !/\b(COUNT|SUM|AVG|MIN|MAX)\s*\(|\bGROUP\s+BY\b/i.test(sql)) sql += ' LIMIT 100';

return [{ json: { ok: true, sql, db, question: ctx.question, relaxed_hygiene: relaxedHygiene } }];
