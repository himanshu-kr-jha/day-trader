"""Load a script from a skill folder (the folder names have hyphens)."""

import atexit
import importlib.util
import os
import shutil
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")

# The scripts read and write trader/ relative to the working directory. Run every test from an
# empty folder so a real trader/config.json or paper account in the project never leaks into a test.
_SANDBOX = tempfile.mkdtemp(prefix="trader-tests-")
os.chdir(_SANDBOX)
atexit.register(shutil.rmtree, _SANDBOX, True)


def load(folder, name):
    path = os.path.join(ROOT, folder, name + ".py")
    spec = importlib.util.spec_from_file_location("trader_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
