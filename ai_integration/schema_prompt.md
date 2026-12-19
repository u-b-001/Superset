# Data Schema Notes and the SQL Prompt

The text-to-SQL prompt is **generated at run time** from the live Superset catalog
(`dynamic_catalog.build_text_to_sql_context` and `local_sql.build_prompt`). Nothing about tables, columns or values
is hard-coded, so new datasets, columns and charts are picked up automatically. This file records the data
quirks the generated prompt and the checks account for.

---

## What the prompt contains

Per dataset, in a short and deterministic form (identical text between calls so Ollama reuses its prompt cache):

- the **table name** (`employees`, `schools`, ...) and its database (`employee_db` / `org_db`)
- the **non-sensitive, real columns** (calculated Superset columns and sensitive columns are left out)
- the **distinct values** of low-variety text columns, with case variants merged
- the output format (`DATABASE: <name>` then one SELECT, or `OUT_OF_SCOPE: <missing field>`)
- the list of forbidden columns

The part of the prompt that changes (the question, hints about numeric limits/negations/lists, earlier questions,
and error feedback on a retry) comes **after** this fixed part.

The model never receives personal data, only schema and value lists. Python adds what the model does not need to
get right: the `deleted_at`/`is_archived`/test-school filters and the real table source (see below).

---

## Data quirks (handled in code, not by the model)

1. **Messy text values.** `gender` contains `Female`, `FEMALE`, `female`, `fEmAlE`, `Male`, `mAlE`, `Transgender`,
   and so on. Every text comparison is rewritten to `UPPER(TRIM(CAST(col AS TEXT))) = 'VALUE'`.
2. **Only real values.** A literal that is not a value of the column is rejected and sent back to the model.
3. **Virtual-layer columns.** `gender_clean`, `experience_bucket` and similar come from Superset's virtual layer.
   Calculated columns are not offered to the model, and the employee source is Superset's own virtual table.
4. **Row hygiene.** Queries run on the same population as the charts: rows with `deleted_at` set, archived schools and
   test schools (`associated_school NOT IN (...TEST...)`) are excluded automatically.
5. **Sensitive columns** (Aadhaar and PAN numbers, driving licence, date of birth, audit users, form JSON) are never
   shown to the model and any query that names them is rejected.

---

## Databases

| Subject | Database | Source |
|---|---|---|
| Employees, teachers, staff | `employee_db` | `goa.employees` joined with `goa.employee_school_associations` (virtual table) |
| Teacher designation | `employee_db` | `Teaching_staff_designation` (virtual table) |
| Schools | `org_db` | `goa.schools` |

The database is chosen from the table the SQL reads, not from the model's `DATABASE:` line.

---

## Reference values (from the data, may change)

- `employee_type`: TEACHING STAFF, NON-TEACHING STAFF, VOCATIONAL TEACHER, VOCATIONAL STAFF
- `school_type`: Govt School, Aided School, Unaided School, Private School, Special Needs School, CBSE School,
  ICSE School, Central Govt School, International School, National Open School
- `school_management_type`: State Govt, Society, Trust, Privately Managed, Central Govt, Religious Organisations,
  Local Bodies, Individual
- Total counts are **never** stored in code: they come from the charts or from the database.
