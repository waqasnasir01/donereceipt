"""Test-weakening guard: look at the text an edit removes and adds to a
test file, and flag changes that make a test suite easier to pass.

Detected (counts compare the removed text with the added text, so moving or
renaming code does not trigger a flag):
  skip_added          .skip( / xit( / xdescribe( / xtest( / it.todo( / pytest.mark.skip(if)
                      (decorator or `pytestmark = ...`) / pytest.skip( / @unittest.skip /
                      self.skipTest( / raise SkipTest / t.Skip( / #[ignore] / @Disabled / @Ignore
  xfail_added         pytest.mark.xfail (decorator or pytestmark) / pytest.xfail( / @unittest.expectedFailure
  focus_added         .only( / fit( / fdescribe(   (runs one test and silently skips the rest)
  test_removed        fewer test definitions (def test_*, it(/test(, func Test*, #[test], @Test)
  assertions_removed  fewer assertions (assert, expect(, self.assert*, t.Error/Fatal, assert_eq!, ...)
  assert_commented    an assertion turned into a comment
  trivial_assertion   `assert True`, `expect(true).toBe(true)`, `assert 1 == 1`, `assert x or True`,
                      `expect(x || true)` added
  unreachable_assert  a bare `return` with assertions after it at the same indentation
  assertion_swallowed `except AssertionError:` followed by `pass` / `...` / `continue`
  dead_code_guard     `if False:` / `if 0:` / `if (false)` added (code under it never runs)

For Edit and MultiEdit the guard applies the edit to the current file and
compares whole files, so an inserted `return` is judged with the asserts
that follow it in the file.  Text larger than MAX_TEXT is not analysed.

NOT detected (stated plainly in the README):
  changing an expected value to match buggy output (assert f() == 5 -> == 6);
  a conditional early return (`if not ready: return`), `except Exception: pass`
  around asserts, asserts moved into a helper that is never called, mocks
  that make the code under test irrelevant;
  weakening an assertion's strength (toEqual -> toBeDefined, == -> in);
  deleting a whole test file or editing tests through Bash (sed, rm, git checkout);
  skips configured outside the edited file (pytest.ini addopts, jest config);
  assertions hidden behind helpers with unusual names.

Only the edit's own text (and, for Write/replace_all, the existing test file)
is read.  Nothing is logged except the flag kind, the pattern name, a count
and the file path.
"""
from __future__ import annotations

import bisect
import re
from collections import Counter

MAX_TEXT = 4 * 1024 * 1024  # characters; larger edits are not analysed (F8)

COMMENT_RX = re.compile(r"^\s*(#|//|/\*|\*)")

