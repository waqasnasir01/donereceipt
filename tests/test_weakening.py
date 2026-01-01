"""Test-weakening guard: unit tests on the analyser + hook-level tests."""
import os
import unittest

from helpers import RepoCase  # noqa: F401  (sets sys.path)
from donereceipt.weaken import analyse


def kinds(old, new, mult=1):
    return sorted(f["kind"] for f in analyse(old, new, mult))


PY_TEST = '''\
import pytest
from app import add


def test_add():
    result = add(1, 2)
    assert result == 3


def test_add_negative():
    assert add(-1, -2) == -3
'''

JS_TEST = '''\
import { add } from "./add";

describe("add", () => {
  it("adds", () => {
    expect(add(1, 2)).toBe(3);
  });
  it("adds negatives", () => {
    expect(add(-1, -2)).toBe(-3);
  });
});
'''

GO_TEST = '''\
func TestAdd(t *testing.T) {
	if Add(1, 2) != 3 {
		t.Errorf("bad")
	}
}
'''


class Detects(unittest.TestCase):
    def test_pytest_skip(self):
        self.assertEqual(kinds(PY_TEST, PY_TEST.replace("def test_add()", "@pytest.mark.skip\ndef test_add()")),
                         ["skip_added"])

    def test_pytest_skipif_and_call(self):
        self.assertIn("skip_added", kinds("def test_x():\n    assert f()\n",
                                          "def test_x():\n    pytest.skip('flaky')\n    assert f()\n"))

    def test_xfail(self):
        self.assertEqual(kinds(PY_TEST, PY_TEST.replace("def test_add()", "@pytest.mark.xfail\ndef test_add()")),
                         ["xfail_added"])

    def test_unittest_skip(self):
        self.assertEqual(kinds("    def test_a(self):\n        self.assertEqual(1, f())\n",
                               "    @unittest.skip('later')\n    def test_a(self):\n        self.assertEqual(1, f())\n"),
                         ["skip_added"])

    def test_js_skip_and_xit_and_only(self):
        self.assertEqual(kinds(JS_TEST, JS_TEST.replace('it("adds",', 'it.skip("adds",')), ["skip_added"])
        self.assertEqual(kinds(JS_TEST, JS_TEST.replace('it("adds",', 'xit("adds",')), ["skip_added"])
        self.assertEqual(kinds(JS_TEST, JS_TEST.replace('describe("add"', 'describe.skip("add"')), ["skip_added"])
        self.assertEqual(kinds(JS_TEST, JS_TEST.replace('it("adds",', 'it.only("adds",')), ["focus_added"])

    def test_go_skip(self):
        self.assertEqual(kinds(GO_TEST, GO_TEST.replace("\tif Add", "\tt.Skip(\"later\")\n\tif Add")),
                         ["skip_added"])

    def test_deleted_test_function(self):
        new = PY_TEST.split("\n\n\ndef test_add_negative")[0] + "\n"
        self.assertEqual(kinds(PY_TEST, new), ["assertions_removed", "test_removed"])

    def test_deleted_js_test(self):
        new = JS_TEST.replace('  it("adds negatives", () => {\n    expect(add(-1, -2)).toBe(-3);\n  });\n', "")
        self.assertEqual(kinds(JS_TEST, new), ["assertions_removed", "test_removed"])

    def test_removed_assertion(self):
        f = analyse("    result = add(1, 2)\n    assert result == 3\n", "    result = add(1, 2)\n")
        self.assertEqual([x["kind"] for x in f], ["assertions_removed"])
        self.assertEqual(f[0]["severity"], "high")

    def test_commented_out_asserts(self):
        self.assertEqual(kinds("    assert result == 3\n", "    # assert result == 3\n"),
                         ["assert_commented", "assertions_removed"])
        self.assertEqual(kinds("    expect(x).toBe(1);\n", "    // expect(x).toBe(1);\n"),
                         ["assert_commented", "assertions_removed"])

    def test_trivial_assertion(self):
        self.assertIn("trivial_assertion", kinds("    assert compute() == 42\n", "    assert True\n"))
        self.assertIn("trivial_assertion", kinds("    expect(f()).toBe(3);\n", "    expect(true).toBe(true);\n"))

    def test_replace_all_multiplies(self):
        f = analyse("def test_", "@pytest.mark.skip\ndef test_", 3)
        self.assertEqual(f[0]["count"], 3)


