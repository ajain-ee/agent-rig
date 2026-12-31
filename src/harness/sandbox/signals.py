"""Make SIGTERM unwind the stack like SIGINT, so VMs are destroyed (design D6).

By default SIGTERM ends the process with no ``finally`` blocks, which would
leave VMs running. Inside :func:`terminate_as_exception`, SIGTERM raises
``SystemExit(143)`` and SIGINT keeps raising ``KeyboardInterrupt``.
"""

from __future__ import annotations

import signal
import threading
from contextlib import contextmanager
from typing import Iterator

SIGTERM_EXIT = 128 + signal.SIGTERM


def _raise_exit(signum, frame):  # noqa: ARG001
    raise SystemExit(SIGTERM_EXIT)


@contextmanager
def terminate_as_exception() -> Iterator[None]:
    """Install the SIGTERM handler for the duration of the block (main thread only)."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGTERM, _raise_exit)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
