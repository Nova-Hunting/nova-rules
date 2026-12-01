#!/usr/bin/env python3
"""
Nova Rule Test Runner

This script is the primary tool for functionally testing Nova rules. It is designed to
be run from the command line and offers a flexible way to validate the behavior of
rules against a set of predefined test cases.

The script works by loading test cases from YAML files located in the `tests/`
directory. Each test case defines a prompt and an expected outcome (i.e., whether
a rule should match or not). The script then runs the Nova matching engine against
each prompt and compares the actual outcome with the expected one.

Decision model checks evaluate prompts through a live model only with --decision-testing.
Required decision model checks are otherwise skipped. Optional decision_state supplies
caller context; expected_match: null expects an incomplete live evaluation.

The test runner also supports:
- **Keyword Matching**: The default and most common type of matching.
- **Semantic Matching**: For rules that use semantic vectors for matching.
- **LLM-based Matching**: For rules that require a Large Language Model for
  evaluation. This is an optional feature that can be enabled via the
  command line.

By default, LLM-based evaluation is skipped to avoid the need for API keys in
CI/CD environments. To enable it, use the `--llm-testing` flag and specify an
LLM provider with `--llm-provider`.
"""

import os
import sys
import copy
import argparse
import json
import logging
from typing import Dict, Any, List, Tuple, Optional
import yaml
from colorama import init as colorama_init
from nova.core.parser import NovaRuleFileParser, NovaParserError
from nova.core.matcher import NovaMatcher
from nova.core.rules import NovaRule
from nova.core.decision import NovaEvaluationError
from nova.evaluators.decision.config import DecisionConfig
from nova.evaluators.decision.engine import OMITTED_REASONS
from nova.evaluators.decision.factory import create_decision_evaluator
from nova.evaluators.decision.state import snapshot_state
from nova.utils.config import get_config
from nova.evaluators.base import LLMEvaluator
from nova.evaluators.semantics import DefaultSemanticEvaluator
from nova.evaluators.llm import get_validated_evaluator

# Allow imports from sibling validation package
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "validation"))
from ci_utils import print_pass, print_fail, print_warn, print_skip, print_header, print_summary

# Shared semantic evaluator instance (loaded once, reused across all tests)
_semantic_evaluator = None


def get_semantic_evaluator() -> DefaultSemanticEvaluator:
    """Lazy-load and return a shared semantic evaluator."""
    global _semantic_evaluator
    if _semantic_evaluator is None:
        _semantic_evaluator = DefaultSemanticEvaluator()
    return _semantic_evaluator


def load_test_cases(tests_dir: str) -> List[Dict[str, Any]]:
    """
    Load all YAML test case files from tests_dir.
    Returns flat list of test case dicts with source metadata added.

    Supports both single ``prompt`` and multi ``prompts`` formats.
    A test with ``prompts: [p1, p2]`` is expanded into separate test
    cases named "<name> [1/2]", "<name> [2/2]".
    """
    test_cases = []
    for root, dirs, files in os.walk(tests_dir):
        for fname in sorted(files):
            if fname.endswith((".yaml", ".yml")) and not fname.startswith("."):
                fpath = os.path.join(root, fname)
                with open(fpath, encoding="utf-8") as f:
                    data = yaml.safe_load(f)
                
                if not isinstance(data, dict):
                    raise ValueError(f"{fpath}: test file must be a mapping")
                if "tests" not in data:
                    raise ValueError(f"{fpath}: missing mandatory tests field")
                if not isinstance(data["tests"], list) or not data["tests"]:
                    raise ValueError(f"{fpath}: tests must be a nonempty list")

                rule_file = data.get("rule_file")
                if not isinstance(rule_file, str) or not rule_file.strip():
                    raise ValueError(f"{fpath}: rule_file must be a nonempty string")

                for tc in data["tests"]:
                    if not isinstance(tc, dict):
                        raise ValueError(f"{fpath}: each test must be a mapping")
                    for field in ("name", "rule_name"):
                        if not isinstance(tc.get(field), str) or not tc[field].strip():
                            raise ValueError(f"{fpath}: {field} must be a nonempty string")
                    case = f"{fpath}: {tc['name']}"
                    if "expected_match" not in tc or (
                        tc["expected_match"] is not None and type(tc["expected_match"]) is not bool
                    ):
                        raise ValueError(f"{case}: expected_match must be true, false, or null")
                    if "decision_answers" in tc:
                        raise ValueError(f"{case}: unsupported decision_answers field. Use --decision-testing.")
                    state = tc.get("decision_state")
                    if state is not None and not isinstance(state, (str, list, dict)):
                        raise ValueError(f"{case}: decision_state must be a string, array, or object")
                    if ("prompt" in tc) == ("prompts" in tc):
                        raise ValueError(f"{case}: provide exactly one of prompt or prompts")
                    tc["_rule_file"] = rule_file

                    if "prompt" in tc:
                        prompt = tc["prompt"]
                        if not isinstance(prompt, str) or not (
                            prompt or state is not None
                        ):
                            raise ValueError(f"{case}: prompt must be nonempty or empty with decision_state")
                        test_cases.append(tc)
                    else:
                        prompts = tc["prompts"]
                        if not isinstance(prompts, list) or not prompts or any(
                            not isinstance(prompt, str) or not prompt for prompt in prompts
                        ):
                            raise ValueError(f"{case}: prompts must contain nonempty strings")
                        for i, prompt in enumerate(prompts, 1):
                            expanded = copy.deepcopy(tc)
                            expanded["prompt"] = prompt
                            expanded["name"] = f"{tc['name']} [{i}/{len(prompts)}]"
                            del expanded["prompts"]
                            test_cases.append(expanded)
    return test_cases


