"""Installs the test-run network guard in a Python process that was started with it enabled.

Python imports this module at start-up when its folder is on `PYTHONPATH`. It does nothing unless
`CR3_NET_GUARD=1`. It loads `tests/netguard.py` by path, so it needs nothing else on the path.
"""

import importlib.util
import os
import sys
from pathlib import Path

if os.environ.get("CR3_NET_GUARD") == "1":
    _path = Path(__file__).resolve().parent.parent / "netguard.py"
    _spec = importlib.util.spec_from_file_location("tests.netguard", _path)
    if _spec is not None and _spec.loader is not None:
        _module = importlib.util.module_from_spec(_spec)
        # Under the name the tests import, so that there is one `NetworkGuardError` class.
        sys.modules["tests.netguard"] = _module
        _spec.loader.exec_module(_module)
        _module.install()
