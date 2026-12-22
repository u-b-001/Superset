"""Offline tests for the local text-to-SQL safeguards (no model, no database)."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "ai_integration"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from ai_integration import local_sql as ls  # noqa: E402

CTX = {
    "blocked_columns": ["date_of_birth"],
    "datasets": [
        {"table_name": "employees", "schema": "goa", "db": "employee_db",
         "from_clause": "(SELECT e.* FROM goa.employees e) AS virtual_table",
         "columns": [{"name": "gender"}, {"name": "gender_clean", "expression": "UPPER(gender)"}, {"name": "date_of_birth"}],
         "categorical_values": {"gender": ["MALE", "Male", "mAlE", "FEMALE", "female"]},
         "chart_filters": [{"slice_name": "A", "where": ["(deleted_at is null)", "gender IN ('x')"]},
                           {"slice_name": "B", "where": ["(deleted_at is null)"]}]},
        {"table_name": "schools", "schema": "goa", "db": "org_db", "from_clause": "goa.schools",
         "columns": [{"name": "school_type"}],
         "categorical_values": {"school_type": ["Govt School", "Aided School"]},
         "chart_filters": [{"slice_name": "C", "where": ["is_archived IN (false)"]}]},
    ],
}


class LocalSQL(unittest.TestCase):
    def test_prompt_hides_blocked_and_calculated_columns(self):
        text = ls.compact_schema(CTX)
        self.assertNotIn("date_of_birth", text)
        self.assertNotIn("gender_clean", text)

    def test_text_comparisons_become_case_insensitive(self):
        sql, err = ls.normalize_predicates("SELECT COUNT(*) FROM employees WHERE gender <> 'male'", CTX)
        self.assertEqual(err, "")
        self.assertIn("UPPER(TRIM(CAST(gender AS TEXT))) <> 'MALE'", sql)

    def test_invented_values_are_rejected_with_valid_list(self):
        _, err = ls.normalize_predicates("SELECT COUNT(*) FROM schools WHERE school_type = 'State Govt School'", CTX)
        self.assertIn("not a value of column school_type", err)
        self.assertIn("Govt School", err)

    def test_base_filters_are_injected_for_every_query(self):
        out = ls.expand_tables("SELECT COUNT(*) FROM schools WHERE x = 1", CTX)
        self.assertIn("is_archived IN (false)", out)
        out = ls.expand_tables("SELECT COUNT(*) FROM goa.employees e", CTX)
        self.assertIn("deleted_at is null", out)
        self.assertNotIn("gender IN ('x')", out)          # a chart-specific filter is not a base filter

    def test_model_output_parsing(self):
        self.assertEqual(ls.parse_model_output("DATABASE: org_db\n```sql\nSELECT 1;\n```"), ("org_db", "SELECT 1", ""))
        self.assertEqual(ls.parse_model_output("OUT_OF_SCOPE: salary")[2], "salary")

    def test_answer_text_only_contains_returned_numbers(self):
        self.assertIn("**1,234**", ls.format_rows("q", [(1234,)], ["count"]))
        self.assertIn("0 rows", ls.format_rows("q", [], ["count"]))
        txt = ls.format_rows("q", [("A", 5), ("B", 7)], ["type", "count"])
        self.assertIn("total 12", txt)

    def test_gives_up_instead_of_guessing(self):
        with patch.object(ls, "_call_model", return_value="DATABASE: org_db\nSELECT COUNT(*) FROM schools WHERE school_type='Nope'"):
            out = ls.answer_with_local_sql("q", [], CTX, "Goa", {}, lambda s: (True, ""), None, lambda s, d: ([(1,)], ["c"]))
        self.assertTrue(out.get("failed"))
        self.assertEqual(out["sql"], "")

    def test_good_sql_runs_and_is_formatted(self):
        seen = {}

        def run(sql, db):
            seen["sql"], seen["db"] = sql, db
            return [(42,)], ["count"]

        with patch.object(ls, "_call_model", return_value="DATABASE: org_db\nSELECT COUNT(*) FROM schools WHERE school_type='govt school'"):
            out = ls.answer_with_local_sql("q", [], CTX, "Goa", {}, lambda s: (True, ""), None, run)
        self.assertIn("**42**", out["answer"])
        self.assertEqual(seen["db"], "org_db")
        self.assertIn("is_archived", seen["sql"])

    def test_expand_tables_alias_and_like_normalization(self):
        out = ls.expand_tables("SELECT COUNT(*) FROM schools WHERE school_name like '%test%'", CTX)
        self.assertIn("AS schools", out)
        norm, err = ls.normalize_predicates("SELECT COUNT(*) FROM schools WHERE school_name ilike '%demo%'", CTX)
        self.assertEqual(err, "")
        self.assertEqual(norm, "SELECT COUNT(*) FROM schools WHERE UPPER(TRIM(CAST(school_name AS TEXT))) LIKE '%DEMO%'")
        already, err2 = ls.normalize_predicates("SELECT COUNT(*) FROM schools WHERE UPPER(TRIM(CAST(school_name AS TEXT))) LIKE '%TEST%'", CTX)
        self.assertEqual(err2, "")
        self.assertEqual(already.count("CAST("), 1)

    def test_conflicting_literal_exclusion_relaxed_only_when_searched(self):
        ds = {
            "table_name": "employees", "schema": "goa", "db": "employee_db", "from_clause": "goa.employees",
            "chart_filters": [{"slice_name": "A", "where": ["(deleted_at is null)", "associated_school NOT IN ('DHE - TEST', 'SIYA TEST SCHOOL')"]}],
        }
        default_conds, relaxed_default = ls.base_filters_info(ds)
        self.assertFalse(relaxed_default)
        self.assertEqual(len(default_conds), 2)
        search_conds, relaxed_search = ls.base_filters_info(ds, search_terms=["test"])
        self.assertTrue(relaxed_search)
        self.assertEqual(search_conds, ["(deleted_at is null)"])
        self.assertIn("default chart filters", ls.format_rows("q", [(3,)], ["count"], relaxed_hygiene=True))


class N8nLoop(unittest.TestCase):
    def run_loop(self, replies, verify=None):
        calls = []

        def post(extra):
            calls.append(extra)
            return 200, json.dumps(replies[min(len(calls), len(replies)) - 1])

        out = ls.answer_via_n8n("q", [], CTX, "Goa", {}, post, lambda s: (True, ""), verify)
        return calls, out

    def test_sends_prompt_and_rules_to_n8n(self):
        calls, (status, text) = self.run_loop([{"answer": "ok", "sql": "SELECT 1", "db": "org_db"}])
        self.assertEqual(status, 200)
        self.assertIn("SCHEMA", calls[0]["sql_prompt"])
        self.assertEqual({t["token"] for t in calls[0]["rules"]["tables"]}, {"employees", "schools"})
        self.assertIn("date_of_birth", calls[0]["rules"]["blocked"])

    def test_retries_with_the_error_then_succeeds(self):
        calls, (status, text) = self.run_loop([{"failed": "'X' is not a value of column school_type", "sql": "SELECT bad"},
                                               {"answer": "ok", "sql": "SELECT 1", "db": "org_db"}])
        self.assertEqual(len(calls), 2)
        self.assertIn("is not a value of column school_type", calls[1]["sql_prompt"])
        self.assertEqual(json.loads(text)["answer"], "ok")

    def test_sql_that_misses_the_question_is_retried_then_refused(self):
        calls, (status, text) = self.run_loop([{"answer": "5", "sql": "SELECT 5"}], verify=lambda s: "does not apply the limit")
        self.assertEqual(len(calls), 3)
        self.assertTrue(json.loads(text)["failed"])

    def test_n8n_down_is_reported_not_hidden(self):
        out = ls.answer_via_n8n("q", [], CTX, "Goa", {}, lambda e: (-1, "Connection error"), lambda s: (True, ""))
        self.assertEqual(out[0], -1)

    def test_out_of_scope_passthrough(self):
        _, (status, text) = self.run_loop([{"out_of_scope": True, "answer": "OUT_OF_SCOPE: salary"}])
        self.assertTrue(json.loads(text)["out_of_scope"])


class OllamaHealthCheck(unittest.TestCase):
    def _mock_resp(self, payload=None, json_error=None):
        class _Resp:
            content = b"{}" if payload is not None or json_error is not None else b""

            def raise_for_status(self):
                return None

            def json(self):
                if json_error is not None:
                    raise json_error
                return payload

        return _Resp()

    def test_ready_when_exact_model_installed(self):
        with patch.object(ls, "MODEL", "qwen2.5-coder:7b"), \
             patch.object(ls.requests, "get", return_value=self._mock_resp({"models": [{"name": "qwen2.5-coder:7b"}]})):
            self.assertEqual(ls.check_ollama_ready(), (True, ""))

    def test_ready_when_untagged_matches_latest(self):
        with patch.object(ls, "MODEL", "qwen2.5-coder"), \
             patch.object(ls.requests, "get", return_value=self._mock_resp({"models": [{"name": "qwen2.5-coder:latest"}]})):
            self.assertEqual(ls.check_ollama_ready(), (True, ""))

    def test_reports_missing_model(self):
        with patch.object(ls, "MODEL", "qwen2.5-coder:7b"), \
             patch.object(ls.requests, "get", return_value=self._mock_resp({"models": [{"name": "gemma2:2b"}, {"name": "qwen2.5-coder:14b"}]})):
            ok, msg = ls.check_ollama_ready()
        self.assertFalse(ok)
        self.assertIn("qwen2.5-coder:7b", msg)
        self.assertIn("ollama pull", msg)

    def test_reports_unreachable_ollama(self):
        with patch.object(ls.requests, "get", side_effect=ls.requests.exceptions.ConnectionError("Connection refused")):
            ok, msg = ls.check_ollama_ready()
        self.assertFalse(ok)
        self.assertIn("Ollama", msg)
        self.assertIn(ls.OLLAMA_URL, msg)

    def test_reports_invalid_json(self):
        with patch.object(ls.requests, "get", return_value=self._mock_resp(json_error=ValueError("bad json"))):
            ok, msg = ls.check_ollama_ready()
        self.assertFalse(ok)
        self.assertIn("Ollama", msg)


if __name__ == "__main__":
    unittest.main()
