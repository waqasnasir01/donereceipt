#!/usr/bin/env python3
"""Check an exported public tree (scripts/make-public-tree.sh) before release.

    python3 scripts/check-public-tree.py <exported-dir> [--source <repo>]

Fails (exit 1) if the exported tree, its working files or ANY object in its
history contains:
  - a pro/ folder, the Pro licence, tests/test_pro.py, bench data, dist/ or
    zip files, scratch files, SALES-NOTES.md
  - a path under the Linux home root (slash, home, slash)
  - an email address other than noreply@donereceipt.invalid
  - the authorship strings of the source repository (read from its
    `git log` at run time; never printed, only numbered)
  - something that looks like a key or token
  - more than one commit, or a commit not by "DoneReceipt" <noreply@donereceipt.invalid>
Exit 0 when clean, 2 on usage errors. The source repository defaults to the
one this script lives in.
"""
import os
import re
import subprocess
import sys

NEUTRAL_NAME = "DoneReceipt"
HOME_ROOT = "/" + "home" + "/"   # built, so this file does not contain it
NEUTRAL_EMAIL = "noreply@donereceipt.invalid"

BAD_PATH_PARTS = {"pro", "bench", "dist", "scratch", "scratchpad", "__pycache__"}
BAD_FILES = {"tests/test_pro.py", "SALES-NOTES.md", "LICENSE-PRO.txt"}

# An email: a local part not directly after a backslash (so "\n@pytest.fixture"
# in a string is not one), and a domain with a dot and a letters-only TLD.
EMAIL = re.compile(r"(?<![\\A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
NOT_EMAIL_DOMAINS = ("pytest.", "unittest.")

SECRETS = [
    ("anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}")),
    ("openai-style key", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("github token", re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")),
    ("aws key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{24,}")),
    ("assigned secret", re.compile(
        r"(?i)\b(api[_-]?key|secret|token|passw(or)?d)\b\s*[:=]\s*['\"][A-Za-z0-9/+_.-]{16,}['\"]")),
]


def git(cwd, *args, binary=False):
    r = subprocess.run(["git", "-C", cwd] + list(args), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, check=False)
    if r.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), r.stderr.decode(errors="replace").strip()))
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def authorship_strings(source):
    """Names and emails from the source repo's history, plus their parts."""
    raw = git(source, "log", "--all", "--format=%an%n%ae%n%cn%n%ce")
    found = set()
    for line in raw.splitlines():
        line = line.strip()
        if not line or line in (NEUTRAL_NAME, NEUTRAL_EMAIL):
            continue
        found.add(line)
        for part in re.split(r"[^A-Za-z0-9]+", line):
            # Long-enough parts only: "for", "com", "nyc" would match everywhere.
            if len(part) >= 5 and part.lower() not in ("donereceipt", "noreply", "invalid"):
                found.add(part)
    return sorted(found, key=str.lower)


def scan_text(label, text, authors, problems):
    if HOME_ROOT in text:
        problems.append("%s: contains a path under %s" % (label, HOME_ROOT))
    for m in EMAIL.finditer(text):
        addr = m.group(1)
        dom = addr.split("@", 1)[1]
        if dom.startswith(NOT_EMAIL_DOMAINS):
            continue
        if addr.lower() != NEUTRAL_EMAIL:
            problems.append("%s: email address other than the neutral one (%s)" % (label, addr))
    low = text.lower()
    for i, a in enumerate(authors, 1):
        if a.lower() in low:
            problems.append("%s: contains source authorship string #%d" % (label, i))
    for name, rx in SECRETS:
        if rx.search(text):
            problems.append("%s: looks like it contains a %s" % (label, name))


def path_problems(rel):
    parts = rel.split("/")
    out = []
    if set(parts) & BAD_PATH_PARTS:
        out.append("%s: path has a forbidden folder (%s)" % (rel, ", ".join(sorted(set(parts) & BAD_PATH_PARTS))))
    if rel in BAD_FILES or parts[-1] in BAD_FILES:
        out.append("%s: file must not be public" % rel)
    if rel.endswith((".zip", ".pyc")):
        out.append("%s: build output" % rel)
    return out


def main(argv):
    args = list(argv)
    source = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if "--source" in args:
        i = args.index("--source")
        if i + 1 >= len(args):
            print(__doc__, file=sys.stderr)
            return 2
        source = args[i + 1]
        del args[i:i + 2]
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    tree = os.path.abspath(args[0])
    if not os.path.isdir(os.path.join(tree, ".git")):
        print("not an exported tree (no .git folder): %s" % tree, file=sys.stderr)
        return 2
    authors = authorship_strings(source)
    if not authors:
        print("could not read any authorship strings from %s; refusing to pass" % source, file=sys.stderr)
        return 2
    problems = []

    # History: exactly one commit, neutral identity, neutral message.
    commits = git(tree, "rev-list", "--all").split()
    if len(commits) != 1:
        problems.append("history has %d commits, expected 1" % len(commits))
    for c in commits:
        meta = git(tree, "show", "-s", "--format=%an%n%ae%n%cn%n%ce", c).splitlines()
        if meta != [NEUTRAL_NAME, NEUTRAL_EMAIL, NEUTRAL_NAME, NEUTRAL_EMAIL]:
            problems.append("commit %s is not by %s <%s>" % (c[:10], NEUTRAL_NAME, NEUTRAL_EMAIL))
        scan_text("commit %s (header and message)" % c[:10], git(tree, "cat-file", "commit", c), authors, problems)

    # Every object reachable from any ref (all blobs, all paths ever).
    objs = git(tree, "rev-list", "--objects", "--all").splitlines()
    n_blobs = 0
    for line in objs:
        sha, _, path = line.partition(" ")
        if not path:
            continue
        problems.extend(path_problems(path))
        kind = git(tree, "cat-file", "-t", sha).strip()
        if kind != "blob":
            continue
        n_blobs += 1
        scan_text("history:" + path, git(tree, "cat-file", "blob", sha, binary=True).decode("utf-8", "replace"),
                  authors, problems)

    # Working files, including anything not committed.
    n_files = 0
    for dirpath, dirnames, filenames in os.walk(tree):
        dirnames[:] = [d for d in dirnames if not (dirpath == tree and d == ".git")]
        for f in filenames:
            p = os.path.join(dirpath, f)
            rel = os.path.relpath(p, tree).replace(os.sep, "/")
            n_files += 1
            problems.extend(path_problems(rel))
            with open(p, "rb") as fh:
                scan_text("file:" + rel, fh.read().decode("utf-8", "replace"), authors, problems)

    problems = sorted(set(problems))
    print("checked %d commit(s), %d blob(s), %d working file(s), %d authorship string(s) from the source log"
          % (len(commits), n_blobs, n_files, len(authors)))
    if problems:
        print("FAIL: %d problem(s)" % len(problems))
        for p in problems:
            print("  " + p)
        return 1
    print("OK: nothing forbidden found")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
