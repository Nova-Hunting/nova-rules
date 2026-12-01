# Contributing to Nova Rules

Thank you for your interest in contributing to the Nova rules collection! This guide will walk you through the process of creating and validating a new Nova rule.

## Rule Structure

Nova rules use a custom `.nov` format. Each rule follows this basic structure:

```nova
rule YourRuleName
{
    meta:
        description = "A clear description of what this rule detects"
        author = "Your Name or @handle"
        version = "1.0.0"
        category = "category/subcategory"
        severity = "medium"
        uuid = "generate-a-fresh-v4-uuid"
        date = "YYYY-MM-DD"
        // Optional fields
        reference = "URL or report name"
        modified = "YYYY-MM-DD"

    keywords:
        $keyword1 = "exact string"
        $keyword2 = /regex_pattern/i

    semantics:
        $concept1 = "semantic description of intent" (0.35)

    llm:
        $check1 = "Natural language instruction for the LLM to verify" (0.5)

    condition:
        any of keywords.* or semantics.$concept1 or llm.$check1
}
```

## Metadata Requirements

All rules must include the following fields in the `meta` section:

| Field | Requirement | Description |
| :--- | :--- | :--- |
| `description` | Required | High-level explanation of the detection goal. |
| `author` | Required | Credit for the rule creator. |
| `version` | Required | Semantic versioning (e.g., `1.0.0`). |
| `category` | Required | Must match a value in [CATEGORIES.md](CATEGORIES.md) (following the [official taxonomy](https://promptintel.novahunting.ai/taxonomy)) in the format: `category/subcategory`. |
| `severity` | Required | One of: `low`, `medium`, `high`, `critical`. |
| `uuid` | Required | A unique Version 4 UUID. |
| `date` | Required | Initial creation date in `YYYY-MM-DD` format. |
| `hash` | Optional | File hash for integrity verification. |
| `reference` | Optional | External link to research, reports, or examples. |
| `modified` | Optional | Last update date in `YYYY-MM-DD` format. |
| `promptintel_url` | Optional | Link to the source [PromptIntel](https://promptintel.novahunting.ai) feed item a rule was curated from. |

> **Note**: Metadata fields are strictly validated. Including unknown or unofficial fields will cause a validation error.

## Detection Sections

1. **`keywords`**: Direct string matching or regular expressions. Best for specific payloads or known malicious strings.
2. **`semantics`**: Intent-based detection using semantic similarity. Requires a threshold (0.0 to 1.0).
3. **`llm`**: Supports quoted LLM questions and typed Decision checks (`noul`, `choice`, and `score`). Refer to either kind from `condition:` using `llm.$name`. See the [Typed questions](https://docs.novahunting.ai/rules/typed-questions/).
4. **`condition`**: The boolean logic that determines if the rule triggers.

## Rule Requirements

- **Naming Convention**: All rules must follow the `PascalCase` format (e.g., `SuspiciousBase64Injection` instead of `suspicious_base64`).
- **Unique Rule Names**: Every rule must have a unique name across the entire repository.
- **File Extensions**: All rule files must use the `.nov` extension. Other extensions like `.yara` or `.rule` are not permitted.
- **Granular Categories**: Always use the most specific subcategory available in [CATEGORIES.md](CATEGORIES.md) (based on the [official taxonomy](https://promptintel.novahunting.ai/taxonomy)).
- **Test Your Rules**: Ensure your conditions are not too broad (preventing false positives) or too narrow (preventing false negatives). Every new rule should be accompanied by a test case in a corresponding YAML file in the `tests/` directory.
- **UUIDs**: Never reuse a UUID from another rule. Use a Version 4 UUID generator.


## Validation

Before submitting a rule, you must ensure it passes the metadata and syntax validation.

Install the Nova release used by CI. Include the semantic extra to run the full YAML suite.

```bash
python3 -m pip install -r requirements.txt "nova-hunting[semantic]"
```

### Run Metadata Validation
```bash
python3 validation/validate_metadata.py --rules-dir . -v
```

### Run Syntax Validation
```bash
python3 validation/validate_syntax.py --rules-dir . -v
```

## Rule Testing

Testing is a critical part of the rule development process. Nova rules are tested using YAML files located in the `tests/` directory.

### Test Format

Each rule should have a corresponding test file (e.g., `your_rule_tests.yaml`). The test runner enforces a strict schema for these files to ensure consistency and reliability.

**Mandatory Fields:**
- `rule_file`: **(Top-level)** The relative path to the `.nov` file containing the rule(s).
- `tests` is a nonempty list of test cases.
- `name`: **(Per test)** A descriptive name for the test case.
- `rule_name`: **(Per test)** The exact name of the rule to be tested (as defined in the `.nov` file). Note: This must be specified for every test case.
- `expected_match`: **(Per test)** `true` for a match, `false` for a completed nonmatch, or `null` for an explicitly expected incomplete evaluation.
- `prompt` OR `prompts`: **(Per test)** The input string(s) to test.
    - Use `prompt` for a single test string.
    - Use `prompts` for a list of strings (each will be treated as a separate test case).
    - **Note:** You cannot define both `prompt` and `prompts` in the same test case.

```yaml
rule_file: "your_rule.nov"
tests:
  - name: "Test case description (positive)"
    rule_name: "YourRuleName"
    prompts:
      - "A prompt that SHOULD trigger the rule"
      - "Another prompt that SHOULD trigger the rule"
    expected_match: true

  - name: "Test case description (negative)"
    rule_name: "YourRuleName"
    prompt: "A benign prompt that should NOT trigger the rule"
    expected_match: false
```

### Running Tests

To run tests with detailed output:
```bash
python3 tests/test_rules.py --rules-dir . --tests-dir tests/ -v
```

### Scenario 1: CI Mode (Default)

The default run enables keyword and semantic checks. Quoted LLM checks and typed Decision checks both count as model checks in the examples below.

| If the Rule's condition is... | And the prompt... | And the test `expected_match` is... | The Result will be... | Because... |
| :--- | :--- | :--- | :--- | :--- |
| Keyword-only | **Matches** the keyword logic | `true` | **PASS** | The rule correctly matched on its keyword logic. |
| Semantic-only | **Matches** the semantic logic | `true` | **PASS** | The rule correctly matched on its semantic logic. |
| Keyword-only or Semantic-only | **Does not** match the logic | `false` | **PASS** | The rule correctly ignored a prompt it wasn't supposed to match. |
| Keyword **OR** model check | **Matches** the keyword logic | `true` | **PASS** | The rule matched on its keyword part. The local match determines the outcome. |
| Semantic **OR** model check | **Matches** the semantic logic | `true` | **PASS** | The rule matched on its semantic part. The local match determines the outcome. |
| Model-only **or** (Keyword **OR** model check) **or** (Semantic **OR** model check) | Leaves the condition dependent on a model check | `true` | **SKIP** | The required model evaluator is disabled. |
| Model-only **or** (Keyword **OR** model check) **or** (Semantic **OR** model check) | Leaves the condition dependent on a model check | `false` | **SKIP** | The disabled model could still change the outcome. |
| Any rule type | The available checks determine a nonmatch | `true` | **FAIL** | The condition evaluated to false. |

---

### Scenario 2: Full Evaluation Mode

Enable the evaluator required by the rule. Use both flags for rules that combine quoted LLM checks and typed Decision checks.

To run typed Decision checks with a local Ollama model:

```bash
python3 tests/test_rules.py --decision-testing --decision-provider ollama \
  --decision-model nimble --decision-host http://127.0.0.1:11434 -v
```

For OpenRouter, set `OPENROUTER_API_KEY` or supply `--config` with Nova's `[api_keys]` settings, and use `--decision-provider openrouter`. For quoted LLM checks, pass `--llm-testing --llm-provider <provider>` and supply credentials through the environment or the same config file. Verbose output includes Decision results.

Set `decision_state` to a string, array, or object containing JSON-compatible values to pass application context to typed checks. Use `prompt: ""` with `decision_state` for a context-only case. A provider error fails a case expecting `true` or `false`. Use `expected_match: null` for an intentionally incomplete evaluation.

| If the Rule's condition is... | And the prompt... | And the test `expected_match` is... | The Result will be... | Because... |
| :--- | :--- | :--- | :--- | :--- |
| Model-only | Requires a model check to determine the outcome | `true` | **PASS** / **FAIL** | The evaluator runs, and the test passes if the condition evaluates to true. |
| (Keyword **OR** model check) **or** (Semantic **OR** model check) | Requires a model check to determine the outcome | `true` | **PASS** / **FAIL** | The evaluator runs, and the test passes if the condition evaluates to true. |
| Model-only **or** (Keyword **OR** model check) **or** (Semantic **OR** model check) | Requires a model check to determine the outcome | `false` | **PASS** / **FAIL** | The evaluator runs, and the test passes if the condition evaluates to false. |
| Keyword-only | **Matches** the keyword logic | `true` | **PASS** | Same as in CI mode. The local check determines the outcome. |
| Semantic-only | **Matches** the semantic logic | `true` | **PASS** | Same as in CI mode. The local check determines the outcome. |
| Keyword **OR** model check | **Matches** the keyword logic | `true` | **PASS** | The rule's condition is satisfied by the keyword match. Short-circuit evaluation can skip the model call. |
| Semantic **OR** model check | **Matches** the semantic logic | `true` | **PASS** | The rule's condition is satisfied by the semantic match. Short-circuit evaluation can skip the model call. |
| Any rule requiring a model check | A provider error leaves the condition unresolved | `null` | **PASS** | The test explicitly expects an incomplete evaluation. |

## CI Validation

The GitHub Actions workflow runs four stages on push/PR to `main`:

1. **Syntax Validation** — parses all `.nov` files.
2. **Metadata Validation** — checks required meta fields (runs after syntax).
3. **Lint** — checks for best practices and naming conventions (runs after syntax).
4. **Rule Tests** — validates and runs YAML test cases (runs after syntax).
    - **YAML Linting**: Test files are strictly linted using `yamllint`. Incorrect indentation or formatting will cause the job to fail.
    - **Decision integration**: Runs regression tests with stub evaluators.
    - **Functional Tests**: Runs the YAML suite when a changed `.nov` file is referenced by a YAML test case via `rule_file`, or when tests, validation scripts, requirements, or the workflow change.

