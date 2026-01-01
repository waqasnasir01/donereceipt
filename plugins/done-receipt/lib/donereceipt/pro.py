"""Find and load the optional Pro files.

Pro is not for sale and is not part of the public tree; this loader stays
so the behaviour is documented and testable.  Pro would be a folder of
extra Python files (`donereceipt_pro/`), not a key or a server.  If such a
folder is found, it is imported; if not, the free features run alone (the
normal case: `donereceipt doctor` says "Pro is not installed").  There is
no licence check, no phoning home and no telemetry.

Search order (first hit wins):
  1. $DONERECEIPT_PRO_DIR                      (explicit override)
  2. <plugin root>/pro/                         (copied into the plugin folder)
  3. $CLAUDE_PLUGIN_DATA/pro/                   (survives plugin updates)
  4. ~/.config/donereceipt/pro/
Set DONERECEIPT_PRO_DIR to an empty directory to force free-only behaviour.
"""
from __future__ import annotations

import importlib
import os
import sys

_cached = {"loaded": False, "module": None, "path": None}

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def candidate_dirs() -> list:
    out = []
    env = os.environ.get("DONERECEIPT_PRO_DIR")
    if env is not None:
        return [env]
    out.append(os.path.join(PLUGIN_ROOT, "pro"))
    if os.environ.get("CLAUDE_PLUGIN_DATA"):
        out.append(os.path.join(os.environ["CLAUDE_PLUGIN_DATA"], "pro"))
    out.append(os.path.join(os.path.expanduser("~"), ".config", "donereceipt", "pro"))
    return out


def load():
    """Return the donereceipt_pro module, or None.  Never raises."""
    if _cached["loaded"]:
        return _cached["module"]
    _cached["loaded"] = True
    for d in candidate_dirs():
        if d and os.path.isfile(os.path.join(d, "donereceipt_pro", "__init__.py")):
            try:
                if d not in sys.path:
                    sys.path.insert(0, d)
                mod = importlib.import_module("donereceipt_pro")
                _cached["module"], _cached["path"] = mod, d
                return mod
            except Exception:  # noqa: BLE001 - a broken Pro install must not break free
                _cached["module"] = None
                return None
    return None


def pro_path():
    load()
    return _cached["path"]
