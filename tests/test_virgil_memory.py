"""VIRGIL's memory: /remember, /notes, /forget write the owner's private
virgil_notes.md in ARGUS_HOME and the notes reach the model's system prompt.
No Ollama needed: memory commands work even while VIRGIL is asleep."""
import os
import sys
import tempfile

HOME = tempfile.mkdtemp(prefix="argus-virgil-mem-")
os.environ["ARGUS_HOME"] = HOME
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import local_ai as ai             # noqa: E402
import overwatch_auth             # noqa: E402

overwatch_auth.unlocked = lambda: True
ai.rail = lambda *a, **k: None    # keep the rail out of it


def notes_text():
    return ai.NOTES.read_text(encoding="utf-8")


def test_notes_live_in_argus_home_not_repo():
    assert str(ai.NOTES).startswith(HOME)


def test_remember_appends_and_feeds_the_prompt():
    ok, why = ai.send("/remember NAS parity drive is the 8TB WD")
    assert ok and "#1" in why
    ok, why = ai.send("/remember   TorrentPi\nreboots   at 04:00 ")
    assert ok and "#2" in why
    t = notes_text()
    assert t.startswith("# VIRGIL's memory")          # header made once
    assert "- TorrentPi reboots at 04:00  (" in t      # one line, squashed
    sysmsg = ai._system()
    assert "NAS parity drive is the 8TB WD" in sysmsg
    assert "VIRGIL's memory" not in sysmsg             # comments stay out


def test_remember_rejects_junk_and_dupes():
    assert not ai.command("/remember")[0]
    assert not ai.command("/remember " + "x" * 400)[0]
    ok, why = ai.command("/remember nas parity drive is the 8TB WD")
    assert ok and "already" in why
    ai.command("/remember # sneaky comment")
    assert "sneaky comment" in ai._notes()             # '#' stripped, kept


def test_notes_and_forget():
    seen = []
    ai._say = lambda lines, **k: seen.extend(lines)
    ok, _ = ai.command("/notes")
    assert ok and seen[0].startswith("1. - NAS parity")
    n = len(ai._numbered())
    assert not ai.command("/forget 99")[0]
    ok, why = ai.command("/forget torrentpi")
    assert ok and "#2" in why and "TorrentPi" not in notes_text()
    assert len(ai._numbered()) == n - 1
    assert "TorrentPi" in ai.NOTES.with_name("virgil_notes.md.bak").read_text(
        encoding="utf-8")
    ok, why = ai.command("/forget last")
    assert ok and "sneaky" in why
    assert not ai.command("/forget nothing-like-this")[0]


def test_full_notes_refuse():
    ai.NOTES_MAX, real = 200, ai.NOTES_MAX
    try:
        assert not ai.command("/remember " + "y" * 250)[0]
        ok, why = ai.command("/remember " + "z" * 180)
        assert not ok and "full" in why
    finally:
        ai.NOTES_MAX = real


def test_locked_board_refuses():
    overwatch_auth.unlocked = lambda: False
    try:
        ok, why = ai.send("/remember nope")
        assert not ok and "locked" in why
    finally:
        overwatch_auth.unlocked = lambda: True
