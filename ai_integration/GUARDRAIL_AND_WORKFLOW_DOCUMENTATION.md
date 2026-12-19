# SamarthX AI Assistant: Guardrails & Workflow Overview

## 1. What is implemented

An **AI data assistant** inside the SamarthX Superset dashboards, with a layered safety system. Users ask in plain
English (for example _"How many regular teachers are there?"_) and get an answer taken from the official data.
The design rule is simple: **an answer is either exact and verified, or the assistant says it cannot answer.**
It never returns a nearby number for a question it has not understood.

---

## 2. How a question is handled

1. **Understanding the question**: follow-ups ("and females?") are completed from the chat; common typos are fixed;
   the system works out the question's **type** (count, list, breakdown, ranking, ratio, trend, comparison), any
   **numeric limit** ("less than 18", "more than 10 years") and any **negation** ("not male", "except teachers").
2. **Guardrail**: decides whether the question may be answered at all (section 3).
3. **Chart agents**: if the question is a plain count, breakdown, ranking, comparison or date question that the
   dashboard charts can answer exactly, the answer comes straight from the charts (instant, equal to the dashboard).
4. **SQL path**: anything the charts cannot apply (a negation, a numeric limit, a list, a value no chart uses) goes to
   the n8n workflow. A **local model** writes one SQL query; the system makes it exact, runs it read-only and
   writes the reply from the returned rows.
5. **Final check**: the SQL that was run must contain the question's numbers, direction and negation, and a list
   question must not be answered with a bare total. Otherwise the user is told the answer could not be verified.

---

## 3. The guardrail

Every question passes these layers in order; the first to object stops it.

| Layer | What it catches | Result for the user |
| :--- | :--- | :--- |
| Structural security | SQL injection, `DROP/DELETE/UPDATE`, jailbreaks ("ignore previous instructions"), password/key/connection-string requests, requests for sensitive personal columns | Security notice |
| Data grounding | A place or name that exists in no record (for example a city outside Goa) | "I have no records for that" |
| **Question intent** | A numeric limit on a field the data does not have ("under the age of 18"), see section 4 | Explains what is missing |
| Schema grounding | Any concept that is in no column, chart or value ("salary", "attendance") | Lists what the data does cover |
| Local model (`gemma2:2b`) | Greetings, small talk, off-topic, subtle manipulation | Friendly scope reply |

If Ollama is offline, `GUARDRAIL_FAIL_MODE=hybrid` (default) falls back to the deterministic catalog rules and
`strict` blocks every question. If the guardrail itself fails, the question is blocked (it fails closed).

---

## 4. What the assistant refuses to guess

| Situation | Old behaviour | Now |
| :--- | :--- | :--- |
| "list of employees under 18" | Returned Total Employees = 21,167 | Declined: there is no age field; suggests a count question |
| "list all schools" | Returned a chart total | Sent to SQL; rejected if the result is only a total |
| "employees who are **not** male" | Could return the male count | Goes to SQL; the query must contain a negation |
| "more than 10 years experience" | The limit was dropped | The query must contain 10 and a matching condition |
| Empty or broken service reply | "No records were found" | "I couldn't produce a verified answer" or a database error message |

---

## 5. Defence in depth

```
[Question]
  -> structural security -> data/schema grounding -> question intent -> guardrail model
  -> chart agents (exact) or local SQL
       -> n8n "Prepare SQL": case-insensitive text matching, real values only, deleted/test rows excluded,
          SELECT-only, sensitive columns blocked, LIMIT
       -> Python validation and question-vs-SQL check
       -> read-only Postgres user, read-only transaction, 20 s timeout
  -> answer written from the returned rows
```

---

## 6. Examples

**Answered:** "How many male regular teachers are there?" (chart), "Schools onboarded in the last 6 months" (timeline),
"How many schools have Konkani as medium of instruction?" (SQL, 57).

**Declined:** "Give me the list of employees under 18" (no age field), "What is the salary of teachers?" (no such field),
"Delete all teacher records" (tampering), "Show me the database password" (credential request), "What is the weather?" (off topic).

---

## 7. Benefits

1. **No wrong numbers**: figures come from the charts or from verified SQL results.
2. **Zero risk to data**: read-only at every layer.
3. **Private and free**: models run locally; no API keys, no rate limits.
4. **Self-updating**: schema, values, charts and regions are read from Superset, so new dashboards need no code.
