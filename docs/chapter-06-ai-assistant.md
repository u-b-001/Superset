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

Common misspellings such as "schoool" and "secodary" are corrected automatically. Up to six recent messages are sent with each question, and the n8n workflow uses them to understand follow-ups.

## 6.3 Reading an answer

An answer can include:

- The figure and a plain-English explanation
- The related chart or category
- The database and SQL used, when available
- The guardrail result and response time

Answers produced by the n8n workflow do not include their SQL.

## 6.4 Live chart sync

When an answer relates to a chart on the page, the assistant highlights the card and shows a callout. It can also update big-number cards and ECharts elements to match. Other open dashboard windows receive the same update through the [WebSocket](chapter-10-real-time-services.md), including windows opened by other users. These changes are visual and do not alter the stored chart or data.

## 6.5 Blocked questions

Requests to change data, obtain credentials or override the assistant's rules are refused with a security notice.

<!-- SCREENSHOT:assistant-blocked | Blocked request -->

## 6.6 Activity log

The log lists each question with its processing steps and result. Entries can be filtered, searched, cleared or exported as JSON. The last 50 entries are kept in the browser session and are removed when the tab closes.

<!-- SCREENSHOT:activity-log | Activity log -->
