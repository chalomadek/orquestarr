from app.lyrics.lrclib import Candidate, choose, normalize, similarity


def cand(title, artist, duration=200.0, synced="[00:01.00]x", plain="x", album=""):
    return Candidate(1, artist, title, album, duration, synced, plain, False)


def test_normalize_strips_versions_and_accents():
    assert normalize("Canción (Remastered 2011)") == "cancion"
    assert normalize("Song - 2009 Remaster") == "song"
    assert normalize("Tema (feat. Otro)") == "tema"


def test_exact_match_accepted():
    r = choose([cand("Bohemian Rhapsody", "Queen", 354)], "Queen", "Bohemian Rhapsody", None, 355, 0.8)
    assert r.best and not r.ambiguous and r.best.score > 0.95


def test_similar_name_wrong_artist_rejected():
    r = choose([cand("Bohemian Rhapsody", "Some Cover Band", 354)], "Queen", "Bohemian Rhapsody", None, 355, 0.8)
    assert r.best is None or r.ambiguous


def test_duration_mismatch_never_auto():
    r = choose([cand("Song", "Artist", 100)], "Artist", "Song", None, 300, 0.8)
    assert r.best is None or r.ambiguous


def test_ambiguous_two_versions_different_lyrics():
    a = cand("Song", "Artist", 200, plain="first lyrics entirely different words here " * 5)
    b = cand("Song", "Artist", 201, plain="zzz qqq completely unrelated text yyy " * 5)
    r = choose([a, b], "Artist", "Song", None, 200, 0.8)
    assert r.best is not None and r.ambiguous


def test_similarity_containment():
    assert similarity("Los Prisioneros", "Prisioneros") > 0.8