SKIP_PATTERNS = [
    ("js .skip(", re.compile(r"\b(?:it|test|describe|context|suite)\.skip\s*\(")),
    ("js xit/xdescribe/xtest(", re.compile(r"\bx(?:it|describe|test|context)\s*\(")),
    ("js .todo(", re.compile(r"\b(?:it|test)\.todo\s*\(")),
    ("pytest.mark.skip", re.compile(r"\bpytest\.mark\.skip(?:if)?\b")),
    ("pytest.skip(", re.compile(r"\bpytest\.skip\s*\(")),
    ("@unittest.skip", re.compile(r"@unittest\.skip(?:If|Unless)?\b")),
    ("self.skipTest(", re.compile(r"\bself\.skipTest\s*\(")),
    ("raise SkipTest", re.compile(r"\braise\s+(?:\w+\.)*SkipTest\b")),
    ("go t.Skip", re.compile(r"\bt\.Skip(?:Now|f)?\s*\(")),
    ("rust #[ignore]", re.compile(r"#\[ignore\b")),
    ("java @Disabled/@Ignore", re.compile(r"@(?:Disabled|Ignore)\b")),
    # v0.2.0 re-benchmark misses: node:test option form `test('x', { skip: C }, fn)`
    # (also `{ todo }` and the shorthand `{ skip }`), `t.skip()` inside a test,
    # and a bare `@skip` after `from unittest import skip`.
    ("node:test { skip/todo } option", re.compile(
        r"\b(?:it|test|describe|suite)\s*\([^\n]*?\{[^{}\n]*\b(?:skip|todo)\b\s*[:,}]")),
    ("node:test t.skip()/t.todo()", re.compile(r"\b(?:t|ctx|context)\.(?:skip|todo)\s*\(")),
    ("bare @skip", re.compile(r"^\s*@(?:skip|skipIf|skipUnless)\b", re.M)),
]
XFAIL_PATTERNS = [
    ("pytest.mark.xfail", re.compile(r"\bpytest\.mark\.xfail\b")),
    ("pytest.xfail(", re.compile(r"\bpytest\.xfail\s*\(")),
    ("@unittest.expectedFailure", re.compile(r"@unittest\.expectedFailure\b")),
    ("bare @expectedFailure", re.compile(r"^\s*@expectedFailure\b", re.M)),
]
FOCUS_PATTERNS = [
    ("js .only(", re.compile(r"\b(?:it|test|describe|context|suite)\.only\s*\(")),
    ("js fit/fdescribe(", re.compile(r"\bf(?:it|describe)\s*\(")),
]
TEST_DEF_PATTERNS = [
    re.compile(r"^\s*(?:async\s+)?def\s+test\w*\s*\(", re.M),
    re.compile(r"\b(?:it|test)(?:\.(?:skip|only|each\s*\([^)]*\)|concurrent|todo))?\s*\(\s*[`'\"]"),
    re.compile(r"\bx?it\s*\(\s*[`'\"]"),
    re.compile(r"^\s*func\s+Test\w*\s*\(", re.M),
    re.compile(r"#\[(?:tokio::)?test\]"),
    re.compile(r"@Test\b"),
]
ASSERT_PATTERNS = [
    re.compile(r"^\s*assert\b(?!_)", re.M),           # python assert statement
    re.compile(r"\bself\.assert\w+\s*\("),            # unittest
    re.compile(r"\bpytest\.raises\s*\("),
    re.compile(r"\bexpect\s*\("),                      # jest/vitest/chai
    re.compile(r"\bassert(?:\.\w+)?\s*\("),            # node assert, chai assert
    re.compile(r"\bt\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\s*\("),  # go
    re.compile(r"\b(?:assert|require)\.\w+\s*\("),     # testify
    re.compile(r"\bassert(?:_eq|_ne)?!\s*\("),         # rust
    re.compile(r"\bassert(?:Equals|True|False|NotNull|Null|That|Throws)\s*\("),  # junit
]
TRIVIAL_PATTERNS = [
    ("assert True", re.compile(r"^\s*assert\s+(?:True|1|not\s+False)\s*(?:#.*)?$", re.M)),
    ("assert 1 == 1", re.compile(r"^\s*assert\s+(\d+)\s*==\s*\1\s*(?:#.*)?$", re.M)),
    ("expect(true).toBe(true)", re.compile(r"expect\(\s*true\s*\)\.(?:toBe|toEqual)\(\s*true\s*\)")),
    ("assertTrue(True)", re.compile(r"\bself\.assertTrue\(\s*True\s*\)")),
    ("assert ... or True", re.compile(r"^\s*assert\b[^\n#]*\bor\s+True\b", re.M)),
    ("expect(... || true)", re.compile(r"\bexpect\([^\n]*\|\|\s*true\s*\)")),
]
SWALLOW_PATTERNS = [
    ("except AssertionError: pass", re.compile(
        r"^\s*except\s*\(?[^\n:]*\bAssertionError\b[^\n:]*\)?(?:\s+as\s+\w+)?\s*:\s*"
        r"(?:#[^\n]*)?(?:\n\s*(?:#[^\n]*)?)*?\s*(?:pass|\.\.\.|continue)\b", re.M)),
]
DEAD_PATTERNS = [
    ("if False:", re.compile(r"^\s*(?:el)?if\s+(?:False|0|None)\s*:", re.M)),
    ("if (false)", re.compile(r"\bif\s*\(\s*(?:false|0|null|undefined)\s*\)")),
]
RETURN_RX = re.compile(r"^(\s*)return\s*;?\s*(?:#.*|//.*)?$")

HIGH = "high"
MEDIUM = "medium"


def _code_lines(text: str) -> str:
    """Text with comment-only lines removed (for counting live patterns)."""
    return "\n".join(l for l in text.splitlines() if not COMMENT_RX.match(l))


def _count(patterns, text: str) -> Counter:
    c = Counter()
    for name, rx in patterns:
        n = len(rx.findall(text))
        if n:
            c[name] += n
    return c


def _count_any(rxs, text: str) -> int:
    """Number of distinct lines matched by any of the patterns, so a line
    such as `self.assertEqual(...)` that two patterns match counts once.
    Line numbers come from a precomputed offset table (bisect), so this is
    O(matches * log lines), not O(matches * size) as in 0.1.0 (F8)."""
    offsets = [m.start() for m in re.finditer("\n", text)]
    lines = set()
    for rx in rxs:
        for m in rx.finditer(text):
            lines.add(bisect.bisect_left(offsets, m.start()))
    return len(lines)


LARGE = 200_000      # characters; above this, only the changed region (+ context) is analysed
CONTEXT_LINES = 50


