"""F4: files changed through Bash (sed -i, generators, git checkout) are seen
at Stop by a bounded `git ls-files -m -o --exclude-standard` + mtime check.
F7: a verify run counts only if it STARTED after the last code edit, so a
subagent's edit that lands while another agent's test run is going does
not get covered by that run."""
import os
import subprocess
import time
import unittest

from helpers import RepoCase

GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="DoneReceipt", GIT_AUTHOR_EMAIL="noreply@donereceipt.invalid",
               GIT_COMMITTER_NAME="DoneReceipt", GIT_COMMITTER_EMAIL="noreply@donereceipt.invalid")


class GitRepoCase(RepoCase):
    def setUp(self):
        super().setUp()
        os.rmdir(os.path.join(self.root, ".git"))
        self.git("init", "-q")
        self.write(".gitignore", ".donereceipt/\n")
        self.write("src/app.py", "def f():\n    return 1\n")
        self.write("README.md", "hi\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        time.sleep(0.02)

    def git(self, *a):
        subprocess.run(["git", "-C", self.root] + list(a), check=True, env=GIT_ENV,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def change_on_disk(self, rel, text="def f():\n    return 2\n"):
        time.sleep(0.02)
        self.write(rel, text)
        time.sleep(0.02)


class BashEdits(GitRepoCase):

    def test_sed_after_a_passing_verify_is_unverified(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest")
        self.change_on_disk("src/app.py")          # e.g. `sed -i` with no bashEditDiff
        out = self.assertBlocked(self.stop())
        self.assertIn("src/app.py", out["reason"])
        self.assertIn("changed on disk", out["reason"])

    def test_bash_only_change_needs_a_verify_run(self):
        self.prompt()
        self.change_on_disk("src/app.py")
        self.assertBlocked(self.stop())
        self.bash("python3 -m pytest")
        self.assertAllowed(self.stop(active=True))
        r = self.receipts()[-1]
        self.assertEqual(r["state"], "VERIFIED")
        self.assertIn("src/app.py", r["changed_code_files"])

    def test_new_untracked_code_file_counts(self):
        self.prompt()
        self.change_on_disk("src/new_module.py", "x = 1\n")
        self.assertBlocked(self.stop())

    def test_files_written_by_the_test_run_do_not_block(self):
        self.prompt()
        self.edit("src/app.py")
        self.write("src/__pycache__/app.cpython-312.pyc", "x")
        self.write(".pytest_cache/v/cache/lastfailed", "{}")
        self.bash("python3 -m pytest")
        self.assertAllowed(self.stop())

    def test_docs_changed_on_disk_do_not_block(self):
        self.prompt()
        self.change_on_disk("README.md", "changed\n")
        self.assertAllowed(self.stop())
        self.assertEqual(self.receipts()[-1]["state"], "NO-CODE-CHANGE")

    def test_changes_before_the_turn_started_do_not_count(self):
        self.change_on_disk("src/app.py")
        time.sleep(0.02)
        self.prompt()
        self.assertAllowed(self.stop())
        self.assertEqual(self.receipts()[-1]["state"], "NO-CODE-CHANGE")

    def test_known_limit_backdated_mtime_is_not_seen(self):
        """Documented bypass: `touch -d` (or any mtime reset) hides a Bash edit."""
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest")
        self.change_on_disk("src/app.py")
        old = time.time() - 3600
        os.utime(os.path.join(self.root, "src/app.py"), (old, old))
        self.assertAllowed(self.stop())
        self.assertEqual(self.receipts()[-1]["state"], "VERIFIED")


class NoGit(RepoCase):
    def test_without_git_the_check_is_skipped_and_said(self):
        self.prompt()
        self.edit("src/app.py")
        self.bash("python3 -m pytest")
        self.assertAllowed(self.stop())
        r = self.receipts()[-1]
        self.assertEqual(r["state"], "VERIFIED")
        self.assertIn("not a git repository", r["disk_check"])


class ParallelRace(RepoCase):

    def test_edit_landing_during_another_agents_run_is_not_covered(self):
        self.prompt()
        tid, _ = self.pre_bash("python3 -m pytest", agent="A")   # A starts the suite
        self.edit("src/app.py", agent="B")                       # B's edit lands while it runs
        self.bash("python3 -m pytest", agent="A", tid=tid)       # A's run finishes, exit 0
        out = self.assertBlocked(self.stop())
        self.assertIn("src/app.py", out["reason"])

    def test_run_started_after_the_edit_counts(self):
        self.prompt()
        self.edit("src/app.py", agent="B")
        self.bash("python3 -m pytest", agent="A")
        self.assertAllowed(self.stop())


if __name__ == "__main__":
    unittest.main()
