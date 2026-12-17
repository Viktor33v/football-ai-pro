"""Process-wide guard during a local operation. No transport or subprocess escape."""
from contextlib import contextmanager
import sys
from threading import RLock

from transport import Stop

_lock = RLock()
_depth = 0
_FORBIDDEN = ("socket.", "subprocess.", "urllib.Request", "http.client.connect",
              "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.startfile")


def _guard(event, args):
    if _depth and event.startswith(_FORBIDDEN):
        raise Stop("offline_io_denied")


sys.addaudithook(_guard)


@contextmanager
def isolated():
    """Shared across threads, nestable, restored even on an interrupted simulation."""
    global _depth
    with _lock:
        _depth += 1
    try:
        yield
    finally:
        with _lock:
            _depth -= 1
