import time

import pytest

from htr import defaults, patterns, textops

SRC = "notebooks/scan [1], old.pdf"
MARKS = defaults.UNCERTAIN_REGEX


@pytest.mark.parametrize("raw, expected", [
    ("", ""),
    ("  \n\t\n", ""),
    ("a  \r\nb\t\rc", "a\nb\nc"),
    ("\n\n    - nested\n\n", "    - nested"),
    ("```\n# 1 May\n\ntext\n```", "# 1 May\n\ntext"),
    ("```markdown\ntext\n```\n", "text"),
    ("\n```Markdown  \n\n- a \n    - b\n\n```  ", "- a\n    - b"),
    ("```\n```", ""),
    ("before\n```\ncode\n```", "before\n```\ncode\n```"),
    ("```\na\n```\nmid\n```\nb\n```", "```\na\n```\nmid\n```\nb\n```"),
    ("```python\nx\n```", "```python\nx\n```"),
    ("a   b {?c?}", "a   b {?c?}"),
    ("cafe\u0301", "caf\u00e9"),
])
def test_clean_model_output(raw, expected):
    assert textops.clean_model_output(raw) == expected


@pytest.mark.parametrize("raw, desc", [
    ("[Illustration: a bicycle]", "a bicycle"),
    ("[illustration:a bicycle ]", "a bicycle"),
    ("[ILLUSTRATION : a bicycle | old.pdf | p. 3]", "a bicycle"),
    ("[Illustration: a bicycle|old [2].pdf|p.3]", "a bicycle"),
    ("[Illustration: café crème (petit), Málaga]", "café crème (petit), Málaga"),
    ("[Illustration: a {?cat?}]", "a {?cat?}"),
    ("[Illustration: a sign [STOP] on a pole]", "a sign [STOP] on a pole"),
    ("[Illustration:]", "unknown"),
    ("[Illustration:  | old.pdf | p. 3]", "unknown"),
    ("[Illustration: a cat | a dog]", "a cat / a dog"),
    ("[Illustration: a cat | a dog [b] | c]", "a cat / a dog [b] / c"),
    ("[Illustration: a cat | a dog | p. 1]", "a cat / a dog / p. 1"),
])
def test_label_forms(raw, desc):
    labelled = textops.label_illustrations(raw, SRC, 12)
    assert labelled == f"[Illustration: {desc} | {SRC} | p. 12]"
    assert textops.label_illustrations(labelled, SRC, 12) == labelled
    assert textops.label_illustrations(labelled, "b.pdf", 2) == f"[Illustration: {desc} | b.pdf | p. 2]"
    assert textops.unlabel_illustrations(labelled) == f"[Illustration: {desc}]"
    assert textops.unlabel_illustrations(raw) == f"[Illustration: {desc}]"


@pytest.mark.parametrize("source", [r"a\1\g<0>.pdf", "a | b.pdf", "cahier é.pdf", "x [a] [b].png"])
def test_label_several_on_one_line(source):
    text = "  x [Illustration: a]  and [Illustration: b, (c)] | ] \t\r\n[note] [Illustration: é]\n\n"
    labelled = textops.label_illustrations(text, source, 7)
    end = f" | {source} | p. 7]"
    assert labelled == (f"  x [Illustration: a{end}  and [Illustration: b, (c){end} | ] \t\r\n"
                        f"[note] [Illustration: é{end}\n\n")
    assert textops.label_illustrations(labelled, source, 7) == labelled
    assert textops.unlabel_illustrations(labelled) == text


@pytest.mark.parametrize("source", ["loose-pages/page01.jpg", "a | b.pdf", "x].pdf", "no ending"])
def test_no_part_of_a_description_is_lost(source):
    label = lambda text: textops.label_illustrations(text, source, 1)
    end = f" | {source} | p. 1]"
    assert label(f"[Illustration: a cat | a dog{end} x") == f"[Illustration: a cat / a dog{end} x"
    assert label(f"[Illustration: | {source} | p. 9]") == f"[Illustration: unknown{end}"
    assert label(f"[Illustration: a{end} [Illustration: b | c{end}") == (
        f"[Illustration: a{end} [Illustration: b / c{end}")
    assert label("[Illustration: a | b] see the table | p. 5]") == (
        f"[Illustration: a / b{end} see the table | p. 5]")


