#!/bin/sh
# Export a public copy of DoneReceipt with ONE fresh root commit.
#
#   scripts/make-public-tree.sh <outdir> [ref]
#
# <outdir> is required, must not exist yet, and must not be inside this
# repository. [ref] defaults to HEAD: only COMMITTED content is exported
# (git archive), never whatever happens to be in the working tree.
#
# Left out: plugins/done-receipt/pro/ (Pro is not for sale), tests/test_pro.py,
# SALES-NOTES.md (internal), the Pro mutants in scripts/mutate.py, and
# anything not tracked by git (bench data, dist/ zips, scratch files).
#
# The commit is made with GIT_AUTHOR_*/GIT_COMMITTER_* set in the environment
# of that one command ("DoneReceipt" <noreply@donereceipt.invalid>). No git
# config is read for identity and none is written outside <outdir>/.git.
# Afterwards run: python3 scripts/check-public-tree.py <outdir>
set -eu

if [ "$#" -lt 1 ] || [ -z "$1" ]; then
    echo "usage: $0 <outdir> [ref]   (outdir is required)" >&2
    exit 2
fi
OUT=$1
REF=${2:-HEAD}
SRC=$(cd "$(dirname "$0")/.." && pwd -P)

if [ -e "$OUT" ] || [ -L "$OUT" ]; then
    echo "refusing: $OUT already exists" >&2
    exit 2
fi
# Containment by path components (not string prefix): resolve the parent.
PARENT=$(dirname "$OUT")
if [ ! -d "$PARENT" ]; then
    echo "refusing: parent folder $PARENT does not exist" >&2
    exit 2
fi
if ! python3 -I - "$SRC" "$PARENT" <<'EOF'
import sys
from pathlib import Path
src, parent = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
sys.exit(1 if parent == src or src in parent.parents else 0)
EOF
then
    echo "refusing: $OUT is inside the repository $SRC" >&2
    exit 2
fi

git -C "$SRC" rev-parse --verify --quiet "$REF^{commit}" >/dev/null || {
    echo "refusing: $REF is not a commit in $SRC" >&2
    exit 2
}

mkdir "$OUT"
git -C "$SRC" archive --format=tar "$REF" | tar -x -C "$OUT"

rm -rf "$OUT/plugins/done-receipt/pro" "$OUT/tests/test_pro.py" "$OUT/SALES-NOTES.md"

# Drop the Pro mutants (marked block) from the mutation script.
python3 -I - "$OUT/scripts/mutate.py" <<'EOF'
import sys
p = sys.argv[1]
lines = open(p, encoding="utf-8").read().split("\n")
out, skip, seen = [], False, 0
for ln in lines:
    if ln.strip() == "# PRO-MUTANTS-BEGIN":
        skip, seen = True, seen + 1
        continue
    if ln.strip() == "# PRO-MUTANTS-END":
        skip = False
        continue
    if not skip:
        out.append(ln)
if seen < 1 or skip:
    sys.exit("mutate.py: expected closed PRO-MUTANTS blocks, found %d (unclosed: %s)" % (seen, skip))
open(p, "w", encoding="utf-8").write("\n".join(out))
EOF

cd "$OUT"
git -c init.defaultBranch=main init -q .
# Explicit file list (no "add -A"): everything the export left in place.
find . -path ./.git -prune -o -type f -print | sed 's|^\./||' | LC_ALL=C sort > .git/export-files
git add --pathspec-from-file=.git/export-files
rm .git/export-files
GIT_AUTHOR_NAME=DoneReceipt GIT_AUTHOR_EMAIL=noreply@donereceipt.invalid \
GIT_COMMITTER_NAME=DoneReceipt GIT_COMMITTER_EMAIL=noreply@donereceipt.invalid \
GIT_AUTHOR_DATE="2026-01-01T00:00:00Z" GIT_COMMITTER_DATE="2026-01-01T00:00:00Z" \
    git -c commit.gpgsign=false -c core.hooksPath=/dev/null commit -q -m "DoneReceipt public tree"
echo "exported $REF of $SRC to $OUT ($(git ls-files | wc -l) files, 1 commit)"