def load_rules_from_file(
    rule_file: str, rules_dir: str
) -> Dict[str, NovaRule]:
    """
    Parse a rule file and return a dict of rule_name -> NovaRule.
    """
    fpath = os.path.join(rules_dir, rule_file)
    parser = NovaRuleFileParser()
    rules = parser.parse_file(fpath)
    return {rule.name: rule for rule in rules}


def run_test(
    rule: NovaRule,
    prompt: str,
    expected_match: Optional[bool],
    llm_evaluator: Optional[LLMEvaluator] = None,
    verbose: bool = False,
    *, decision_config: Optional[DecisionConfig] = None, decision_state=None, decision_evaluator=None,
) -> Tuple[str, str]:
    """
    Run a single test case against a rule.

    This function orchestrates the execution of a single test case. It initializes
    the `NovaMatcher` with the appropriate evaluators (keyword, semantic, and
    optionally LLM) and then runs the matcher against the provided prompt.

    The function returns a status string ("pass", "fail", or "skip") and a
    detailed message explaining the outcome. A test is marked as "skip" if it
    depends on a disabled evaluator.

    Args:
        rule: The `NovaRule` object to be tested.
        prompt: The input prompt to test against the rule.
        expected_match: True/False for a completed result, or None for incomplete.
        llm_evaluator: An optional `LLMEvaluator` instance. If provided, LLM-based
                       evaluation will be performed.
        verbose: If `True`, includes additional details in the output message.
        decision_config: Runtime Decision options; disabled by default.
        decision_state: Optional caller-supplied context for the scan.
        decision_evaluator: Shared evaluator for live Decision testing.

    Returns:
        A tuple containing the test status ("pass", "fail", or "skip") and a
        detailed message about the test result.
    """
    if expected_match is not None and type(expected_match) is not bool:
        return "fail", "expected_match must be true, false, or null (incomplete)"
    decision_config = decision_config or DecisionConfig()
    if rule.decision:
        try:
            snapshot_state(prompt, decision_state, max_bytes=decision_config.max_request_bytes)
        except (ValueError, RecursionError, UnicodeError) as error:
            return "fail", f"Invalid Decision input: {error}"

    matcher = NovaMatcher(
        rule,
        semantic_evaluator=get_semantic_evaluator() if rule.semantics else None,
        llm_evaluator=llm_evaluator,
        create_llm_evaluator=False,
        decision_config=decision_config, decision_evaluator=decision_evaluator,
    )
    try:
        result = matcher.check_prompt(prompt, decision_state=decision_state)
        causes = []
    except NovaEvaluationError as error:
        result, causes = error.result, error.causes

    if result.get("evaluation_complete") is False:
        causes = causes or [entry.rsplit(": ", 1)[-1] for entry in result["unresolved"]]
        if causes and set(causes) <= OMITTED_REASONS:
            return "skip", (
                f"required checks were omitted ({', '.join(sorted(set(causes)))}); "
                "enable/configure their evaluators with --decision-testing or --llm-testing"
            )
    else:
        warnings = result.get("debug", {}).get("evaluation_warnings", [])
        if warnings and not rule.decision:
            if llm_evaluator is None and all(
                warning.endswith("requires LLM evaluation, but no LLM evaluator is available.")
                for warning in warnings
            ):
                return "skip", "condition requires LLM evaluation (run with --llm-testing)"
            causes = warnings

    actual_match = None if causes or result.get("evaluation_complete") is False else result["matched"]
    # Build detail string with all available scores
    detail = f"matched={actual_match}, expected={expected_match}"
    if causes:
        detail += f", incomplete={','.join(sorted(set(causes)))}"
    if verbose and result.get("decision_results"):
        detail += f", decision={json.dumps(result['decision_results'], ensure_ascii=False)}"
    if verbose and result.get("matching_keywords"):
        detail += f", keywords={result['matching_keywords']}"
    if verbose and result.get("semantic_scores"):
        sem_parts = []
        for k, v in result["semantic_scores"].items():
            sem_parts.append(f"{k}={v:.3f}")
        detail += f", sem={{{', '.join(sem_parts)}}}"
    if verbose and result.get("llm_scores"):
        llm_parts = []
        for k, v in result["llm_scores"].items():
            llm_parts.append(f"{k}={v:.3f}")
        detail += f", llm={{{', '.join(llm_parts)}}}"

    if actual_match == expected_match:
        return "pass", detail

    return "fail", detail


