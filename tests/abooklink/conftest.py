"""
abook.link test configuration.

Stubs out flask_socketio only when the real package is not installed (it is
only imported by the IRC source, which is unrelated to the abook.link plugin
under test).
"""

import importlib
import sys
import types


def _stub_module_if_missing(name: str) -> None:
    """Insert a minimal stub module when the real one cannot be imported."""
    try:
        importlib.import_module(name)
        return
    except ImportError:
        pass
    stub = types.ModuleType(name)
    stub.SocketIO = object
    stub.disconnect = lambda *a, **kw: None
    stub.join_room = lambda *a, **kw: None
    stub.leave_room = lambda *a, **kw: None
    sys.modules[name] = stub


_stub_module_if_missing("flask_socketio")
