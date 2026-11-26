"""Test-only helper to isolate legacy sys.modules/os.environ shims per test module."""

import os
import sys


class ModuleShimScope:
    """Saves sys.modules and os.environ before applying legacy test shims, and restores them on exit."""

    def __init__(self):
        self._orig_modules = None
        self._orig_environ = None

    _ISOLATE_PREFIXES = (
        "backend",
        "flask",
        "flask_cors",
        "flask_limiter",
        "werkzeug",
        "jwt",
        "requests",
        "bcrypt",
        "pydantic",
        "PIL",
        "numpy",
    )

    def enter(self):
        self._orig_modules = dict(sys.modules)
        self._orig_environ = dict(os.environ)
        for key in list(sys.modules.keys()):
            if any(key == p or key.startswith(p + ".") for p in self._ISOLATE_PREFIXES):
                sys.modules.pop(key, None)

    def exit(self):
        if self._orig_modules is not None:
            for key in list(sys.modules.keys()):
                if key not in self._orig_modules or any(key == p or key.startswith(p + ".") for p in self._ISOLATE_PREFIXES):
                    sys.modules.pop(key, None)
            sys.modules.update(self._orig_modules)
            self._orig_modules = None
        if self._orig_environ is not None:
            os.environ.clear()
            os.environ.update(self._orig_environ)
            self._orig_environ = None