def run(
    rules_dir: str,
    tests_dir: str,
    verbose: bool = False,
    llm_testing: bool = False,
    llm_provider: Optional[str] = None,
    llm_model: Optional[str] = None,
    decision_testing: bool = False,
    decision_provider: Optional[str] = None,
    decision_model: Optional[str] = None,
    decision_host: Optional[str] = None,
    config: Optional[str] = None,
    **kwargs,
) -> Tuple[int, Dict[str, Any]]:
    """
    Execute the main logic for rule testing.

    This function serves as the main entry point for the test runner. It handles
    the discovery and loading of test cases, initialization of the LLM evaluator
    (if requested), and the iteration over all test cases.

    The function aggregates the results of all test cases and prints a summary
    at the end. It returns an exit code (0 for success, 1 for failure) and a
    dictionary containing the counts of passed, failed, and skipped tests.

    Args:
        rules_dir: The directory containing the `.nov` rule files.
        tests_dir: The directory containing the YAML test case files.
        verbose: If `True`, enables detailed per-test logging.
        llm_testing: If `True`, enables LLM-based evaluation.
        llm_provider: The name of the LLM provider to use (e.g., "openai").
        llm_model: The name of the specific LLM model to use.
        **kwargs: Additional keyword arguments.

    Returns:
        A tuple containing the exit code and a dictionary with the test results.
    """
    llm_evaluator = None
    options = {"enabled": decision_testing}
    options.update({
        key: value
        for key, value in (("provider", decision_provider), ("model", decision_model), ("host", decision_host))
        if value is not None
    })
    try:
        if config:
            get_config(config)
        decision_config = DecisionConfig.resolve(options) if decision_testing else DecisionConfig()
        decision_evaluator = create_decision_evaluator(decision_config) if decision_testing else None
    except (OSError, ValueError, TypeError) as error:
        print_fail(f"Invalid configuration: {error}")
        return 1, {"passed": 0, "failed": 1, "skipped": 0}
    rules_dir = os.path.abspath(rules_dir)
    tests_dir = os.path.abspath(tests_dir)

    if not os.path.isdir(tests_dir):
        print_fail(f"Tests directory not found: {tests_dir}")
        return 1, {"passed": 0, "failed": 1, "skipped": 0}

    if llm_testing:
        args = argparse.Namespace(config=config, llm=llm_provider, model=llm_model)
        unset_config_keys = set()
        try:
            if config:
                from nova.novarun import CONFIG_API_KEY_ENV, apply_config_to_args

                config_keys = {*CONFIG_API_KEY_ENV.values(), "NOVA_LLM_MODEL",
                               "AZURE_OPENAI_ENDPOINT", "OLLAMA_HOST"}
                unset_config_keys = config_keys - os.environ.keys()
                apply_config_to_args(args)
            if not args.llm:
                raise ValueError("specify --llm-provider or configure the LLM provider with --config")
            llm_evaluator = get_validated_evaluator(args.llm, model=args.model, verbose=verbose)
            print_header(f"LLM testing enabled with {args.llm} (model: {args.model or 'default'})")
        except (OSError, ValueError, TypeError) as error:
            print_fail(f"Failed to initialize LLM evaluator: {error}")
            return 1, {"passed": 0, "failed": 1, "skipped": 0}
        finally:
            # Nova's CLI helper exports config defaults for the evaluator factory.
            for key in unset_config_keys:
                os.environ.pop(key, None)

    try:
        test_cases = load_test_cases(tests_dir)
    except (OSError, yaml.YAMLError, ValueError) as error:
        print_fail(f"Cannot load test cases: {error}")
        return 1, {"passed": 0, "failed": 1, "skipped": 0}
    if not test_cases:
        print_warn("No runnable YAML test cases found")
        return 0, {"passed": 0, "failed": 0, "skipped": 0}

    print_header(f"Rule Testing: {len(test_cases)} test case(s)")

    # Cache parsed rule files
    rule_cache: Dict[str, Dict[str, NovaRule]] = {}

    passed = 0
    failed = 0
    skipped = 0

    for tc in test_cases:
        rule_file = tc["_rule_file"]
        rule_name = tc["rule_name"]
        test_name = tc["name"]
        prompt = tc["prompt"]
        expected_match = tc["expected_match"]

        # Load rule file if not cached
        if rule_file not in rule_cache:
            try:
                rule_cache[rule_file] = load_rules_from_file(rule_file, rules_dir)
            except (NovaParserError, FileNotFoundError) as e:
                print_fail(f"{test_name}: Cannot load rule file '{rule_file}': {e}")
                failed += 1
                continue

        # Find the specific rule
        rules_in_file = rule_cache[rule_file]
        if rule_name not in rules_in_file:
            print_fail(
                f"{test_name}: Rule '{rule_name}' not found in '{rule_file}'. "
                f"Available: {', '.join(rules_in_file.keys())}"
            )
            failed += 1
            continue

        rule = rules_in_file[rule_name]
        if "decision_state" in tc and not rule.decision:
            print_fail(f"{test_name}: decision_state requires a rule with typed checks")
            failed += 1
            continue
        try:
            status, detail = run_test(
                rule, prompt, expected_match, llm_evaluator=llm_evaluator, verbose=verbose,
                decision_config=decision_config, decision_state=tc.get("decision_state"),
                decision_evaluator=decision_evaluator,
            )
        except (ValueError, TypeError) as error:
            status, detail = "fail", f"Invalid test input: {error}"

        if status == "skip":
            skipped += 1
            if verbose:
                print_skip(f"{test_name} ({rule_name}): {detail}")
        elif status == "pass":
            passed += 1
            if verbose:
                print_pass(f"{test_name} ({rule_name}): {detail}")
        else:
            failed += 1
            print_fail(f"{test_name} ({rule_name}): {detail}")

    print_summary(passed, failed, skipped, third_label="skipped")
    exit_code = 0 if failed == 0 else 1
    return exit_code, {"passed": passed, "failed": failed, "skipped": skipped}


