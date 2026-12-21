"""Follow-up questions keep the context of the previous question."""
import unittest

try:
    from ai_integration.context_resolver import resolve_followup_question, _previous_subject_phrase
except ImportError:  # run from inside ai_integration/
    from context_resolver import resolve_followup_question, _previous_subject_phrase

PREV = [{"role": "user", "content": "how many schools are there which have test word in their name"},
        {"role": "assistant", "content": "There are 8 records."}]


class FollowupContext(unittest.TestCase):
    def test_subject_phrase(self):
        self.assertEqual(_previous_subject_phrase(PREV[0]["content"]), "schools which have test word in their name")

    def test_of_them_keeps_previous_condition(self):
        r = resolve_followup_question("how many of them are government schools?", PREV)
        self.assertIn("schools which have test word in their name", r.resolved_question)
        self.assertIn("government", r.resolved_question)

    def test_list_them(self):
        r = resolve_followup_question("list them", PREV)
        self.assertEqual(r.resolved_question, "list the schools which have test word in their name")

    def test_what_about_keeps_question_kind(self):
        r = resolve_followup_question("what about aided schools?", PREV)
        self.assertTrue(r.resolved_question.startswith("how many"))

    def test_standalone_question_untouched(self):
        r = resolve_followup_question("how many teachers are there", PREV)
        self.assertEqual(r.resolved_question, "how many teachers are there")


if __name__ == "__main__":
    unittest.main()
