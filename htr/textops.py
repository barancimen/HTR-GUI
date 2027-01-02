"""Text conventions: illustration labels, uncertain marks, diff, error rate."""

import difflib
import hashlib
import re
import unicodedata

from rapidfuzz.distance import Levenshtein

from . import defaults, patterns

_START = rf"\[[ \t]*{defaults.ILLUSTRATION_WORD}[ \t]*:"

# The description ends at the first "|" or "]". A pair of square brackets
# inside it is allowed.
#
# The labelled form is tried first and is allowed to contain "]" in the file
# name ("scan [1].pdf"). It must not run on into the next label on the line.
_ILLUSTRATION = re.compile(
    _START
    + r"(?P<desc>(?:\[[^\[\]|\n]*\]|[^\]|\n])*)"
    + rf"(?:\|(?:(?!{_START})[^\n])*?\|[ \t]*p\.[ \t]*\d+[ \t]*\]"
    + r"|(?P<rest>\|[^\]\n]*)?\])",
    re.IGNORECASE | re.ASCII,
)

_FENCED = re.compile(r"\s*```(?:markdown|md)?\n(.*\n)?[ \t]*```\s*", re.DOTALL | re.IGNORECASE)
_FENCE_LINE = re.compile(r"^[ \t]*```", re.MULTILINE)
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
    parts = [match["desc"].strip()]
    # "[Illustration: a | b]" is not a complete label, so "b" is part of the
    # description. "|" separates the fields and cannot stay in it.
    if match["rest"]:
        parts += [part.strip() for part in match["rest"].split("|")]
    return " / ".join(part for part in parts if part) or "unknown"


def label_illustrations(text: str, source_file: str, page_number: int) -> str:
    """Write the file and page number into every illustration label."""
    return _ILLUSTRATION.sub(
        lambda m: f"[{defaults.ILLUSTRATION_WORD}: {_description(m)}"
                  f" | {source_file} | p. {page_number}]",
        text,
    )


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

    matcher = difflib.SequenceMatcher(None, a_tokens, b_tokens, autojunk=False)
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "equal":
            add("equal", a_tokens[a1:a2])
        else:
            add("delete", a_tokens[a1:a2])
            add("insert", b_tokens[b1:b2])
    return ops
