// n8n Code node "Format Answer": the reply is written from the returned rows only, no language model.
const prep = $('Prepare SQL').first().json;
let rows = $input.all().map(i => i.json || {});
if (rows.length === 1 && Object.keys(rows[0]).length === 0) rows = [];   // Postgres node emits one empty item for 0 rows
const cols = rows.length ? Object.keys(rows[0]) : [];
const isNum = v => typeof v === 'number' || (typeof v === 'string' && /^-?\d+(\.\d+)?$/.test(v.trim()));
const fmt = v => {
  if (v === null || v === undefined) return '-';
  if (isNum(v)) { const n = Number(v); return Number.isInteger(n) ? n.toLocaleString('en-US') : String(Math.round(n * 100) / 100); }
  return String(v).trim();
};
const label = c => c.replace(/_/g, ' ');
const MAX_ROWS = 25;
let answer;
if (!rows.length) {
  answer = 'No records match this question in the database (the query ran and returned 0 rows).';
} else if (rows.length === 1 && cols.length === 1) {
  const v = rows[0][cols[0]];
  answer = isNum(v) ? `There are **${fmt(v)}** records matching this question in the database.` : `The result is **${fmt(v)}**.`;
} else if (cols.length >= 2 && rows.length <= 40 && rows.every(r => isNum(r[cols[cols.length - 1]]))) {
  const last = cols[cols.length - 1];
  const total = rows.reduce((s, r) => s + Number(r[last]), 0);
  answer = `Breakdown by ${cols.slice(0, -1).map(label).join(', ')} (total ${fmt(total)}):\n` +
    rows.map(r => `- **${cols.slice(0, -1).map(c => fmt(r[c])).join(' / ')}**: ${fmt(r[last])}`).join('\n');
} else {
  const shown = rows.slice(0, MAX_ROWS);
  answer = `${rows.length} record(s) found. Columns: ${cols.map(label).join(' | ')}\n` +
    shown.map(r => '- ' + cols.map(c => fmt(r[c])).join(' | ')).join('\n') +
    (rows.length > shown.length ? `\n(showing the first ${shown.length} of ${rows.length} rows)` : '');
}
const note = prep.relaxed_hygiene ? '\n(Note: includes records normally excluded by default chart filters.)' : '';
return [{ json: { answer: answer + note, sql: prep.sql, db: prep.db, rows: rows.length } }];
