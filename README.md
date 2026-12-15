# Answer Check

![tests](https://github.com/rcortez056-spec/answer-checker/actions/workflows/tests.yml/badge.svg)

Rule checks for a model's text output, and a cascade that moves to a bigger model only when the cheaper model's answer fails the checks. One Python file, standard library only, no model calls.

## The problem
Cost routers pick a cheap model first. Something has to decide when the cheap answer is not good enough. A check that runs on the output, with rules you wrote, is the cheapest way to decide: if the JSON is malformed, the number is wrong or a required phrase is missing, escalate. If it passes, stop paying.

## What it checks
| Check | Passes when |
|---|---|
| `exact(expected)` | output equals the text (case and spacing ignored by default) |
| `contains(values, mode)` | all (or any) of the phrases appear |
| `not_contains(values)` | none of the phrases appear |
| `regex(pattern)` | the pattern matches |
| `length(min, max)` | the trimmed output is within the length range |
| `number(expected, abs_tol, rel_tol, which)` | the first, last or any number in the text is within tolerance |
| `json_valid()` | JSON can be found in the output: whole text, a code fence, or the first `{...}` or `[...]` block |
| `json_schema(schema)` | that JSON matches a schema (subset, see limits) |

```python
import answer_check as ac

checks = [ac.json_schema({"type": "object", "required": ["total"],
                          "properties": {"total": {"type": "number"}}}),
          ac.not_contains(["as an ai"])]

result = ac.check('```json\n{"total": "1,250"}\n```', checks)
result.passed      # False
result.score       # 0.5  (share of checks that passed)
result.failures    # [CheckResult(name='json_schema', detail="$.total: expected number, got str")]
```

## Cascade
`cascade(prompt, models, checks)` tries models cheapest first and stops at the first output that passes. You pass the model functions, for example a small wrapper around your API client, so this module never touches a network.

```python
r = ac.cascade("What is 6 x 7?",
               [("mini", call_mini), ("haiku", call_haiku), ("full", call_full)],
               [ac.number(42)])
r.winner      # "haiku" if mini failed and haiku passed
r.attempts    # every model tried, its output and its check results
```

## Command line
```
$ python answer_check.py examples/invoice_spec.json examples/bad_output.txt
FAIL json_schema   $.total: expected number, got str; $.currency: 'usd' not in ['USD', 'EUR', 'GBP']; $: unexpected key 'notes'
PASS not_contains
PASS length

FAILED  (2/3 checks)
```
The exit code is 0 on pass and 1 on fail, so it works in a CI step or a shell script. The spec is a JSON file: see `examples/invoice_spec.json`.

## Tests
```
python -m unittest discover -s tests -t .
```
41 tests cover every check, tolerance and edge cases (booleans are not integers, braces inside strings, truncated JSON, a check that raises), the cascade call order, the spec loader and the command line. I also broke the code on purpose in two places to confirm the tests fail when the logic is wrong. CI runs on Python 3.9 to 3.13 and runs the two examples, one of which must fail.

## Honest limits
- **A pass means the output followed your rules, not that it is correct.** A wrong answer in the right format passes. Checks look only at the text, so they cannot catch a fluent, well-formed, false answer.
- **No model is called.** The cascade runs the functions you give it. Nothing here has been run against a live API.
- **The schema validator covers a subset of JSON Schema:** `type`, `enum`, `required`, `properties`, `additionalProperties` (true or false), `items`, `minLength`, `maxLength`, `minimum`, `maximum`, `minItems`, `maxItems`. No `$ref`, `oneOf`, `pattern` or formats. An unsupported `type` raises an error instead of passing silently.
- **JSON extraction is simple.** It tries the whole text, then code fences, then the first balanced block that parses. If the output holds two JSON objects, it takes the first valid one. It does not repair broken JSON.
- **Number extraction is naive.** It reads digits, signs, commas and a simple exponent. It does not understand "forty-two", dates, versions such as 1.2.3 or units.
- **Matching ignores case and spacing, not meaning.** "Paris" and "the French capital" are different strings to it.
- **The cascade tracks no cost.** It does not know prices or token counts. It only reports which models were tried.
- **Checks are only as good as the rules you write.** A rule set that is too loose passes bad output, and one that is too strict wastes money on escalation.

## Planned (not built)
- Cost and token totals in the cascade result.
- A check that compares the output to a reference answer by meaning, using a judge model.
- A `pattern` keyword in the schema validator.

MIT License, Copyright (c) 2026 Ramon Cortez