def main():
    parser = argparse.ArgumentParser(
        description="Run YAML-driven tests against Nova rules, including optional live Decision models."
    )
    parser.add_argument(
        "--rules-dir", default=".",
        help="Path to directory containing .nov rule files (default: current dir)"
    )
    parser.add_argument(
        "--tests-dir", default="tests",
        help="Path to directory containing YAML test case files (default: tests/)"
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true",
        help="Show per-test details including skipped tests"
    )
    parser.add_argument(
        "--llm-testing", action="store_true",
        help="Enable LLM checks (quoted questions) for tests that require them"
    )
    parser.add_argument(
        "--llm-provider", type=str, default=None,
        choices=["openai", "anthropic", "azure", "ollama", "groq", "openrouter"],
        help="Specify the LLM provider to use (e.g., 'openai', 'ollama')"
    )
    parser.add_argument(
        "--llm-model", type=str, default=None,
        help="Specify the model name for the LLM provider"
    )
    parser.add_argument("--decision-testing", action="store_true", help="Enable live decision model checks (noul, choice, score)")
    parser.add_argument("--decision-provider", choices=["openrouter", "ollama"], help="Decision provider")
    parser.add_argument("--decision-model", help="Decision model ID (required for Ollama)")
    parser.add_argument("--decision-host", help="Ollama Decision server URL")
    parser.add_argument("--config", help="Nova configuration file, including API keys")
    args = parser.parse_args()

    colorama_init()
    if not args.llm_testing:
        logging.getLogger("nova.matcher").addFilter(
            lambda record: record.getMessage()
            != "Rule requires LLM evaluation but no evaluator provided and creation disabled."
        )
    exit_code, _ = run(
        args.rules_dir,
        tests_dir=args.tests_dir,
        verbose=args.verbose,
        llm_testing=args.llm_testing,
        llm_provider=args.llm_provider,
        llm_model=args.llm_model,
        decision_testing=args.decision_testing,
        decision_provider=args.decision_provider,
        decision_model=args.decision_model,
        decision_host=args.decision_host,
        config=args.config,
    )
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
