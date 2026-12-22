"""Regression tests: question shape (rows, numeric limits, negation) must never get a chart number."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "ai_integration"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from ai_integration.question_intent import analyze_intent, assess, verify_sql_matches_intent  # noqa: E402


class IntentAnalysis(unittest.TestCase):
    def test_list_requests_are_rows(self):
        for q in ("give me the list of employees who are less than the age of 18 years?",
                  "who are the female teachers?", "list all schools", "names of all schools"):
            self.assertTrue(analyze_intent(q).asks_for_rows, q)

    def test_aggregates_are_not_rows(self):
        for q in ("how many male regular teachers are there?", "list the number of schools by type",
                  "show me gender wise distribution", "which school has the most teachers",
                  "show the trend of schools onboarded", "percentage of female teachers"):
            self.assertFalse(analyze_intent(q).asks_for_rows, q)

    def test_numeric_limits_and_direction(self):
        c = analyze_intent("employees less than the age of 18 years").numeric
        self.assertEqual((c[0].op, c[0].value), ("<", 18.0))
        self.assertEqual(analyze_intent("teachers with more than 10 years of experience").numeric[0].op, ">")
        self.assertEqual(analyze_intent("between 20 and 30").numeric[0].op, "between")
        self.assertEqual(len(analyze_intent("employees aged between 20 and 30").numeric), 1)

    def test_time_windows_are_not_numeric_limits(self):
        for q in ("how many schools onboarded over the last 3 months", "schools onboarded in the last 5 years"):
            self.assertFalse(analyze_intent(q).numeric, q)

    def test_negation_but_not_non_prefix(self):
        self.assertTrue(analyze_intent("how many employees are not male").negations)
        self.assertTrue(analyze_intent("how many employees except teachers").negations)
        self.assertFalse(analyze_intent("non-regular teachers count").negations)

    def test_sql_verification(self):
        i = analyze_intent("how many employees have more than 10 years of experience")
        self.assertIsNone(verify_sql_matches_intent(i, "SELECT COUNT(*) FROM e WHERE yrs > 10"))
        self.assertIsNotNone(verify_sql_matches_intent(i, "SELECT COUNT(*) FROM e"))
        self.assertIsNotNone(verify_sql_matches_intent(i, "SELECT COUNT(*) FROM e WHERE yrs < 10"))
        self.assertIsNotNone(verify_sql_matches_intent(i, ""))
        n = analyze_intent("how many employees are not male")
        self.assertIsNone(verify_sql_matches_intent(n, "SELECT COUNT(*) FROM e WHERE gender <> 'MALE'"))
        self.assertIsNotNone(verify_sql_matches_intent(n, "SELECT COUNT(*) FROM e WHERE gender = 'MALE'"))

    def test_text_search_parsing_and_sql_verification(self):
        t1 = analyze_intent("how many schools are there which have test word in their name")
        self.assertEqual(len(t1.text_searches), 1)
        self.assertEqual((t1.text_searches[0].pattern, t1.text_searches[0].mode, t1.text_searches[0].target_words),
                         ("test", "contains", ["name"]))
        self.assertTrue(t1.needs_sql_filter)
        self.assertIsNone(verify_sql_matches_intent(t1, "SELECT COUNT(*) FROM schools WHERE UPPER(TRIM(CAST(school_name AS TEXT))) LIKE '%TEST%'"))
        self.assertIsNotNone(verify_sql_matches_intent(t1, "SELECT COUNT(*) FROM schools WHERE status != 'test'"))
        self.assertIsNotNone(verify_sql_matches_intent(t1, "SELECT COUNT(*) FROM schools"))

        t2 = analyze_intent("how many schools contain 'demo' in their name")
        self.assertEqual((t2.text_searches[0].pattern, t2.text_searches[0].mode), ("demo", "contains"))

        t3 = analyze_intent("how many schools whose name starts with st")
        self.assertEqual((t3.text_searches[0].pattern, t3.text_searches[0].mode, t3.text_searches[0].target_words),
                         ("st", "starts_with", ["name"]))
        self.assertIsNone(verify_sql_matches_intent(t3, "SELECT COUNT(*) FROM schools WHERE UPPER(school_name) LIKE 'ST%'"))
        self.assertIsNotNone(verify_sql_matches_intent(t3, "SELECT COUNT(*) FROM schools WHERE UPPER(school_name) LIKE '%ST%'"))

        t4 = analyze_intent("how many schools named 'abc'")
        self.assertEqual((t4.text_searches[0].pattern, t4.text_searches[0].target_words), ("abc", ["name"]))

        # Must NOT misfire on out-of-schema attribute phrases or ordinary prepositions
        self.assertFalse(analyze_intent("how many employees are there who are single and have atleast one child").text_searches)
        self.assertFalse(analyze_intent("how many teachers have phd degree").text_searches)
        self.assertFalse(analyze_intent("how many teachers with experience in primary schools").text_searches)

    def test_group_condition_intent_and_sql_verification(self):
        i_eq = analyze_intent("how many schools are there in which male to female employee ratio are equal")
        self.assertEqual(i_eq.group_condition, "equal")
        self.assertEqual(i_eq.kind, "count")
        self.assertTrue(i_eq.needs_sql_filter)

        i_approx = analyze_intent("how many schools are there in which male to female employee ratio are near equal")
        self.assertEqual(i_approx.group_condition, "approx_equal")
        self.assertEqual(i_approx.kind, "count")
        self.assertTrue(i_approx.needs_sql_filter)
        self.assertIsNone(verify_sql_matches_intent(
            i_approx,
            "SELECT COUNT(*) FROM (SELECT associated_school FROM employees GROUP BY associated_school "
            "HAVING COUNT(*) FILTER (WHERE gender = 'MALE') > 0 AND COUNT(*) FILTER (WHERE gender = 'FEMALE') > 0 "
            "AND ABS(COUNT(*) FILTER (WHERE gender = 'MALE') - COUNT(*) FILTER (WHERE gender = 'FEMALE')) <= 1) sub",
        ))
        self.assertIsNone(verify_sql_matches_intent(
            i_approx,
            "SELECT COUNT(*) FROM (SELECT associated_school FROM employees GROUP BY associated_school "
            "HAVING (COUNT(*) FILTER (WHERE gender = 'MALE')::float / NULLIF(COUNT(*) FILTER (WHERE gender = 'FEMALE'), 0)) BETWEEN 0.9 AND 1.1) sub",
        ))
        self.assertIsNotNone(verify_sql_matches_intent(i_approx, "SELECT gender, COUNT(*) FROM employees GROUP BY gender"))
        self.assertIsNotNone(verify_sql_matches_intent(i_eq, "SELECT COUNT(*) FROM employees"))
        self.assertIsNotNone(verify_sql_matches_intent(i_eq, "SELECT gender, COUNT(*) FROM employees GROUP BY gender"))
        self.assertIsNone(verify_sql_matches_intent(
            i_eq,
            "SELECT COUNT(*) FROM (SELECT associated_school FROM employees GROUP BY associated_school "
            "HAVING COUNT(*) FILTER (WHERE gender = 'MALE') = COUNT(*) FILTER (WHERE gender = 'FEMALE') "
            "AND COUNT(*) FILTER (WHERE gender = 'MALE') > 0) sub",
        ))

        i_cmp = analyze_intent("how many schools have more female employees than male employees")
        self.assertEqual(i_cmp.group_condition, "comparative")
        self.assertEqual(i_cmp.kind, "count")
        self.assertIsNotNone(verify_sql_matches_intent(i_cmp, "SELECT gender, COUNT(*) FROM employees GROUP BY gender"))
        self.assertIsNone(verify_sql_matches_intent(
            i_cmp,
            "SELECT COUNT(*) FROM (SELECT associated_school FROM employees GROUP BY associated_school "
            "HAVING COUNT(*) FILTER (WHERE gender = 'FEMALE') > COUNT(*) FILTER (WHERE gender = 'MALE')) sub",
        ))

        # Must NOT falsely trigger on ordinary overall ratio, comparisons, numeric limits, or text searches
        for q_plain in (
            "male to female ratio of employees",
            "compare primary vs secondary schools",
            "gender wise bifurcation of employees",
            "how many employees have more than 10 years of experience",
            "how many schools are there which have test word in their name",
            "how many male regular teachers are there",
        ):
            self.assertEqual(analyze_intent(q_plain).group_condition, "", q_plain)


class PipelineNeverGuesses(unittest.TestCase):
    def tearDown(self):
        # these tests warm query/value caches from the live database; other suites expect them cold
        from ai_integration import chart_engine, term_check
        from ai_integration.dynamic_catalog import dynamic_catalog as cat
        from ai_integration import schema_grounding
        schema_grounding._index = schema_grounding.SchemaCapabilityIndex()
        term_check._vocab_cache = (-1.0, set())
        chart_engine._QUERY_CACHE.clear()
        term_check._found_cache.clear()
        for name in ("_sql_cache", "_values_cache", "_computed_cache"):
            getattr(cat, name).clear()

    def _run(self, q):
        from ai_integration import query_pipeline as qp
        from ai_integration.guardrails import GuardrailResult
        safe = GuardrailResult(True, "test", "safe", None, "stub", "model")
        with patch.object(qp.guardrail, "evaluate", return_value=safe):
            return qp.run_query_pipeline(q, stats_state=qp.default_stats_state(), n8n_max_attempts=1)["payload"]

    def test_list_question_never_gets_a_chart_total(self):
        # "age" is not a column, so this is declined, and 21,167 (Total Employees) is never shown
        p = self._run("give me the list of employees who are less than the age of 18 years?")
        self.assertTrue(p.get("guardrail_blocked"))
        self.assertNotIn("21,167", p["answer"])
        self.assertIsNone(p.get("extracted_metric"))

    def test_list_answered_with_a_bare_total_is_rejected(self):
        from ai_integration import query_pipeline as qp
        with patch.object(qp, "SQL_BACKEND", "n8n_only"), patch.object(qp, "call_n8n_with_retry", return_value=(200, '{"answer":"There are 9,000.","sql":"SELECT COUNT(*) FROM goa.employees"}')):
            p = self._run("list all the female teachers")
        self.assertEqual(p.get("category"), "unverified_answer")

    def test_unsupported_numeric_field_is_declined(self):
        p = self._run("how many employees are younger than 18?")
        self.assertTrue(p.get("guardrail_blocked"))

    def test_unverifiable_sql_answer_is_rejected(self):
        from ai_integration import query_pipeline as qp
        with patch.object(qp, "SQL_BACKEND", "n8n_only"), patch.object(qp, "call_n8n_with_retry", return_value=(200, '{"answer":"1,234","sql":"SELECT COUNT(*) FROM goa.employees"}')):
            p = self._run("how many employees are not male?")
        self.assertEqual(p.get("category"), "unverified_answer")
        self.assertNotIn("1,234", p["answer"])

    def test_verified_sql_answer_is_accepted(self):
        from ai_integration import query_pipeline as qp
        body = '{"answer":"There are 9,000 employees who are not male.","sql":"SELECT COUNT(*) FROM goa.employees WHERE gender <> \'MALE\'","db":"employee_db"}'
        with patch.object(qp, "SQL_BACKEND", "n8n_only"), patch.object(qp, "call_n8n_with_retry", return_value=(200, body)):
            p = self._run("how many employees are not male?")
        self.assertFalse(p.get("guardrail_blocked"))
        self.assertIn("9,000", p["answer"])


if __name__ == "__main__":
    unittest.main()
