import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

import answer_check as ac

ROOT = os.path.dirname(os.path.dirname(__file__))


class TextCheckTests(unittest.TestCase):
    def test_exact_ignores_case_and_spacing_by_default(self):
        self.assertTrue(ac.exact("Paris")("  paris \n").passed)
        self.assertFalse(ac.exact("Paris")("Paris, France").passed)

    def test_exact_can_be_strict(self):
        self.assertFalse(ac.exact("Paris", normalize=False)("paris").passed)

    def test_contains_all_and_any(self):
        out = "Refunds take 5 business days."
        self.assertTrue(ac.contains(["refunds", "5 business days"])(out).passed)
        r = ac.contains(["refunds", "weekend"])(out)
        self.assertFalse(r.passed)
        self.assertIn("weekend", r.detail)
        self.assertTrue(ac.contains(["weekend", "refunds"], mode="any")(out).passed)
        self.assertFalse(ac.contains(["weekend", "holiday"], mode="any")(out).passed)

    def test_contains_validates_arguments(self):
        with self.assertRaises(ValueError):
            ac.contains([])
        with self.assertRaises(ValueError):
            ac.contains(["x"], mode="most")

    def test_not_contains(self):
        self.assertTrue(ac.not_contains(["as an ai"])("Sure, here you go").passed)
        r = ac.not_contains(["as an ai"])("As an AI, I think so")
        self.assertFalse(r.passed)
        self.assertIn("as an ai", r.detail)
        with self.assertRaises(ValueError):
            ac.not_contains([])

    def test_regex(self):
        self.assertTrue(ac.regex(r"^\d{4}-\d{2}-\d{2}$")("2026-12-15").passed)
        self.assertFalse(ac.regex(r"^\d{4}$")("12345").passed)

    def test_length_bounds(self):
        self.assertTrue(ac.length(3, 10)("hello").passed)
        self.assertFalse(ac.length(3, 10)("hi").passed)
        self.assertFalse(ac.length(0, 4)("hello").passed)
        self.assertTrue(ac.length(min_chars=1)("x" * 5000).passed)
        self.assertFalse(ac.length(min_chars=1)("   ").passed)


class NumberTests(unittest.TestCase):
    def test_extract_numbers(self):
        self.assertEqual(ac.extract_numbers("Total: $1,250.50 on 3 items"), [1250.5, 3.0])
        self.assertEqual(ac.extract_numbers("-4 and 2.5e2"), [-4.0, 250.0])
        self.assertEqual(ac.extract_numbers("no digits"), [])

    def test_last_number_by_default(self):
        self.assertTrue(ac.number(42)("Let me compute 6 times 7. The answer is 42").passed)
        self.assertFalse(ac.number(42)("The answer is 42, not 7").passed)

    def test_first_and_any(self):
        self.assertTrue(ac.number(42, which="first")("42 is it, not 7").passed)
        self.assertTrue(ac.number(42, which="any")("7 or 42 or 9").passed)
        self.assertFalse(ac.number(42, which="any")("7 or 9").passed)

    def test_tolerances(self):
        self.assertTrue(ac.number(100, abs_tol=0.5)("100.4").passed)
        self.assertFalse(ac.number(100, abs_tol=0.5)("100.6").passed)
        self.assertTrue(ac.number(100, rel_tol=0.01)("100.9").passed)
        self.assertFalse(ac.number(100, rel_tol=0.01)("101.5").passed)

    def test_no_number_fails_with_reason(self):
        r = ac.number(1)("none here")
        self.assertFalse(r.passed)
        self.assertIn("no number", r.detail)

    def test_bad_which(self):
        with self.assertRaises(ValueError):
            ac.number(1, which="middle")


