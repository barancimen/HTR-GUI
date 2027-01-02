"""Applies the user's regular expressions in a process of its own.

Python cannot interrupt a regular expression, and while one runs no other
thread of the process does. `patterns` starts this file as a script and sends
it the work. It imports nothing from the app, so it starts at once.
"""

import pickle
import re
import signal
import sys

COMPILE_ERRORS = (re.error, OverflowError, RecursionError, ValueError)

_BRACED = re.compile(r"\{\?(.*)\?\}", re.DOTALL)


def _compile_mark(pattern: str) -> re.Pattern:
    # JavaScript has the same \w, \b and \d as Python with re.ASCII.
    return re.compile(pattern, re.ASCII)


def search(pattern: str, case_sensitive: bool, texts: list[str], limit: int) -> tuple[int, list]:
    """The number of matching lines, and the first of them as
    (index of the text, line number, line, spans)."""
    regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
    total, found = 0, []
    for index, text in enumerate(texts):
        for number, line in enumerate(text.split("\n"), 1):
            if not regex.search(line):
                continue
            total += 1
            if len(found) < limit:
                spans = [match.span() for match in regex.finditer(line) if match.group()]
                found.append((index, number, line, javascript_spans(line, spans)))
    return total, found


def javascript_spans(line: str, spans: list[tuple[int, int]]) -> list[list[int]]:
    """JavaScript counts characters outside the basic plane as two."""
    if not line or max(line) <= "\uffff":
        return [list(span) for span in spans]
    offsets = [0]
    for char in line:
        offsets.append(offsets[-1] + (2 if char > "\uffff" else 1))
    return [[offsets[start], offsets[end]] for start, end in spans]


def count_marks(pattern: str, texts: list[str]) -> list[int]:
    """The number of non-empty matches in each text. Like the editor, this
    looks at one line at a time."""
    regex = _compile_mark(pattern)
    return [sum(1 for line in text.split("\n") for match in regex.finditer(line) if match.group())
            for text in texts]


def unwrap_marks(pattern: str, texts: list[str]) -> list[str]:
    """Replace every mark with the guess inside it."""
    regex = _compile_mark(pattern)
    return ["\n".join(regex.sub(_guess, line) for line in text.split("\n")) for text in texts]


def _guess(match: re.Match) -> str:
    """The same rule as unwrapMatch in editor-src/marks.js: what is between
    "{?" and "?}", or else the first group, or else the mark as it is."""
    braced = _BRACED.fullmatch(match.group())
    if braced:
        return braced[1]
    group = match[1] if match.re.groups else None
    return match.group() if group is None or not match.group() else group


def check_marks(pattern: str, texts: list[str]) -> bool:
    """Try a pattern on the texts. Returns whether it matches empty text."""
    if _compile_mark(pattern).search(""):
        return True
    unwrap_marks(pattern, texts)
    return False


def _serve() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is for the app
    requests, answers = sys.stdin.buffer, sys.stdout.buffer
    while True:
        try:
            limit, name, args = pickle.load(requests)
        except EOFError:
            return  # the app has ended
        # At the limit of processor time the system ends this process, even in
        # the middle of a regular expression and even when the app is gone.
        signal.setitimer(signal.ITIMER_PROF, limit)
        try:
            answer = ("ok", globals()[name](*args))
        except COMPILE_ERRORS as error:
            answer = ("invalid", str(error))
        except Exception as error:
            answer = ("failed", repr(error))
        signal.setitimer(signal.ITIMER_PROF, 0)
        pickle.dump(answer, answers, pickle.HIGHEST_PROTOCOL)
        answers.flush()


if __name__ == "__main__":
    _serve()