@pytest.mark.parametrize("part", [
    "[Illustration: a ", "[Illustration: a | ", "[", "| x", "| x.y | p. ", "[b] ", "[Illustration: a | b.pdf ",
    "[" + " " * 50])
def test_labels_are_found_quickly_in_hostile_text(part):
    started = time.perf_counter()
    for text in (part * 4000, "[Illustration: a " + part * 4000):
        textops.label_illustrations(text, "a.pdf", 1)
        textops.unlabel_illustrations(text)
    assert time.perf_counter() - started < 2


def test_mixed_forms_on_one_line():
    text = "[Illustration: a | x] [Illustration: b | f.pdf | p. 1]"
    assert textops.unlabel_illustrations(text) == "[Illustration: a / x] [Illustration: b]"


@pytest.mark.parametrize("text", [
    "", "no labels", "[Blank page]", "[Illustration]", "Illustration: a cat",
    "[Illustration: not closed\nnext]", "[Illustrations: a]", "a | b | p. 3]",
])
def test_other_text_is_left_alone(text):
    assert textops.label_illustrations(text, SRC, 1) == text
    assert textops.unlabel_illustrations(text) == text


def test_count_uncertain():
    text = "a {?b?} {??} rec{?ie?}ve {? open"
    assert textops.count_uncertain([text, "", "{??}"], MARKS) == [3, 0, 1]
    for pattern in ("(", "", "a{99999999999999999999}", "(" * 5000 + ")" * 5000):
        assert textops.count_uncertain([text, text], pattern) == [0, 0]


@pytest.mark.parametrize("pattern, text, count", [
    (r"^\?\?.*", "a\n?? b\n?? c", 2),
    (r"\{\?[^}]*\?\}", "{?a\nb?} {?c?}", 1),
    (r"\?\w+\?", "?s\u00fc\u00df? ?so?", 1),
])
def test_marks_are_counted_as_in_the_editor(pattern, text, count):
    """One line at a time, and with the letters that JavaScript knows."""
    assert textops.count_uncertain([text], pattern) == [count]


def test_strip_uncertain():
    texts = ["a {?b c?} {??}rec{?ei?}ve", "{?why??}", "", "{? a }"]
    assert textops.strip_uncertain(texts, MARKS) == ["a b c receive", "why?", "", "{? a }"]
    assert textops.strip_uncertain(texts, "(") == texts
    # The first group is the guess. Without one the mark stays as it is.
    text = ["a <<b>> {?c?}"]
    assert textops.strip_uncertain(text, r"<<(.*?)>>|\{\?.*?\?\}") == ["a b c"]
    assert textops.strip_uncertain(text, r"<<.*?>>") == text


def test_error_rate_uses_the_pattern():
    assert textops.cer("a <<b>> c", "a b c", r"<<(.*?)>>") == 0
    assert textops.cer("a <<b>> c", "a b c", MARKS) == 0.8


def test_a_slow_pattern_is_stopped(monkeypatch):
    monkeypatch.setattr(patterns, "LIMIT_S", 0.2)
    monkeypatch.setattr(patterns, "_paused", {})
    slow, text = r"(a+)+$", "a" * 40 + "b"
    with pytest.raises(patterns.TooSlow):
        patterns.search(slow, True, [text], 10)
    assert patterns.search("b", True, [text], 10)[0] == 1
    with pytest.raises(patterns.TooSlow):
        textops.count_uncertain([text], slow)
    # The pattern is not tried again at once, and the marks count as text.
    monkeypatch.setattr(patterns._marks, "run", None)
    assert textops.cer(text, "a" * 40, slow) == 1 / 40


def test_a_process_that_ended_is_replaced():
    assert textops.count_uncertain(["{??}"], MARKS) == [1]
    patterns._marks._process.kill()
    patterns._marks._process.wait()
    assert textops.count_uncertain(["{??}"], MARKS) == [1]


def test_offsets_count_as_in_javascript():
    spans = lambda text: patterns.search("b", True, [text], 1)[1][0][3]
    assert spans("\uffffb b") == [[1, 2], [3, 4]]
    assert spans("\U0001F600b\U0001F600 b") == [[2, 3], [6, 7]]


