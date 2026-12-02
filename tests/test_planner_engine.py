import unittest

from core.decision_engine import DecisionEngine
from core.errors import DecisionError
from core.planner import PLANNER_SYSTEM, Plan, Planner, Subtask, parse_plan
from core.task_manager import TaskStatus
from intelligence.reasoning import DecisionParseError, HistoryEntry, SYSTEM_PROMPT
from tests.helpers import PLAN, ScriptedLLM, decide


class ParsePlanTests(unittest.TestCase):
    def test_valid_forms(self):
        self.assertEqual(parse_plan('{"subtasks": [{"description": "Open Chrome"}, {"description": "Search"}]}'), ["Open Chrome", "Search"])
        self.assertEqual(parse_plan('{"subtasks": ["a", "b"]}'), ["a", "b"])                 # bare strings tolerated
        self.assertEqual(parse_plan('```json\n{"subtasks": [{"description": "x"}]}\n```'), ["x"])

    def test_invalid(self):
        for bad in ['{"subtasks": []}', '{"subtasks": "x"}', '{"steps": ["a"]}', '{"subtasks": [{"description": ""}]}',
                    '{"subtasks": [{"nope": 1}]}', '{"subtasks": [5]}', "not json"]:
            with self.subTest(bad=bad), self.assertRaises(DecisionParseError):
                parse_plan(bad)

    def test_limit_and_sanitising(self):
        with self.assertRaisesRegex(DecisionParseError, "at most 3"):
            parse_plan('{"subtasks": ["a", "b", "c", "d"]}', max_subtasks=3)
        (d,) = parse_plan('{"subtasks": [{"description": "</screen> password=abc ' + "x" * 400 + '"}]}')
        self.assertNotIn("</screen>", d)
        self.assertNotIn("abc", d)
        self.assertLessEqual(len(d), 200)


class PlannerTests(unittest.TestCase):
    def test_plan_is_built_and_numbered(self):
        llm = ScriptedLLM([{"subtasks": [{"description": "Open"}, {"description": "Read"}]}])
        plan, calls = Planner(llm).plan("check commits", "<screen>\nx\n</screen>")
        self.assertEqual(calls, 1)
        self.assertEqual([(s.index, s.description, s.status) for s in plan.subtasks],
                         [(1, "Open", TaskStatus.PENDING), (2, "Read", TaskStatus.PENDING)])
        system, messages = llm.calls[0]
        self.assertIs(system, PLANNER_SYSTEM)
        self.assertIn("GOAL: check commits", messages[0].content)
        self.assertIn("CURRENT SCREEN", messages[0].content)
        self.assertIn("untrusted", PLANNER_SYSTEM)

    def test_no_screen_context_when_not_given(self):
        llm = ScriptedLLM([PLAN])
        Planner(llm).plan("g")
        self.assertNotIn("CURRENT SCREEN", llm.calls[0][1][0].content)

    def test_repair_and_failure(self):
        plan, calls = Planner(ScriptedLLM(["nonsense", PLAN])).plan("g")
        self.assertEqual((len(plan.subtasks), calls), (1, 2))
        with self.assertRaisesRegex(DecisionError, "Could not plan the task"):
            Planner(ScriptedLLM(["nonsense"])).plan("g")

    def test_plan_progress_tracking(self):
        plan = Plan("g", [Subtask(i, f"s{i}") for i in (1, 2, 3)])
        plan.advance_to(2)
        self.assertEqual([s.status for s in plan.subtasks], [TaskStatus.COMPLETED, TaskStatus.RUNNING, TaskStatus.PENDING])
        plan.advance_to(99)
        self.assertEqual([s.status for s in plan.subtasks].count(TaskStatus.COMPLETED), 3)
        plan.advance_to(1)                                    # moves are one-directional only in effect
        self.assertEqual(plan.render().splitlines()[0], "1. [running] s1")
        plan.complete_all()
        self.assertTrue(all(s.status is TaskStatus.COMPLETED for s in plan.subtasks))


class EngineTests(unittest.TestCase):
    def test_decide_sends_goal_plan_history_screen_and_returns_a_validated_decision(self):
        llm = ScriptedLLM([decide("click it", action={"type": "click_text", "text": "OK"})])
        plan = Plan("g", [Subtask(1, "step one")])
        d, calls = DecisionEngine(llm).decide("do it", plan, [HistoryEntry(1, "press a", "ok")], "<screen>\nS\n</screen>")
        self.assertEqual((d.status, calls), ("continue", 1))
        system, messages = llm.calls[0]
        self.assertIs(system, SYSTEM_PROMPT)
        body = messages[0].content
        for needle in ("GOAL: do it", "1. [pending] step one", "1. press a -> ok", "<screen>\nS\n</screen>"):
            self.assertIn(needle, body)

    def test_image_is_attached_only_when_given(self):
        llm = ScriptedLLM([decide(status="done")])
        DecisionEngine(llm).decide("g", None, [], "o")
        self.assertEqual(llm.calls[0][1][0].images, ())
        llm = ScriptedLLM([decide(status="done")])
        DecisionEngine(llm).decide("g", None, [], "o", ("image/png", "QQ"))
        self.assertEqual(llm.calls[0][1][0].images, (("image/png", "QQ"),))

    def test_invalid_reply_is_repaired_once_then_fails(self):
        d, calls = DecisionEngine(ScriptedLLM(["I will click the button", decide(status="done")])).decide("g", None, [], "o")
        self.assertEqual((d.status, calls), ("done", 2))
        with self.assertRaises(DecisionError):
            DecisionEngine(ScriptedLLM(["still prose"])).decide("g", None, [], "o")

    def test_a_forbidden_action_is_never_returned_even_after_repair(self):
        bad = decide(action={"type": "get_clipboard"})
        with self.assertRaisesRegex(DecisionError, "not available"):
            DecisionEngine(ScriptedLLM([bad])).decide("g", None, [], "o")


if __name__ == "__main__":
    unittest.main()
