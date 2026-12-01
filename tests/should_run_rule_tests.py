"""Decide whether a CI change needs the YAML-driven rule suite."""

import os
import subprocess
import sys

from test_rules import load_test_cases


def should_run_rule_tests(changed_paths, tests_dir="tests"):
    if any(
        path.startswith(("tests/", "validation/"))
        or path in {"requirements.txt", ".github/workflows/validate-rules.yml"}
        for path in changed_paths
    ):
        return True

    changed_rules = {path for path in changed_paths if path.endswith(".nov")}
    return bool(changed_rules) and any(
        os.path.relpath(case["_rule_file"]) in changed_rules
        for case in load_test_cases(tests_dir)
    )


if __name__ == "__main__":
    diff = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", sys.argv[1], "HEAD", "--"],
        capture_output=True,
        check=False,
    )
    if diff.returncode:
        print("Could not compare Git revisions. Running the full rule suite.", file=sys.stderr)
        run_tests = True
    else:
        run_tests = should_run_rule_tests(os.fsdecode(diff.stdout).split("\0"))
    print(str(run_tests).lower())
