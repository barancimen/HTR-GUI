import pytest

from htr import defaults, textops

SRC = "notebooks/scan [1], eski.pdf"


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
    assert textops.count_uncertain(text, defaults.UNCERTAIN_REGEX) == 3
    assert textops.count_uncertain("", defaults.UNCERTAIN_REGEX) == 0
    assert textops.count_uncertain(text, "(") == 0
    assert textops.count_uncertain(text, "") == 0


def test_strip_uncertain():
    assert textops.strip_uncertain("a {?b c?} {??}rec{?ei?}ve") == "a b c receive"
    assert textops.strip_uncertain("{?why??}") == "why?"
    assert textops.strip_uncertain("") == ""
    assert textops.strip_uncertain("{? a }") == "{? a }"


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
])
def test_cer(hyp, ref, expected):
    assert textops.cer(hyp, ref) == expected


def test_cer_remembers_its_answers(monkeypatch):
    calls = []
    monkeypatch.setattr(textops, "_CER_ANSWERS", {})
    monkeypatch.setattr(textops, "_cer", lambda *texts: calls.append(texts) or 0.5)
    assert [textops.cer("ab", "c"), textops.cer("ab", "c")] == [0.5, 0.5]
    assert calls == [("ab", "c")]
    # The same letters divided in another way are another question.
    textops.cer("a", "bc")
    textops.cer("c", "ab")
    assert len(calls) == 3
    monkeypatch.setattr(textops, "_CER_ANSWERS_LIMIT", 3)
    textops.cer("x", "y")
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
