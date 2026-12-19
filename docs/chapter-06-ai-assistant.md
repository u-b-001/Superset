# Chapter 6: Using the AI Assistant

[Previous: Dashboards and Charts](chapter-05-dashboards.md) | [Index](00-index.md) | [Next: Agents and Query Engine](chapter-07-agents-and-query-engine.md)

The assistant is available after sign-in. It is hidden on the sign-in, registration and password-reset pages.

## 6.1 Opening the assistant

| Control | Action |
|---|---|
| Search button, bottom-right | Opens the query view |
| Logs button, next to it | Opens the activity log |
| Expand icon | Widens or narrows the panel |
| Close icon | Closes the panel |

The header shows the connection status. If the live connection is lost, the assistant reconnects and sends new questions over HTTP in the meantime. If the connection drops while a question is being processed, ask again with Enter or reload the page.

## 6.2 Asking a question

Type a question and press **Enter** or select **Search**. The panel shows each step while the question is processed.

<!-- SCREENSHOT:assistant-answer | Answer to a school question -->

| Topic | Example |
|---|---|
| Staff totals | How many teachers are in Goa? |
| Gender | How many female teachers? |
| Appointment | How many regular teachers? |
| Experience | Teachers with more than 20 years experience |
| School type | How many aided schools? |
| Management and level | How many trust managed secondary schools? |
| Single day | How many schools got onboarded on Saturday April 5? |
| Period | Schools onboarded in May 2025 |
| As of a date | How many schools were onboarded by Oct 27 2025? |
| Peak | Which month had the most onboardings? |
| Trend | Show the monthly onboarding trend |

Common misspellings such as "schoool" and "secodary" are corrected automatically. Recent messages are sent with each question so follow-ups such as "and females?" or "what about secondary?" are understood.

Questions that need SQL (a negation such as "employees who are not male", a numeric limit such as "more than 10 years of experience", or a value no chart uses) are slower, roughly 20-60 seconds, because a local model writes the query. Chart questions are instant.

## 6.3 Reading an answer

An answer can include:

- The figure and a plain-English explanation
- The related chart or category
- The database and SQL used, when available
- The guardrail result and response time

Answers that needed SQL also show the exact query that was run, in the activity log.

## 6.4 Live chart sync

When an answer relates to a chart on the page, the assistant highlights the card and shows a callout. It can also update big-number cards and ECharts elements to match. Other open dashboard windows receive the same update through the [WebSocket](chapter-10-real-time-services.md), including windows opened by other users. These changes are visual and do not alter the stored chart or data.

## 6.5 Questions the assistant will not answer

The assistant answers only what it can verify. It will say so, and suggest a question it can answer, when:

| You ask | Why it is declined |
|---|---|
| A list of people or records ("list of employees under 18") | Only counts, breakdowns and verified totals are given for charts; a list needs verified SQL |
| A numeric limit on a field the data does not have ("under the age of 18", "salary of teachers") | There is no such field |
| A question about another state or a place not in the records | The data covers Goa only |
| An answer that could not be checked against your question | It would be a guess |

Requests to change data, obtain credentials or override the assistant's rules are refused with a security notice.

<!-- SCREENSHOT:assistant-blocked | Blocked request -->

## 6.6 Activity log

The log lists each question with its processing steps and result. Entries can be filtered, searched, cleared or exported as JSON. The last 50 entries are kept in the browser session and are removed when the tab closes.

<!-- SCREENSHOT:activity-log | Activity log -->
