"""Text conventions: illustration labels, uncertain marks, diff, error rate."""

import hashlib
import re
import unicodedata

from rapidfuzz.distance import Indel, Levenshtein

from . import defaults, patterns

# editor-src/labels.js holds the same patterns for the editor.
_START = rf"\[[ \t]*{defaults.ILLUSTRATION_WORD}[ \t]*:"
# What a label may contain: pairs of square brackets, but no "]" on its own
# and no start of another label.
_INSIDE = rf"(?:(?!{_START})(?:\[[^\[\]\n]*\]|[^\]\n]))"
_DESCRIPTION = rf"(?:(?!{_START})(?:\[[^\[\]|\n]*\]|[^\]|\n]))*"
_PAGE = r"\|[ \t]*p\.[ \t]*\d+[ \t]*\]"

# The form with a file name is tried first. The text before the page number is
# only taken for a file name when it ends like one, as in "scan [1].pdf".
_ANY_LABEL = (rf"(?P<desc>{_DESCRIPTION})"
              rf"(?:\|{_INSIDE}*?\.\w+[ \t]*{_PAGE}|\|(?P<rest>{_INSIDE}*)\]|\])")
_LABEL_FLAGS = re.IGNORECASE | re.ASCII
_ILLUSTRATION = re.compile(_START + _ANY_LABEL, _LABEL_FLAGS)

_FENCED = re.compile(r"\s*```(?:markdown|md)?\n(.*\n)?[ \t]*```\s*", re.DOTALL | re.IGNORECASE)
_FENCE_LINE = re.compile(r"^[ \t]*```", re.MULTILINE)
_WORD = re.compile(r"\w")
_TOKEN = re.compile(r"\s+|\w+|[^\w\s]")


def _unify_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _strip_line_ends(text: str) -> str:
    return "\n".join(line.rstrip(" \t") for line in text.split("\n"))


def clean_model_output(text: str) -> str:
    """Remove what the model puts around a transcription, but no content."""
    text = unicodedata.normalize("NFC", _strip_line_ends(_unify_newlines(text)))
    fenced = _FENCED.fullmatch(text)
    if fenced:
        inner = fenced.group(1) or ""
        # With more fences inside, the outer two may belong to different blocks.
        if not _FENCE_LINE.search(inner):
            text = inner
    return text.strip("\n")


def _description(match: re.Match) -> str:
    """The description without "|", which separates the fields of a label."""
    text = match.groupdict().get("own") or f"{match['desc'] or ''}|{match['rest'] or ''}"
    return " / ".join(part.strip() for part in text.split("|") if part.strip()) or "unknown"


def label_illustrations(text: str, source_file: str, page_number: int) -> str:
    """Write the file and page number into every illustration label."""
    # A label that already ends with this file is recognised by exactly that
    # ending, so everything before it is the description.
    own = rf"(?P<own>{_INSIDE}*?) \| {re.escape(source_file)} {_PAGE}"
    return re.sub(
        f"{_START}(?:{own}|{_ANY_LABEL})",
        lambda m: f"[{defaults.ILLUSTRATION_WORD}: {_description(m)}"
                  f" | {source_file} | p. {page_number}]",
        text, flags=_LABEL_FLAGS)


def unlabel_illustrations(text: str) -> str:
    """Reduce every illustration label to the form the model writes."""
    return _ILLUSTRATION.sub(
        lambda m: f"[{defaults.ILLUSTRATION_WORD}: {_description(m)}]", text)


def count_uncertain(texts: list[str], pattern: str) -> list[int]:
    """Number of uncertain marks in each text, or 0 when the pattern does not
    compile. Raises patterns.TooSlow."""
    try:
        return patterns.count_marks(pattern, texts)
    except patterns.InvalidPattern:
        return [0] * len(texts)


def strip_uncertain(texts: list[str], pattern: str) -> list[str]:
    """Replace every uncertain mark with the guess inside it. A pattern that
    does not compile changes nothing. Raises patterns.TooSlow."""
    try:
        return patterns.unwrap_marks(pattern, texts)
    except patterns.InvalidPattern:
        return texts