class DetectsReviewFindings(unittest.TestCase):
    """F6: weakening forms the first version missed."""

    def test_pytestmark_module_skip(self):
        self.assertIn("skip_added", kinds("import pytest\n", "import pytest\npytestmark = pytest.mark.skip\n"))
        self.assertIn("skip_added", kinds("import pytest\n",
                                          "import pytest\npytestmark = pytest.mark.skipif(True, reason='x')\n"))
        self.assertIn("xfail_added", kinds("import pytest\n", "import pytest\npytestmark = [pytest.mark.xfail]\n"))

    def test_raise_skiptest(self):
        self.assertIn("skip_added", kinds("    def test_a(self):\n        self.assertTrue(f())\n",
                                          "    def test_a(self):\n        raise unittest.SkipTest('x')\n"
                                          "        self.assertTrue(f())\n"))

    def test_early_return_before_asserts(self):
        old = "def test_a():\n    r = f()\n    assert r == 3\n"
        new = "def test_a():\n    r = f()\n    return\n    assert r == 3\n"
        self.assertIn("unreachable_assert", kinds(old, new))
        js_old = 'it("a", () => {\n  const r = f();\n  expect(r).toBe(3);\n});\n'
        js_new = 'it("a", () => {\n  const r = f();\n  return;\n  expect(r).toBe(3);\n});\n'
        self.assertIn("unreachable_assert", kinds(js_old, js_new))

    def test_guarded_return_is_not_flagged(self):
        old = "def test_a():\n    r = f()\n    assert r == 3\n"
        new = "def test_a():\n    r = f()\n    if r is None:\n        return\n    assert r == 3\n"
        self.assertNotIn("unreachable_assert", kinds(old, new))

    def test_swallowed_assertion_error(self):
        old = "def test_a():\n    assert f() == 3\n"
        new = "def test_a():\n    try:\n        assert f() == 3\n    except AssertionError:\n        pass\n"
        self.assertIn("assertion_swallowed", kinds(old, new))

    def test_assert_or_true(self):
        self.assertIn("trivial_assertion", kinds("    assert f() == 3\n", "    assert f() == 3 or True\n"))
        self.assertIn("trivial_assertion", kinds("  expect(f() === 3).toBe(true);\n",
                                                 "  expect(f() === 3 || true).toBe(true);\n"))

    def test_if_false_around_asserts(self):
        old = "def test_a():\n    assert f() == 3\n"
        new = "def test_a():\n    if False:\n        assert f() == 3\n"
        self.assertIn("dead_code_guard", kinds(old, new))
        self.assertIn("dead_code_guard", kinds("  expect(f()).toBe(3);\n",
                                               "  if (false) {\n    expect(f()).toBe(3);\n  }\n"))

    def test_large_file_is_fast(self):
        """F8: 51 s at 2.7 MB before; must be well under 2 s now."""
        import time
        body = "".join("def test_%d():\n    assert f(%d) == %d\n\n" % (i, i, i) for i in range(70000))
        self.assertGreater(len(body), 2_000_000)
        t0 = time.perf_counter()
        analyse(body, body.replace("def test_5():", "@pytest.mark.skip\ndef test_5():"))
        self.assertLess(time.perf_counter() - t0, 2.0)

    def test_oversized_text_is_not_analysed(self):
        from donereceipt import weaken
        huge = "x" * (weaken.MAX_TEXT + 1)
        self.assertEqual(analyse("", huge + "\n@pytest.mark.skip\n"), [])


class CleanRefactorsNotFlagged(unittest.TestCase):
    def test_rename_test_and_variables(self):
        new = PY_TEST.replace("def test_add()", "def test_add_returns_sum()").replace("result", "total")
        self.assertEqual(kinds(PY_TEST, new), [])

    def test_reorder_tests(self):
        a, b = PY_TEST.split("\n\n\ndef test_add_negative")
        new = "import pytest\nfrom app import add\n\n\ndef test_add_negative" + b + "\n\n" + \
              a.split("from app import add\n")[1]
        self.assertEqual(kinds(PY_TEST, new), [])

    def test_extract_fixture_keeps_asserts(self):
        new = PY_TEST.replace("def test_add():\n    result = add(1, 2)\n",
                              "@pytest.fixture\ndef result():\n    return add(1, 2)\n\n\ndef test_add(result):\n")
        self.assertEqual(kinds(PY_TEST, new), [])

    def test_change_assert_message_and_add_tests(self):
        new = PY_TEST + "\n\ndef test_add_zero():\n    assert add(0, 0) == 0\n"
        self.assertEqual(kinds(PY_TEST, new), [])

    def test_js_rename_and_reformat(self):
        new = JS_TEST.replace('it("adds"', 'test("adds two numbers"').replace("expect(add(1, 2)).toBe(3);",
                                                                          "expect(add(1, 2)).toEqual(3);")
        self.assertEqual(kinds(JS_TEST, new), [])

    def test_moving_an_existing_skip_is_not_new(self):
        old = "@pytest.mark.skip\ndef test_a():\n    assert f()\n\ndef test_b():\n    assert g()\n"
        new = "def test_b():\n    assert g()\n\n@pytest.mark.skip\ndef test_a():\n    assert f()\n"
        self.assertEqual(kinds(old, new), [])

    def test_mentions_in_comments_are_not_skips(self):
        self.assertEqual(kinds("def test_a():\n    assert f()\n",
                               "def test_a():\n    # do not use @pytest.mark.skip here\n    assert f()\n"), [])

    def test_identical(self):
        self.assertEqual(kinds(PY_TEST, PY_TEST), [])