class JsonTests(unittest.TestCase):
    def test_extract_whole_text(self):
        self.assertEqual(ac.extract_json('{"a": 1}'), (True, {"a": 1}))

    def test_extract_from_code_fence(self):
        text = 'Sure!\n```json\n{"a": [1, 2]}\n```\nHope that helps.'
        self.assertEqual(ac.extract_json(text), (True, {"a": [1, 2]}))

    def test_extract_embedded_block_skipping_non_json_braces(self):
        text = 'Use {name} as the key: {"name": "Ana", "tags": ["x}y"]} done'
        self.assertEqual(ac.extract_json(text), (True, {"name": "Ana", "tags": ["x}y"]}))

    def test_extract_array(self):
        self.assertEqual(ac.extract_json("Items: [1, 2, 3]"), (True, [1, 2, 3]))

    def test_truncated_json_is_not_found(self):
        self.assertEqual(ac.extract_json('{"a": [1, 2'), (False, None))

    def test_json_valid(self):
        self.assertTrue(ac.json_valid()('{"ok": true}').passed)
        self.assertFalse(ac.json_valid()("not json").passed)
        self.assertFalse(ac.json_valid()("{'single': 'quotes'}").passed)


class SchemaTests(unittest.TestCase):
    SCHEMA = {
        "type": "object",
        "required": ["name", "age"],
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 10},
            "age": {"type": "integer", "minimum": 0, "maximum": 130},
            "role": {"enum": ["admin", "user"]},
            "tags": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 2},
        },
        "additionalProperties": False,
    }

    def errs(self, value):
        return ac.validate_schema(value, self.SCHEMA)

    def test_valid_value(self):
        self.assertEqual(self.errs({"name": "Ana", "age": 30, "role": "user", "tags": ["a"]}), [])

    def test_missing_required(self):
        self.assertIn("missing required 'age'", self.errs({"name": "Ana"})[0])

    def test_wrong_type_and_bool_is_not_integer(self):
        self.assertTrue(self.errs({"name": "Ana", "age": "30"}))
        self.assertTrue(self.errs({"name": "Ana", "age": True}))
        self.assertTrue(self.errs({"name": "Ana", "age": 3.5}))

    def test_bounds(self):
        self.assertTrue(self.errs({"name": "Ana", "age": -1}))
        self.assertTrue(self.errs({"name": "Ana", "age": 200}))
        self.assertTrue(self.errs({"name": "", "age": 1}))
        self.assertTrue(self.errs({"name": "x" * 11, "age": 1}))

    def test_enum_and_extra_key(self):
        self.assertTrue(self.errs({"name": "Ana", "age": 1, "role": "root"}))
        self.assertTrue(any("unexpected key" in e for e in self.errs({"name": "A", "age": 1, "x": 1})))

    def test_array_rules_and_path(self):
        errs = self.errs({"name": "Ana", "age": 1, "tags": ["a", 2]})
        self.assertEqual(len(errs), 1)
        self.assertIn("$.tags[1]", errs[0])
        self.assertTrue(self.errs({"name": "Ana", "age": 1, "tags": []}))
        self.assertTrue(self.errs({"name": "Ana", "age": 1, "tags": ["a", "b", "c"]}))

    def test_type_list(self):
        schema = {"type": ["string", "null"]}
        self.assertEqual(ac.validate_schema(None, schema), [])
        self.assertTrue(ac.validate_schema(5, schema))

    def test_unsupported_type_raises(self):
        with self.assertRaises(ValueError):
            ac.validate_schema(1, {"type": "uuid"})

    def test_json_schema_check_end_to_end(self):
        c = ac.json_schema(self.SCHEMA)
        self.assertTrue(c('```json\n{"name": "Ana", "age": 30}\n```').passed)
        bad = c('{"name": "Ana", "age": "30"}')
        self.assertFalse(bad.passed)
        self.assertIn("$.age", bad.detail)
        self.assertFalse(c("no json at all").passed)


class RunTests(unittest.TestCase):
    def test_all_pass(self):
        res = ac.check("Paris", [ac.exact("paris"), ac.length(1, 10)])
        self.assertTrue(res.passed)
        self.assertEqual(res.score, 1.0)
        self.assertEqual(res.failures, [])

    def test_score_is_share_passed(self):
        res = ac.check("Paris", [ac.exact("paris"), ac.contains(["lyon"]),
                                 ac.length(1, 3), ac.regex("^P")])
        self.assertFalse(res.passed)
        self.assertEqual(res.score, 0.5)
        self.assertEqual([f.name for f in res.failures], ["contains", "length"])

    def test_no_checks_passes(self):
        res = ac.check("anything", [])
        self.assertTrue(res.passed)
        self.assertEqual(res.score, 1.0)

    def test_broken_check_is_reported_not_raised(self):
        def boom(_):
            raise RuntimeError("bad check")
        res = ac.check("x", [boom, ac.length(1)])
        self.assertFalse(res.passed)
        self.assertEqual(res.results[0].name, "error")
        self.assertIn("bad check", res.results[0].detail)
        self.assertTrue(res.results[1].passed)


