"""Answer checker: rule checks on a model's text output, plus escalation.

Pure Python standard library. No model is called and no network is used.
A check looks only at the output text, so it can tell you the output broke a
rule you wrote. It cannot tell you the answer is true or good.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class Result:
    results: List[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def score(self) -> float:
        """Share of checks that passed (1.0 when there are no checks)."""
        if not self.results:
            return 1.0
        return sum(1 for r in self.results if r.passed) / len(self.results)

    @property
    def failures(self) -> List[CheckResult]:
        return [r for r in self.results if not r.passed]


Check = Callable[[str], CheckResult]


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


# ---------------------------------------------------------------- text checks
def exact(expected: str, normalize: bool = True) -> Check:
    def run(out: str) -> CheckResult:
        a, b = (_norm(out), _norm(expected)) if normalize else (out, expected)
        return CheckResult("exact", a == b, "" if a == b else "output differs from expected text")
    return run


def contains(values: Sequence[str], mode: str = "all") -> Check:
    if mode not in ("all", "any"):
        raise ValueError("mode must be 'all' or 'any'")
    if not values:
        raise ValueError("contains needs at least one value")

    def run(out: str) -> CheckResult:
        low = _norm(out)
        found = [v for v in values if _norm(v) in low]
        ok = len(found) == len(values) if mode == "all" else bool(found)
        missing = [v for v in values if v not in found]
        return CheckResult("contains", ok, "" if ok else "missing %s" % missing)
    return run


def not_contains(values: Sequence[str]) -> Check:
    if not values:
        raise ValueError("not_contains needs at least one value")

    def run(out: str) -> CheckResult:
        low = _norm(out)
        hit = [v for v in values if _norm(v) in low]
        return CheckResult("not_contains", not hit, "" if not hit else "found forbidden %s" % hit)
    return run


def regex(pattern: str, flags: int = re.IGNORECASE) -> Check:
    compiled = re.compile(pattern, flags)

    def run(out: str) -> CheckResult:
        ok = compiled.search(out) is not None
        return CheckResult("regex", ok, "" if ok else "no match for %r" % pattern)
    return run


def length(min_chars: int = 0, max_chars: Optional[int] = None) -> Check:
    def run(out: str) -> CheckResult:
        n = len(out.strip())
        if n < min_chars:
            return CheckResult("length", False, "%d chars, minimum %d" % (n, min_chars))
        if max_chars is not None and n > max_chars:
            return CheckResult("length", False, "%d chars, maximum %d" % (n, max_chars))
        return CheckResult("length", True)
    return run


# --------------------------------------------------------------- number check
_NUM = re.compile(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


def extract_numbers(text: str) -> List[float]:
    """Numbers in the text, in order. Commas inside numbers are removed."""
    return [float(m.replace(",", "")) for m in _NUM.findall(text)]


def number(expected: float, abs_tol: float = 0.0, rel_tol: float = 0.0,
           which: str = "last") -> Check:
    if which not in ("first", "last", "any"):
        raise ValueError("which must be 'first', 'last' or 'any'")

    def close(x: float) -> bool:
        return abs(x - expected) <= max(abs_tol, rel_tol * abs(expected))

    def run(out: str) -> CheckResult:
        nums = extract_numbers(out)
        if not nums:
            return CheckResult("number", False, "no number found")
        if which == "any":
            ok, shown = any(close(x) for x in nums), nums
        else:
            pick = nums[0] if which == "first" else nums[-1]
            ok, shown = close(pick), pick
        return CheckResult("number", ok, "" if ok else "got %s, expected %s" % (shown, expected))
    return run


# ----------------------------------------------------------------- JSON checks
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json(text: str) -> Tuple[bool, Any]:
    """Parse JSON from model output: the whole text, a code fence, or the first
    balanced {...} / [...] block. Returns (found, value)."""
    s = text.strip()
    try:
        return True, json.loads(s)
    except ValueError:
        pass
    for block in _FENCE.findall(text):
        try:
            return True, json.loads(block.strip())
        except ValueError:
            continue
    for i, ch in enumerate(text):
        if ch in "{[":
            close = "}" if ch == "{" else "]"
            depth, in_str, esc = 0, False, False
            for j in range(i, len(text)):
                c = text[j]
                if in_str:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == '"':
                        in_str = False
                    continue
                if c == '"':
                    in_str = True
                elif c == ch:
                    depth += 1
                elif c == close:
                    depth -= 1
                    if depth == 0:
                        try:
                            return True, json.loads(text[i:j + 1])
                        except ValueError:
                            break
            continue
    return False, None


def json_valid() -> Check:
    def run(out: str) -> CheckResult:
        ok, _ = extract_json(out)
        return CheckResult("json_valid", ok, "" if ok else "no valid JSON found")
    return run


_TYPES = {
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def validate_schema(value: Any, schema: Dict, path: str = "$") -> List[str]:
    """Check a value against a small JSON Schema subset. Returns error strings.

    Supported: type, enum, required, properties, additionalProperties (bool),
    items, minLength, maxLength, minimum, maximum, minItems, maxItems.
    """
    errors: List[str] = []
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        for name in types:
            if name not in _TYPES:
                raise ValueError("unsupported type in schema: %s" % name)
        if not any(_TYPES[name](value) for name in types):
            return ["%s: expected %s, got %s" % (path, "/".join(types), type(value).__name__)]
    if "enum" in schema and value not in schema["enum"]:
        errors.append("%s: %r not in %s" % (path, value, schema["enum"]))
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append("%s: shorter than %d" % (path, schema["minLength"]))
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append("%s: longer than %d" % (path, schema["maxLength"]))
    if _TYPES["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append("%s: %s below minimum %s" % (path, value, schema["minimum"]))
        if "maximum" in schema and value > schema["maximum"]:
            errors.append("%s: %s above maximum %s" % (path, value, schema["maximum"]))
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append("%s: fewer than %d items" % (path, schema["minItems"]))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append("%s: more than %d items" % (path, schema["maxItems"]))
        if "items" in schema:
            for i, item in enumerate(value):
                errors += validate_schema(item, schema["items"], "%s[%d]" % (path, i))
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append("%s: missing required '%s'" % (path, key))
        props = schema.get("properties", {})
        for key, sub in props.items():
            if key in value:
                errors += validate_schema(value[key], sub, "%s.%s" % (path, key))
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errors.append("%s: unexpected key '%s'" % (path, key))
    return errors


def json_schema(schema: Dict) -> Check:
    def run(out: str) -> CheckResult:
        ok, value = extract_json(out)
        if not ok:
            return CheckResult("json_schema", False, "no valid JSON found")
        errs = validate_schema(value, schema)
        return CheckResult("json_schema", not errs, "; ".join(errs[:3]))
    return run


# --------------------------------------------------------------------- running
def check(output: str, checks: Sequence[Check]) -> Result:
    """Run every check. A check that raises counts as failed, with the error."""
    res = Result()
    for c in checks:
        try:
            res.results.append(c(output))
        except Exception as exc:  # a broken check must not hide the others
            res.results.append(CheckResult("error", False, "%s: %s" % (type(exc).__name__, exc)))
    return res


@dataclass
class Attempt:
    model: str
    output: str
    result: Result


@dataclass
class CascadeResult:
    attempts: List[Attempt]

    @property
    def passed(self) -> bool:
        return bool(self.attempts) and self.attempts[-1].result.passed

    @property
    def winner(self) -> Optional[str]:
        return self.attempts[-1].model if self.passed else None


def cascade(prompt: str, models: Sequence[Tuple[str, Callable[[str], str]]],
            checks: Sequence[Check]) -> CascadeResult:
    """Try models cheapest first and stop at the first output that passes.

    `models` is a list of (name, function) pairs. You supply the functions,
    for example a wrapper around an API call. This module never calls a model.
    """
    if not models:
        raise ValueError("at least one model is required")
    attempts: List[Attempt] = []
    for name, fn in models:
        out = fn(prompt)
        res = check(out, checks)
        attempts.append(Attempt(name, out, res))
        if res.passed:
            break
    return CascadeResult(attempts)


# ------------------------------------------------------------------- spec / CLI
def checks_from_spec(spec: Dict) -> List[Check]:
    """Build checks from a JSON-style spec: {"checks": [{"type": ..., ...}]}."""
    out: List[Check] = []
    for item in spec.get("checks", []):
        t = item.get("type")
        if t == "exact":
            out.append(exact(item["expected"], item.get("normalize", True)))
        elif t == "contains":
            out.append(contains(item["values"], item.get("mode", "all")))
        elif t == "not_contains":
            out.append(not_contains(item["values"]))
        elif t == "regex":
            out.append(regex(item["pattern"]))
        elif t == "length":
            out.append(length(item.get("min", 0), item.get("max")))
        elif t == "number":
            out.append(number(item["expected"], item.get("abs_tol", 0.0),
                              item.get("rel_tol", 0.0), item.get("which", "last")))
        elif t == "json_valid":
            out.append(json_valid())
        elif t == "json_schema":
            out.append(json_schema(item["schema"]))
        else:
            raise ValueError("unknown check type: %r" % t)
    return out


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Check a model output against a JSON spec.")
    p.add_argument("spec", help="JSON file with a 'checks' list")
    p.add_argument("output", nargs="?", help="text file with the model output (default: stdin)")
    args = p.parse_args(argv)
    with open(args.spec, encoding="utf-8") as f:
        checks = checks_from_spec(json.load(f))
    if args.output:
        with open(args.output, encoding="utf-8") as f:
            text = f.read()
    else:
        text = sys.stdin.read()
    res = check(text, checks)
    for r in res.results:
        print("%s %-13s %s" % ("PASS" if r.passed else "FAIL", r.name, r.detail))
    print("\n%s  (%d/%d checks)" % ("PASSED" if res.passed else "FAILED",
                                   sum(1 for r in res.results if r.passed), len(res.results)))
    return 0 if res.passed else 1


if __name__ == "__main__":
    sys.exit(main())
