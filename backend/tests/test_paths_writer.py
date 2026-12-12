import os

import pytest

from app.lyrics.writer import LrcConflict, write_lrc
from app.paths import UnsafePathError, resolve_in_music


def test_path_traversal_rejected(env):
    for bad in ["../etc/passwd", "/etc/passwd", "a/../../x", "", "a\x00b"]:
        with pytest.raises(UnsafePathError):
            resolve_in_music(bad)


def test_symlink_escape_rejected(env):
    outside = env["tmp"] / "outside"
    outside.mkdir()
    os.symlink(outside, env["music"] / "link")
    with pytest.raises(UnsafePathError):
        resolve_in_music("link/song.mp3")


def test_atomic_write_and_no_overwrite(env):
    (env["music"] / "A").mkdir()
    (env["music"] / "A" / "s.mp3").write_bytes(b"x")
    res = write_lrc("A/s.mp3", "[00:01.00]hola\n")
    assert res.path.read_text() == "[00:01.00]hola\n"
    assert not res.overwritten
    with pytest.raises(LrcConflict):
        write_lrc("A/s.mp3", "[00:01.00]otra\n")
    assert res.path.read_text() == "[00:01.00]hola\n"
    # sin temporales residuales en la biblioteca
    assert [p.name for p in (env["music"] / "A").iterdir()] == sorted(["s.mp3", "s.lrc"]) or \
        sorted(p.name for p in (env["music"] / "A").iterdir()) == ["s.lrc", "s.mp3"]


def test_explicit_overwrite_backs_up_original(env):
    (env["music"] / "s.mp3").write_bytes(b"x")
    (env["music"] / "s.lrc").write_text("original")
    res = write_lrc("s.mp3", "[00:01.00]nueva\n", overwrite=True)
    assert res.overwritten and res.backup_path and res.backup_path.read_text() == "original"
    assert (env["music"] / "s.lrc").read_text() == "[00:01.00]nueva\n"


def test_refuses_symlink_target(env):
    (env["music"] / "s.mp3").write_bytes(b"x")
    os.symlink(env["tmp"] / "elsewhere.lrc", env["music"] / "s.lrc")
    with pytest.raises((LrcConflict, UnsafePathError)):
        write_lrc("s.mp3", "[00:01.00]x\n", overwrite=True)
    assert not (env["tmp"] / "elsewhere.lrc").exists()
