"""Regular expressions written by the user, applied where they can be stopped.

Each kind of work has one process that is started when it is first needed and
then kept. It gets only the pattern and the texts, never the database. It ends
by itself when the app does, or when an answer takes too long.
"""

import atexit
import pickle
import signal
import subprocess
import sys
import threading
import time

from . import pattern_worker

LIMIT_S = 5  # seconds of processor time for one answer
_PAUSE_S = 60


class InvalidPattern(Exception):
    """The pattern does not compile."""


class TooSlow(Exception):
    """The pattern was stopped because it took too long."""


class _Worker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None

    def run(self, name: str, *args):
        request = pickle.dumps((LIMIT_S, name, args), pickle.HIGHEST_PROTOCOL)
        with self._lock:
            # A process that ended while nobody used it is replaced once.
            answer = self._ask(request) or self._ask(request)
        if answer is None:
            raise RuntimeError("The process for regular expressions ended unexpectedly.")
        kind, value = answer
        if kind == "invalid":
            raise InvalidPattern(value)
        if kind == "failed":
            raise RuntimeError(value)
        return value

    def _ask(self, request: bytes) -> tuple | None:
        """The answer, or None when the process is gone."""
        if self._process is None:
            self._process = subprocess.Popen([sys.executable, "-I", pattern_worker.__file__],
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self._process.stdin.write(request)
            self._process.stdin.flush()
            return pickle.load(self._process.stdout)
        except (OSError, EOFError, pickle.UnpicklingError):
            if self.stop() == -signal.SIGPROF:
                raise TooSlow from None
            return None
        except BaseException:
            self.stop()
            raise

    def stop(self) -> int | None:
        """End the process and return its exit status."""
        process, self._process = self._process, None
        if process is None:
            return None
        process.stdout.close()
        try:
            process.stdin.close()
        except OSError:
            pass  # the rest of a request that nobody reads
        try:
            return process.wait(0.5)
        except subprocess.TimeoutExpired:
            process.kill()
            return process.wait()

    def kill(self) -> None:
        """End the process at once, even while a thread waits for it."""
        if self._process is not None:
            self._process.kill()


# Two processes, so that a slow search does not hold up the lists of pages.
_searches, _marks = _Worker(), _Worker()
atexit.register(_searches.kill)
atexit.register(_marks.kill)

# {pattern for uncertain marks: when it may be tried again}. Without the pause
# a pattern that is too slow would hold up every list for the full time.
_paused: dict[str, float] = {}


def search(pattern: str, case_sensitive: bool, texts: list[str], limit: int) -> tuple[int, list]:
    return _searches.run("search", pattern, case_sensitive, texts, limit)


def count_marks(pattern: str, texts: list[str]) -> list[int]:
    return _run_marks("count_marks", pattern, texts)


def unwrap_marks(pattern: str, texts: list[str]) -> list[str]:
    return _run_marks("unwrap_marks", pattern, texts)


def _run_marks(name: str, pattern: str, texts: list[str]):
    if time.monotonic() < _paused.get(pattern, 0):
        raise TooSlow
    try:
        return _marks.run(name, pattern, texts)
    except TooSlow:
        _paused[pattern] = time.monotonic() + _PAUSE_S
        raise


def check_marks(pattern: str, texts: list[str]) -> bool:
    """Try a new pattern for uncertain marks on the texts. Returns whether it
    matches empty text."""
    return _searches.run("check_marks", pattern, texts)