def _normalize_for_cer(text: str) -> str:
    text = unlabel_illustrations(text)
    return _strip_line_ends(re.sub(r"[ \t]+", " ", text)).strip("\n")


# The examples view asks for the error rate of every corrected page each time
# it loads, and few texts change in between. An answer is kept under a short
# digest of the two texts, so the texts themselves are not held in memory.
_CER_ANSWERS: dict[bytes, float] = {}
_CER_ANSWERS_LIMIT = 100_000


def cer(hypothesis: str, reference: str, pattern: str) -> float:
    """Character error rate, with uncertain marks counted as the guess inside
    them. Can be above 1.0."""
    digest = hashlib.blake2b(digest_size=16)
    for text in (hypothesis, reference, pattern):
        data = text.encode("utf-8", "surrogatepass")
        digest.update(b"%d:" % len(data))
        digest.update(data)
    key = digest.digest()
    answer = _CER_ANSWERS.get(key)
    if answer is None:
        if len(_CER_ANSWERS) >= _CER_ANSWERS_LIMIT:
            _CER_ANSWERS.clear()
        texts = [unicodedata.normalize("NFC", _unify_newlines(text)) for text in (hypothesis, reference)]
        try:
            texts = strip_uncertain(texts, pattern)
        except patterns.TooSlow:
            return _cer(*texts)  # with the marks, and not kept
        answer = _CER_ANSWERS[key] = _cer(*texts)
    return answer


def _cer(hypothesis: str, reference: str) -> float:
    hypothesis = _normalize_for_cer(hypothesis)
    reference = _normalize_for_cer(reference)
    if not reference:
        return 1.0 if hypothesis else 0.0
    return Levenshtein.distance(hypothesis, reference) / len(reference)


def word_diff(a: str, b: str) -> list[dict]:
    """Word-level steps that turn `a` into `b`."""
    a_tokens, b_tokens = _TOKEN.findall(a), _TOKEN.findall(b)
    ops: list[dict] = []

    def add(op: str, tokens: list[str]) -> None:
        if not tokens:
            return
        if ops and ops[-1]["op"] == op:
            ops[-1]["text"] += "".join(tokens)
        else:
            ops.append({"op": op, "text": "".join(tokens)})

    a_done = b_done = 0
    for a1, a2, b1, b2 in _changes(a_tokens, b_tokens):
        add("equal", a_tokens[a_done:a1])
        add("delete", a_tokens[a1:a2])
        add("insert", b_tokens[b1:b2])
        a_done, b_done = a2, b2
    add("equal", a_tokens[a_done:])
    return ops


def _changes(a: list[str], b: list[str]) -> list[tuple[int, int, int, int]]:
    """The ranges of `a` and the ranges of `b` that replace them. Changes with
    only spaces or punctuation of one line between them are one change."""
    # Indel keeps the most words, but needs a bit of memory for every pair of
    # tokens. Levenshtein needs little and is for very long texts.
    method = Indel if len(a) * len(b) < 10 ** 9 else Levenshtein
    joined: list[list[int]] = []
    for step in method.opcodes(a, b):
        if step.tag == "equal":
            continue
        if joined:
            between = "".join(a[joined[-1][1]:step.src_start])
            if "\n" not in between and not _WORD.search(between):
                joined[-1][1], joined[-1][3] = step.src_end, step.dest_end
                continue
        joined.append([step.src_start, step.src_end, step.dest_start, step.dest_end])
    changes = []
    for a1, a2, b1, b2 in joined:
        # Joining can put the same space or sign at an end of both sides.
        while a1 < a2 and b1 < b2 and a[a1] == b[b1]:
            a1, b1 = a1 + 1, b1 + 1
        while a1 < a2 and b1 < b2 and a[a2 - 1] == b[b2 - 1]:
            a2, b2 = a2 - 1, b2 - 1
        changes.append((a1, a2, b1, b2))
    return changes
