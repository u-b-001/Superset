"""The n8n Code nodes (n8n_nodes/*.js) must produce exactly what the Python rules produce. Needs `node`."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for p in (ROOT, HERE):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from ai_integration import local_sql as ls  # noqa: E402
from ai_integration.test_local_sql import CTX  # noqa: E402

NODE = shutil.which("node")


def run_node(script: str, scenario: dict):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(scenario, f)
    out = subprocess.run([NODE, str(HERE / "n8n_nodes" / "run_node.js"), str(HERE / "n8n_nodes" / script), f.name],
                         capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class N8nNodes(unittest.TestCase):
    def prepare(self, model_reply: str):
        rules = ls.n8n_rules(CTX)
        return run_node("prepare_sql.js", {"nodes": {"Build Prompt": {"rules": rules, "question": "q"}},
                                           "input": [{"json": {"response": model_reply}}]})[0]["json"]

    def test_same_sql_as_python(self):
        for reply in ("DATABASE: employee_db\nSELECT COUNT(*) FROM employees WHERE gender <> 'male' AND gender IN ('female','Male')",
                      "DATABASE: org_db\n```sql\nSELECT COUNT(*) FROM goa.schools s WHERE s.school_type = 'govt school'\n```",
                      "SELECT school_type, COUNT(*) FROM schools GROUP BY school_type",
                      "DATABASE: org_db\nSELECT COUNT(*) FROM schools WHERE school_name ilike '%test%'"):
            js = self.prepare(reply)
            self.assertTrue(js["ok"], js)
            _, _, _ = ls.parse_model_output(reply)
            _, sql, _ = ls.parse_model_output(reply)
            sql, err = ls.normalize_predicates(sql, CTX)
            self.assertEqual(err, "")
            self.assertEqual(js["sql"], ls.expand_tables(sql, CTX), reply)

    def test_routes_to_right_database(self):
        self.assertEqual(self.prepare("SELECT COUNT(*) FROM schools")["db"], "org_db")
        self.assertEqual(self.prepare("SELECT COUNT(*) FROM employees")["db"], "employee_db")

    def test_invented_value_is_sent_back_with_valid_values(self):
        js = self.prepare("SELECT COUNT(*) FROM schools WHERE school_type = 'State Govt School'")
        self.assertFalse(js["ok"])
        self.assertIn("not a value of column school_type", js["failed"])
        self.assertIn("Govt School", js["failed"])

    def test_unsafe_sql_and_sensitive_columns_blocked(self):
        self.assertFalse(self.prepare("DELETE FROM employees")["ok"])
        self.assertFalse(self.prepare("SELECT date_of_birth FROM employees")["ok"])
        self.assertFalse(self.prepare("SELECT 1; SELECT 2")["ok"])

    def test_out_of_scope_passthrough(self):
        js = self.prepare("OUT_OF_SCOPE: salary is not available")
        self.assertTrue(js["out_of_scope"])
        self.assertIn("salary", js["answer"])

    def test_row_queries_get_a_limit(self):
        self.assertIn("LIMIT 100", self.prepare("SELECT school_name FROM schools")["sql"])

    def test_answer_text_matches_python(self):
        def fmt(rows, cols):
            items = [{"json": dict(zip(cols, r))} for r in rows] or [{"json": {}}]
            return run_node("format_answer.js", {"nodes": {"Prepare SQL": {"sql": "S", "db": "d"}}, "input": items})[0]["json"]["answer"]
        for rows, cols in (([(1234,)], ["count"]), ([], ["count"]), ([("A", 5), ("B", 7)], ["t", "count"]),
                           ([("x", "y")] * 3, ["school_name", "school_type"])):
            py = ls.format_rows("q", rows, cols)
            self.assertEqual(fmt([[str(v) if isinstance(v, int) else v for v in r] for r in rows], cols), py)


if __name__ == "__main__":
    unittest.main()