class CascadeTests(unittest.TestCase):
    def models(self, outputs, calls):
        def make(name, out):
            def fn(prompt):
                calls.append(name)
                return out
            return (name, fn)
        return [make(n, o) for n, o in outputs]

    def test_stops_at_first_pass(self):
        calls = []
        models = self.models([("mini", "5"), ("haiku", "42"), ("full", "42")], calls)
        r = ac.cascade("6 x 7?", models, [ac.number(42)])
        self.assertTrue(r.passed)
        self.assertEqual(r.winner, "haiku")
        self.assertEqual(calls, ["mini", "haiku"])
        self.assertEqual(len(r.attempts), 2)

    def test_first_model_passes_so_others_are_never_called(self):
        calls = []
        models = self.models([("mini", "42"), ("full", "42")], calls)
        r = ac.cascade("q", models, [ac.number(42)])
        self.assertEqual(r.winner, "mini")
        self.assertEqual(calls, ["mini"])

    def test_nothing_passes(self):
        calls = []
        models = self.models([("mini", "1"), ("full", "2")], calls)
        r = ac.cascade("q", models, [ac.number(42)])
        self.assertFalse(r.passed)
        self.assertIsNone(r.winner)
        self.assertEqual(calls, ["mini", "full"])
        self.assertFalse(r.attempts[-1].result.passed)

    def test_prompt_is_passed_through_and_needs_models(self):
        seen = []
        ac.cascade("hello", [("m", lambda p: seen.append(p) or "x")], [])
        self.assertEqual(seen, ["hello"])
        with self.assertRaises(ValueError):
            ac.cascade("q", [], [])


class SpecAndCliTests(unittest.TestCase):
    def test_spec_builds_every_check_type(self):
        spec = {"checks": [
            {"type": "exact", "expected": "a"},
            {"type": "contains", "values": ["a"], "mode": "any"},
            {"type": "not_contains", "values": ["z"]},
            {"type": "regex", "pattern": "a"},
            {"type": "length", "min": 1, "max": 5},
            {"type": "number", "expected": 1, "abs_tol": 0.1, "which": "first"},
            {"type": "json_valid"},
            {"type": "json_schema", "schema": {"type": "object"}},
        ]}
        self.assertEqual(len(ac.checks_from_spec(spec)), 8)

    def test_unknown_spec_type(self):
        with self.assertRaises(ValueError):
            ac.checks_from_spec({"checks": [{"type": "vibes"}]})

    def run_cli(self, spec, output):
        out = io.StringIO()
        with redirect_stdout(out):
            code = ac.main([os.path.join(ROOT, "examples", spec),
                            os.path.join(ROOT, "examples", output)])
        return code, out.getvalue()

    def test_cli_good_example_exits_zero(self):
        code, text = self.run_cli("invoice_spec.json", "good_output.txt")
        self.assertEqual(code, 0)
        self.assertIn("PASSED", text)

    def test_cli_bad_example_exits_one_with_reasons(self):
        code, text = self.run_cli("invoice_spec.json", "bad_output.txt")
        self.assertEqual(code, 1)
        self.assertIn("FAILED", text)
        self.assertIn("unexpected key 'notes'", text)

    def test_cli_with_temp_files(self):
        with tempfile.TemporaryDirectory() as d:
            spec = os.path.join(d, "s.json")
            outp = os.path.join(d, "o.txt")
            with open(spec, "w") as f:
                json.dump({"checks": [{"type": "contains", "values": ["ok"]}]}, f)
            with open(outp, "w") as f:
                f.write("all OK")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(ac.main([spec, outp]), 0)


if __name__ == "__main__":
    unittest.main()
