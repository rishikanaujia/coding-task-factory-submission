"""A heartbeat: a job reporting that it is alive while a long step runs.

A check or a run can spend minutes inside one call to the engine. The
scheduler tells a busy job from a dead one by how recently it reported
(docs/TDD.md, 7.2), so the report cannot wait for the step to end.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

logger = logging.getLogger(__name__)


class Heartbeat:
    """Calls `beat` every `every_s` seconds, on its own thread, while the
    `with` block runs.
    """

    def __init__(self, beat: Callable[[], object], every_s: float) -> None:
        self._beat = beat
        self._every_s = every_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self._every_s):
            try:
                self._beat()
            except Exception:
                # A missed heartbeat is survivable; a crashed thread is not.
                logger.exception("heartbeat failed")

    def __enter__(self) -> Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
