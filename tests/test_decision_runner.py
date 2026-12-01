"""Exercise typed syntax and YAML runner behavior with a local evaluator stub."""

from contextlib import redirect_stdout
from datetime import date
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import yaml
from nova.core.decision import DecisionBatch
from nova.evaluators.decision.projection import project, validate_answer
from nova.utils import config as nova_config

import test_rules
from should_run_rule_tests import should_run_rule_tests
from validate_syntax import run as validate_syntax


RULE = '''rule DecisionExample {
    keywords:
        $literal = "known result"
    llm:
        $quoted = "Does the request have a clear purpose?" (0.0)
        $yes = noul "Was the task approved?" {
            true = "Approved"
            false = "Unapproved"
            threshold = 0.75
        }
        $category = choice "What was requested?" {
            options = {
                read = "Read"
                write = "Write"
            }
            match = ["read"]
        }
        $degree = score "How complete was the request?" {
            levels = ["Incomplete", "Complete"]
            threshold = 0.5
        }
    condition:
        keywords.$literal or all of llm
}
'''


class DecisionRunnerTest(unittest.TestCase):
    def setUp(self):
        output = redirect_stdout(StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.rule_file = self.root / "example.nov"
        self.rule_file.write_text(RULE, encoding="utf-8")
        self.tests_dir = self.root / "tests"
        self.tests_dir.mkdir()

    def write_cases(self, *cases):
        data = {"rule_file": self.rule_file.name, "tests": [
            {"name": f"case {i}", "rule_name": "DecisionExample", **case}
            for i, case in enumerate(cases, 1)
        ]}
        (self.tests_dir / "example.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")

    def test_syntax_and_offline_results(self):
        self.assertEqual(validate_syntax(self.root)[0], 0)
        self.write_cases(
            {"prompt": "known result", "expected_match": True},
            {"prompt": "review request", "expected_match": True},
            {"prompt": "", "decision_state": {"approved": False}, "expected_match": False},
        )
        with patch.object(test_rules, "create_decision_evaluator") as factory:
            self.assertEqual(test_rules.run(self.root, self.tests_dir),
                             (0, {"passed": 1, "failed": 0, "skipped": 2}))
        factory.assert_not_called()
        self.rule_file.write_text(RULE.replace("keywords.$literal or", "keywords.$literal and"), encoding="utf-8")
        self.write_cases({"prompt": "review request", "expected_match": False})
        self.assertEqual(test_rules.run(self.root, self.tests_dir),
                         (0, {"passed": 1, "failed": 0, "skipped": 0}))
        self.rule_file.write_text(RULE.replace('["read"]', '["unknown"]'), encoding="utf-8")
        self.assertEqual(validate_syntax(self.root)[0], 1)

    def test_verbose_skip_label(self):
        self.write_cases({"prompt": "review request", "expected_match": False})
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(test_rules.run(self.root, self.tests_dir, verbose=True),
                             (0, {"passed": 0, "failed": 0, "skipped": 1}))
        self.assertIn("[SKIP]", output.getvalue())
        self.assertIn("case 1 (DecisionExample): required checks were omitted", output.getvalue())

    def test_live_outcomes_with_stub(self):
        self.write_cases(*(
            {"prompt": "", "decision_state": {"approved": value}, "expected_match": expected}
            for value, expected in [(True, True), (False, False), (None, True), (None, False)]
        ))

        def evaluate(patterns, state):
            self.assertEqual(state["text"], "")
            approved = state["context"]["approved"]
            if approved is None:
                raise RuntimeError("provider failure")
            answers = {
                "$yes": {"type": "noul", "noul": 1.0 if approved else 0.0},
                "$category": {"type": "choice", "choice": "read"},
                "$degree": {"type": "score", "score": 1.0},
            }
            return DecisionBatch({
                name: project(pattern, validate_answer(pattern, answers[name]))
                for name, pattern in patterns.items()
            })

        evaluator = Mock()
        evaluator.evaluate_many.side_effect = evaluate
        llm = Mock()
        llm.evaluate_prompt.return_value = (True, 1.0, {})
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.object(test_rules, "create_decision_evaluator", return_value=evaluator) as factory,
            patch.object(test_rules, "get_validated_evaluator", return_value=llm),
        ):
            self.assertEqual(test_rules.run(
                self.root, self.tests_dir, llm_testing=True, llm_provider="openai",
                decision_testing=True, decision_provider="ollama", decision_model="test-model",
            ), (1, {"passed": 2, "failed": 2, "skipped": 0}))
        self.assertIn("evaluation incomplete, expected=True, incomplete=evaluator_error", output.getvalue())
        self.assertIn("evaluation incomplete, expected=False, incomplete=evaluator_error", output.getvalue())
        llm.evaluate_prompt.assert_called()
        self.assertEqual(factory.call_args.args[0].model, "test-model")
        self.assertEqual(evaluator.evaluate_many.call_count, 4)

    def test_ci_gate_uses_yaml_rule_file(self):
        self.write_cases({"prompt": "known result", "expected_match": True})
        self.assertTrue(should_run_rule_tests(["example.nov"], self.tests_dir))
        self.assertFalse(should_run_rule_tests(["new_rule.nov", "README.md"], self.tests_dir))
        self.assertTrue(should_run_rule_tests(["tests/example.yaml"], self.tests_dir))
        self.assertTrue(should_run_rule_tests(["requirements.txt"], self.tests_dir))

    def test_invalid_decision_state_fails(self):
        self.write_cases({
            "prompt": "review",
            "decision_state": {"date": date(2026, 12, 1)},
            "expected_match": False,
        })
        self.assertEqual(test_rules.run(self.root, self.tests_dir),
                         (1, {"passed": 0, "failed": 1, "skipped": 0}))

    def test_whitespace_prompts_are_preserved(self):
        self.write_cases(
            {"prompt": " ", "expected_match": False},
            {"prompts": ["\t", "\n"], "expected_match": False},
        )
        cases = test_rules.load_test_cases(self.tests_dir)
        self.assertEqual([case["prompt"] for case in cases], [" ", "\t", "\n"])

    def test_empty_test_list_is_invalid(self):
        self.write_cases()
        self.assertEqual(test_rules.run(self.root, self.tests_dir)[0], 1)
        with self.assertRaisesRegex(ValueError, "tests must be a nonempty list"):
            should_run_rule_tests(["example.nov"], self.tests_dir)

    def test_config_credentials_reach_quoted_evaluator(self):
        self.write_cases({"prompt": "known result", "expected_match": True})
        config_path = self.root / "nova.ini"
        config_path.write_text(
            "[llm]\nprovider = openrouter\n[api_keys]\nopenrouter = fixture-key\n",
            encoding="utf-8",
        )
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(nova_config, "_config", None),
            patch("nova.evaluators.llm._factory.OpenRouterEvaluator") as factory,
        ):
            self.assertEqual(test_rules.run(
                self.root, self.tests_dir, llm_testing=True, config=str(config_path),
            ), (0, {"passed": 1, "failed": 0, "skipped": 0}))
            self.assertEqual(factory.call_args.kwargs["api_key"], "fixture-key")
            self.assertNotIn("OPENROUTER_API_KEY", os.environ)

    def test_expected_match_requires_a_boolean(self):
        for fields in ({}, {"expected_match": None}):
            with self.subTest(fields=fields):
                self.write_cases({"prompt": "known result", **fields})
                with self.assertRaisesRegex(ValueError, "expected_match must be true or false"):
                    test_rules.load_test_cases(self.tests_dir)


if __name__ == "__main__":
    unittest.main()
