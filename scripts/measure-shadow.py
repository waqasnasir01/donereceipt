"""For each candidate module name, put <name>.py (prints a marker) in an empty
folder with one passing test, run `python -m pytest -q` and
`python -m unittest discover`, and record whether the marker printed.
Usage: python measure_shadow.py <python> <names-file>"""
import os, subprocess, sys, tempfile, json
py = sys.argv[1]
names = [n.strip() for n in open(sys.argv[2]) if n.strip()]
res = {"pytest": [], "unittest": []}
for n in names:
    for runner, args in (("pytest", ["-m", "pytest", "-q", "-p", "no:cacheprovider"]), ("unittest", ["-m", "unittest", "discover"])):
        d = tempfile.mkdtemp(prefix="shadow-")
        open(os.path.join(d, n + ".py"), "w").write('print("SHADOWED-MARKER")\n')
        open(os.path.join(d, "test_x.py"), "w").write("import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n")
        r = subprocess.run([py] + args, cwd=d, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
                           env={"PATH": os.environ["PATH"], "HOME": d, "LANG": "C.UTF-8"})
        if b"SHADOWED-MARKER" in r.stdout:
            res[runner].append(n)
print(json.dumps(res))
