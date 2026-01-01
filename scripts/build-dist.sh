#!/bin/sh
# Build two zips in dist/ using only python3 (no zip binary needed):
#   donereceipt-free-<v>.zip  marketplace + plugin, WITHOUT plugins/done-receipt/pro/
#   donereceipt-pro-<v>.zip   only the pro/ folder, and only if it exists (internal; Pro is not
#                             for sale and is not in the public tree)
# The free zip is checked by LISTING its entries afterwards, not by trusting the exclude.
set -eu
cd "$(dirname "$0")/.."
python3 - <<'EOF'
import json, os, zipfile
v = json.load(open("plugins/done-receipt/.claude-plugin/plugin.json"))["version"]
os.makedirs("dist", exist_ok=True)
free, pro = "dist/donereceipt-free-%s.zip" % v, "dist/donereceipt-pro-%s.zip" % v

def add_tree(z, base, arc_prefix="", skip_dir=None):
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__"
                             and os.path.join(dirpath, d) != skip_dir)
        for f in sorted(filenames):
            if f.endswith(".pyc"):
                continue
            p = os.path.join(dirpath, f)
            info = zipfile.ZipInfo.from_file(p, os.path.join(arc_prefix, p))
            with open(p, "rb") as fh:
                z.writestr(info, fh.read(), zipfile.ZIP_DEFLATED)

with zipfile.ZipFile(free, "w") as z:
    for top in (".claude-plugin", "docs"):
        add_tree(z, top)
    for f in ("README.md", "LICENSE"):
        z.write(f)
    add_tree(z, "plugins/done-receipt", skip_dir="plugins/done-receipt/pro")
have_pro = os.path.isdir("plugins/done-receipt/pro")
if have_pro:
    with zipfile.ZipFile(pro, "w") as z:
        os.chdir("plugins/done-receipt")
        add_tree(z, "pro")
        os.chdir("../..")

names_free = zipfile.ZipFile(free).namelist()
leak = [n for n in names_free if "/pro/" in n or n.startswith("pro/")]
assert not leak, "free zip contains Pro files: %s" % leak
assert "plugins/done-receipt/hooks/hooks.json" in names_free and "plugins/done-receipt/bin/donereceipt" in names_free
print("free: %s (%d files, 0 under pro/)" % (free, len(names_free)))
if have_pro:
    names_pro = zipfile.ZipFile(pro).namelist()
    assert "pro/donereceipt_pro/__init__.py" in names_pro and "pro/bin/donereceipt-ci-check" in names_pro
    print("pro:  %s (%d files, internal)" % (pro, len(names_pro)))
EOF
