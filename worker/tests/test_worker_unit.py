"""Pruebas unitarias del worker (sin descargar modelos)."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orq_worker import align, resources  # noqa: E402


def test_detect_language_text_es_en():
    es = "Quiero estar contigo, mi amor, porque eres la luz de mi corazón y no puedo vivir sin ti"
    en = "I don't know what to do with my love, baby, you are all I want and I can't let you go"
    assert align.detect_language_text(es)[0] == "es"
    assert align.detect_language_text(en)[0] == "en"
    assert align.detect_language_text("la la la")[0] is None


def test_lyric_lines_cleans_sections_and_timestamps():
    text = "[ar:X]\n[Chorus]\n[00:01.00]Hola mundo\n\n(Verso 2)\nAdiós"
    assert align.lyric_lines(text) == ["Hola mundo", "Adiós"]


def test_tokenize_line_accents_and_wildcards():
    d = {c: i for i, c in enumerate(["<pad>", "|", "a", "b", "c", "e", "o", "l", "h"])}
    toks = align._tokenize_line("Hólá, 3!", d, "|")
    assert toks[:4] == [d["h"], d["o"], d["l"], d["a"]]
    assert toks[-1] is None  # dígito -> comodín


def test_ctc_viterbi_synthetic():
    torch = pytest.importorskip("torch")
    # vocab: 0=blank, 1=a, 2=b. Audio: blanks, 'a' en frames 10-14, blanks, 'b' en 30-34, blanks
    T = 50
    em = torch.full((T, 3), -8.0)
    em[:, 0] = -0.01
    em[10:15, 1], em[10:15, 0] = -0.01, -8.0
    em[30:35, 2], em[30:35, 0] = -0.01, -8.0
    spans = align.ctc_viterbi(em, [1, 2], blank=0)
    assert spans[0][0] == 10 and spans[0][1] == 14
    assert spans[1][0] == 30 and spans[1][1] == 34
    assert spans[0][2] > 0.9


def test_ctc_viterbi_repeated_tokens_need_blank():
    torch = pytest.importorskip("torch")
    T = 30
    em = torch.full((T, 2), -8.0)
    em[:, 0] = -0.01
    em[5:8, 1], em[5:8, 0] = -0.01, -8.0
    em[15:18, 1], em[15:18, 0] = -0.01, -8.0
    spans = align.ctc_viterbi(em, [1, 1], blank=0)
    assert spans[0][0] == 5 and spans[1][0] == 15


def test_quality_flags_compressed_alignment():
    good = [{"time": i * 4.0, "end": i * 4.0 + 3, "text": "una línea normal", "score": 0.6} for i in range(10)]
    bad = [{"time": 100 + i * 0.02, "end": 100 + i * 0.02 + 0.02, "text": "una línea normal", "score": 0.05}
           for i in range(10)]
    qg, qb = align.quality(good, 60), align.quality(bad, 200)
    assert qg["confidence"] > 0.7 and qg["review_reason"] is None
    assert qb["confidence"] < 0.3 and qb["review_reason"]


def test_words_to_lines_splits_on_gaps():
    seg = {"words": [{"word": "hola", "start": 1.0, "end": 1.3, "score": 0.9},
                     {"word": "mundo", "start": 1.4, "end": 1.8, "score": 0.8},
                     {"word": "otra", "start": 4.0, "end": 4.3, "score": 0.7},
                     {"word": "línea", "start": 4.4, "end": 4.9, "score": 0.7}]}
    lines = align.words_to_lines([seg])
    assert [ln["text"] for ln in lines] == ["hola mundo", "otra línea"]
    assert lines[1]["time"] == 4.0 and lines[0]["words"][1]["text"] == "mundo"


def test_15_memory_gate(monkeypatch):
    monkeypatch.setattr(resources, "available_memory", lambda: 800 * 2**20)
    monkeypatch.setattr(resources, "memory_pressure_some_avg10", lambda: 0.0)
    ok, why = resources.check_memory(2500)
    assert not ok and "2500" in why
    monkeypatch.setattr(resources, "available_memory", lambda: 6000 * 2**20)
    assert resources.check_memory(2500)[0]
    monkeypatch.setattr(resources, "memory_pressure_some_avg10", lambda: 55.0)
    assert not resources.check_memory(2500)[0]


def test_15_worker_does_not_claim_under_memory_pressure(monkeypatch):
    from orq_worker import main as wm
    calls = []

    class FakeBackend:
        def post(self, path, body, retry_for=0):
            calls.append(path)
            if path.endswith("/hello"):
                return {"recovered": 0, "settings": {"min_free_memory_mb": 2500}}
            if path.endswith("/heartbeat"):
                if len([c for c in calls if c.endswith("/heartbeat")]) >= 2:
                    wm._stop = True
                return {"settings": {"min_free_memory_mb": 2500}, "paused": False}
            return {"job": None}

    monkeypatch.setattr(wm, "Backend", FakeBackend)
    monkeypatch.setattr(wm.resources, "check_memory", lambda mb: (False, "memoria baja"))
    monkeypatch.setattr(wm.time, "sleep", lambda s: None)
    t = [0.0]

    def fake_mono():
        t[0] += 20
        return t[0]
    monkeypatch.setattr(wm.time, "monotonic", fake_mono)
    monkeypatch.setattr(wm.signal, "signal", lambda *a: None)
    wm._stop = False
    wm.main()
    assert "/internal/jobs/claim" not in calls


def test_audio_decode_roundtrip(tmp_path):
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg no disponible")
    from orq_worker import audio
    f = tmp_path / "t.flac"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(f)], check=True)
    before = f.read_bytes()
    a = audio.decode(f, 16000, 1)
    assert a.shape[0] == 1 and abs(a.shape[1] - 32000) < 400
    assert audio.rms_db(a) > -30  # seno de lavfi: amplitud 1/8 (~-21 dBFS)
    assert f.read_bytes() == before  # nunca se modifica el original
    m = audio.to_mono_16k(np.zeros((2, 44100), dtype=np.float32), 44100)
    assert abs(len(m) - 16000) < 10


def test_voice_stats_instrumental_and_vocal():
    from orq_worker import audio
    sr = 16000
    t = np.arange(sr * 10) / sr
    mix_db = -12.0
    # Restos casi inaudibles de voz: instrumental
    bleed = (0.001 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
    s = audio.voice_stats(bleed, mix_db)
    assert s["rel_db"] < -30 and s["voiced_pct"] < 2 and audio.looks_instrumental(s)
    # Voz clara la mitad del tiempo: no es instrumental
    voice = np.where(t < 5, 0.2 * np.sin(2 * np.pi * 220 * t), 0.0).astype(np.float32)
    s = audio.voice_stats(voice, mix_db)
    assert 45 <= s["voiced_pct"] <= 55 and not audio.looks_instrumental(s)
    # Voz baja pero presente en buena parte de la canción: tampoco (ante la duda, se transcribe)
    quiet = (0.004 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    s = audio.voice_stats(quiet, -40.0)
    assert not audio.looks_instrumental(s)
    # Sin la mezcla (alinear sin Demucs) solo hay nivel absoluto
    s = audio.voice_stats(voice, None)
    assert set(s) == {"vocal_db"} and not audio.looks_instrumental(s)
