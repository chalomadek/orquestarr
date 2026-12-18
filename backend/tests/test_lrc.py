from app.lyrics import lrc
from app.i18n import plain

GOOD = """[ar:Artista]
[ti:Canción]
[00:01.00]Primera línea
[00:03.50]Segunda línea
[00:06.20]Tercera línea
[00:09.00]Cuarta línea
"""


def test_parse_and_validate_good():
    p = lrc.parse(GOOD)
    assert p.synced and len(p.text_lines) == 4
    assert p.meta["ar"] == "Artista"
    v = lrc.validate(p, 12.0)
    assert v.valid and v.score > 0.8, v


def test_multiple_timestamps_per_line_and_offset():
    p = lrc.parse("[offset:500]\n[00:10.00][00:20.00]Coro\n[00:05.00]Verso\n")
    assert sorted(ln.time for ln in p.lines) == [4.5, 9.5, 19.5]


def test_rejects_empty_and_plain():
    assert not lrc.validate(lrc.parse(""), 100).valid
    v = lrc.validate(lrc.parse("hola\nmundo"), 100)
    assert not v.valid and "no contiene timestamps" in plain(v.errors[0])


def test_rejects_beyond_duration():
    v = lrc.validate(lrc.parse("[00:01.00]a\n[05:00.00]b\n"), 60)
    assert not v.valid


def test_rejects_non_increasing():
    text = "\n".join(f"[00:{s:02d}.00]l{i}" for i, s in enumerate([10, 5, 20, 2, 30, 1]))
    v = lrc.validate(lrc.parse(text), 60)
    assert not v.valid


def test_detects_duplicates_penalty():
    text = "\n".join(f"[00:{i:02d}.00]la la la" for i in range(10))
    v = lrc.validate(lrc.parse(text), 30)
    assert v.score < 0.7 and any("duplicad" in plain(w) for w in v.warnings)


def test_serialize_roundtrip():
    p = lrc.parse(GOOD)
    out = lrc.serialize(p.lines, {"ar": "X"})
    assert out.startswith("[ar:X]\n[00:01.00]Primera línea")
    assert lrc.parse(out).synced


def test_format_ts():
    assert lrc.format_ts(0) == "00:00.00"
    assert lrc.format_ts(61.234) == "01:01.23"
    assert lrc.format_ts(-1) == "00:00.00"


def test_plain_to_lines_strips_sections():
    assert lrc.plain_to_lines("[Chorus]\nhola\n\n(Verso 2)\nadiós") == ["hola", "adiós"]


def test_enhanced_words_preserved():
    p = lrc.parse("[00:01.00]<00:01.00>hola <00:01.50>mundo\n")
    assert p.lines[0].text == "hola mundo"
    assert [w.text for w in p.lines[0].words] == ["hola", "mundo"]