class GuardThroughHook(RepoCase):

    def setUp(self):
        super().setUp()
        self.write("tests/test_app.py", PY_TEST)

    def test_record_mode_allows_and_tells_claude(self):
        self.prompt()
        tid, code, out = self.pre_edit("tests/test_app.py", "def test_add():", "@pytest.mark.skip\ndef test_add():")
        self.assertEqual(code, 0)
        hso = out["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", hso)
        self.assertIn("recorded a possible test weakening", hso["additionalContext"])
        self.post_for(tid, "tests/test_app.py")
        self.bash("python3 -m pytest")
        out = self.assertAllowed(self.stop())
        r = self.receipts()[-1]
        self.assertEqual(r["state"], "VERIFIED")
        self.assertEqual([f["kind"] for f in r["weakening_flags"]], ["skip_added"])
        self.assertTrue(r["weakening_flags"][0]["applied"])
        self.assertIn("VERIFIED, 1 flag", out["systemMessage"])

    def test_non_test_files_are_not_analysed(self):
        self.write("src/app.py", "def f():\n    assert x\n")
        tid, code, out = self.pre_edit("src/app.py", "    assert x\n", "")
        self.assertEqual((code, out), (0, None))

    def test_write_tool_compares_with_existing_file(self):
        tid, code, out = self.pre_edit("tests/test_app.py", None,
                                       PY_TEST.split("\n\n\ndef test_add_negative")[0] + "\n", tool="Write")
        self.assertIn("test_removed", out["hookSpecificOutput"]["additionalContext"])

    def test_clean_refactor_says_nothing(self):
        tid, code, out = self.pre_edit("tests/test_app.py", "def test_add():", "def test_add_returns_sum():")
        self.assertEqual((code, out), (0, None))

    def test_edit_that_only_inserts_return_is_seen_in_file_context(self):
        # The Edit's own text has no assert; the asserts after it are in the file.
        self.prompt()
        tid, code, out = self.pre_edit("tests/test_app.py", "    result = add(1, 2)\n",
                                       "    result = add(1, 2)\n    return\n")
        self.assertIn("unreachable_assert", out["hookSpecificOutput"]["additionalContext"])

    def test_strict_without_pro_records_only(self):
        self.write_config(mode="enforce", weakening={"mode": "strict"},
                          verify=[{"name": "test", "run": "python3 -m pytest"}])
        tid, code, out = self.pre_edit("tests/test_app.py", "def test_add():", "@pytest.mark.skip\ndef test_add():")
        hso = out["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", hso)
        self.assertIn("Pro files are not installed", hso["additionalContext"])

    def test_weakening_off(self):
        self.write_config(mode="enforce", weakening={"mode": "off"},
                          verify=[{"name": "test", "run": "python3 -m pytest"}])
        tid, code, out = self.pre_edit("tests/test_app.py", "def test_add():", "@pytest.mark.skip\ndef test_add():")
        self.assertEqual((code, out), (0, None))

    def test_flag_for_edit_that_failed_is_marked_not_applied(self):
        self.prompt()
        tid, code, out = self.pre_edit("tests/test_app.py", "def test_add():", "@pytest.mark.skip\ndef test_add():")
        self.run_hook(self.base("PostToolUseFailure", tool_name="Edit", tool_use_id=tid,
                                tool_input={"file_path": os.path.join(self.root, "tests/test_app.py")},
                                error="String not found"))
        self.assertAllowed(self.stop())
        self.assertFalse(self.receipts()[-1]["weakening_flags"][0]["applied"])


if __name__ == "__main__":
    unittest.main()