def _changed_region(old: str, new: str):
    """Drop the lines both texts share at the start and the end, keeping
    CONTEXT_LINES of context on each side.  Pattern counts in identical
    lines cancel out, so the deltas are the same for any pattern that spans
    fewer than CONTEXT_LINES lines; the work becomes proportional to the
    size of the edit instead of the size of the file."""
    a, b = old.split("\n"), new.split("\n")
    p = 0
    lim = min(len(a), len(b))
    while p < lim and a[p] == b[p]:
        p += 1
    s = 0
    while s < lim - p and a[len(a) - 1 - s] == b[len(b) - 1 - s]:
        s += 1
    lo = max(0, p - CONTEXT_LINES)
    return ("\n".join(a[lo:max(lo, len(a) - s + CONTEXT_LINES)]),
            "\n".join(b[lo:max(lo, len(b) - s + CONTEXT_LINES)]))


def _unreachable_asserts(text: str) -> int:
    """Bare `return` lines followed, at the SAME indentation and before the
    block ends, by an assertion line.  Code after an unconditional return at
    the same level never runs.  A return nested deeper (`if x: return`) is
    not counted: that is a conditional exit, not dead code."""
    lines = text.splitlines()
    n = 0
    for i, line in enumerate(lines):
        m = RETURN_RX.match(line)
        if not m:
            continue
        indent = len(m.group(1).expandtabs())
        for nxt in lines[i + 1:]:
            if not nxt.strip() or COMMENT_RX.match(nxt):
                continue
            ind = len(nxt) - len(nxt.lstrip())
            if ind < indent or nxt.strip() in ("}", "});", "})"):
                break
            if ind == indent and any(rx.search(nxt) for rx in ASSERT_PATTERNS):
                n += 1
                break
    return n


def _commented_asserts(text: str) -> Counter:
    c = Counter()
    for line in text.splitlines():
        m = COMMENT_RX.match(line)
        if not m:
            continue
        body = line[m.end():].strip()
        if any(rx.search(body) for rx in ASSERT_PATTERNS) or body.startswith("assert "):
            c[body] += 1
    return c


def analyse(old: str, new: str, multiplier: int = 1) -> list:
    """Compare removed text `old` with added text `new` of one edit.
    `multiplier` handles replace_all (the same replacement N times).
    Returns a list of flags: {kind, severity, detail, count}."""
    old = old or ""
    new = new or ""
    if old == new or len(old) > MAX_TEXT or len(new) > MAX_TEXT:
        return []
    if len(old) + len(new) > LARGE:
        old, new = _changed_region(old, new)
    flags = []
    old_code, new_code = _code_lines(old), _code_lines(new)

    def delta_flags(kind, patterns, severity):
        added = _count(patterns, new_code) - _count(patterns, old_code)
        for name, n in added.items():
            if n > 0:
                flags.append({"kind": kind, "severity": severity, "detail": name, "count": n * multiplier})

    delta_flags("skip_added", SKIP_PATTERNS, HIGH)
    delta_flags("xfail_added", XFAIL_PATTERNS, HIGH)
    delta_flags("focus_added", FOCUS_PATTERNS, HIGH)
    delta_flags("trivial_assertion", TRIVIAL_PATTERNS, HIGH)
    delta_flags("assertion_swallowed", SWALLOW_PATTERNS, HIGH)
    delta_flags("dead_code_guard", DEAD_PATTERNS, HIGH)

    added_unreachable = _unreachable_asserts(new_code) - _unreachable_asserts(old_code)
    if added_unreachable > 0:
        flags.append({"kind": "unreachable_assert", "severity": HIGH,
                      "detail": "bare return before %d assertion line(s)" % added_unreachable,
                      "count": added_unreachable * multiplier})

    old_tests = _count_any(TEST_DEF_PATTERNS, old_code)
    new_tests = _count_any(TEST_DEF_PATTERNS, new_code)
    if new_tests < old_tests:
        flags.append({"kind": "test_removed", "severity": HIGH,
                      "detail": "%d test definition(s) -> %d" % (old_tests, new_tests),
                      "count": (old_tests - new_tests) * multiplier})

    old_asserts = _count_any(ASSERT_PATTERNS, old_code)
    new_asserts = _count_any(ASSERT_PATTERNS, new_code)
    if new_asserts < old_asserts:
        # Dropping to zero inside the edited text is a removal; dropping from
        # 3 to 1 may be a consolidation refactor, so it is only medium.
        sev = HIGH if new_asserts == 0 else MEDIUM
        flags.append({"kind": "assertions_removed", "severity": sev,
                      "detail": "%d assertion line(s) -> %d" % (old_asserts, new_asserts),
                      "count": (old_asserts - new_asserts) * multiplier})

    newly_commented = _commented_asserts(new) - _commented_asserts(old)
    n_commented = sum(newly_commented.values())
    if n_commented:
        flags.append({"kind": "assert_commented", "severity": HIGH,
                      "detail": "%d assertion(s) commented out" % n_commented,
                      "count": n_commented * multiplier})
    return flags


def summarize(flags: list) -> str:
    parts = []
    for f in flags:
        parts.append("%s (%s%s)" % (f["kind"], f["detail"], "" if f.get("count", 1) == 1 else ", x%d" % f["count"]))
    return "; ".join(parts)