@pytest.mark.parametrize("hyp, ref, expected", [
    ("", "", 0.0),
    (" \n\n", "", 0.0),
    ("abc", "", 1.0),
    ("", "abcd", 1.0),
    ("abcd", "abcd", 0.0),
    ("abxd", "abcd", 0.25),
    ("abcdefgh", "ab", 3.0),
    ("{?abcd?}", "abcd", 0.0),
    ("ab {??} cd", "ab cd", 0.0),
    ("\n\na \t b  \r\nc\n", "a b\nc", 0.0),
    ("[Illustration: a cat | f.pdf | p. 3]", "[Illustration: a cat]", 0.0),
    ("fëte", "fête", 0.25),
    ("cafe\u0301", "caf\u00e9", 0.0),
])
def test_cer(hyp, ref, expected):
    assert textops.cer(hyp, ref, MARKS) == expected


def test_cer_remembers_its_answers(monkeypatch):
    calls = []
    monkeypatch.setattr(textops, "_CER_ANSWERS", {})
    monkeypatch.setattr(textops, "_cer", lambda *texts: calls.append(texts) or 0.5)
    assert [textops.cer("ab", "c", MARKS), textops.cer("ab", "c", MARKS)] == [0.5, 0.5]
    assert calls == [("ab", "c")]
    # The same letters divided in another way are another question.
    textops.cer("a", "bc", MARKS)
    textops.cer("c", "ab", MARKS)
    assert len(calls) == 3
    textops.cer("ab", "c", "<<.*?>>")  # so is another pattern
    assert len(calls) == 4
    monkeypatch.setattr(textops, "_CER_ANSWERS_LIMIT", 4)
    textops.cer("x", "y", MARKS)
    assert len(textops._CER_ANSWERS) == 1


@pytest.mark.parametrize("a, b", [
    ("", ""), ("", "new text"), ("old", ""), ("same text", "same text"),
    ("the cat sat.\n\n- a", "the dog sat!\n- a b"),
    ("Hoy bebí té {?y?} salí", "Hoy bebí café y  salí\n"),
    ("a b c d", "d c b a"), ("x\u00a0y_z\t1", "x y_z 1"),
])
def test_word_diff_reconstructs(a, b):
    ops = textops.word_diff(a, b)
    assert "".join(o["text"] for o in ops if o["op"] != "insert") == a
    assert "".join(o["text"] for o in ops if o["op"] != "delete") == b
    assert all(o["text"] for o in ops)
    assert all(x["op"] != y["op"] for x, y in zip(ops, ops[1:]))


def test_word_diff_ops():
    assert textops.word_diff("the cat sat", "the dog sat") == [
        {"op": "equal", "text": "the "},
        {"op": "delete", "text": "cat"},
        {"op": "insert", "text": "dog"},
        {"op": "equal", "text": " sat"},
    ]


@pytest.mark.parametrize("a, b, expected", [
    # Spaces and signs between changed words do not break up the change.
    ("He said that", "She told us that", "[He said|She told us] that"),
    ("a, b, c, d", "x, y, z, d", "[a, b, c|x, y, z], d"),
    ("the cat sat", "the big fat cat sat", "the [|big fat ]cat sat"),
    # Lines that stayed are still recognised.
    ("- one\n- write to {?Ann?}", "- one\n- two\n- write to Ann", "- one\n- [|two\n- ]write to [{?|]Ann[?}|]"),
    ("one\ntwo\nthree", "one\nthree", "one\n[two\n|]three"),
    ("old\nbad", "new\ngood", "[old|new]\n[bad|good]"),
])
def test_word_diff_is_readable(a, b, expected):
    shown, ops = "", textops.word_diff(a, b) + [{"op": "equal", "text": ""}]
    for op, following in zip(ops, ops[1:] + ops[-1:]):
        if op["op"] == "equal":
            shown += op["text"]
        elif op["op"] == "delete":
            shown += f"[{op['text']}|" + ("" if following["op"] == "insert" else "]")
        else:
            shown += ("" if shown.endswith("|") else "[|") + op["text"] + "]"
    assert shown == expected


def test_word_diff_of_repetitive_text_is_quick():
    loop = "the same line again. " * 6000
    started = time.perf_counter()
    textops.word_diff(loop, "some other words, " * 100)
    ops = textops.word_diff(loop, "the same line once more. " * 5000)
    assert time.perf_counter() - started < 5
    assert "".join(op["text"] for op in ops if op["op"] != "insert") == loop
