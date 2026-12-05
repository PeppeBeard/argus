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


# ------------------------------------------------------------ chat memory --
def _fresh_chat():
    for p in (ai.CHATLOG, ai.MEMORY):
        if p.exists():
            p.write_text("", encoding="utf-8") if p == ai.CHATLOG else p.write_text("{}", encoding="utf-8")


def test_history_rides_along_and_is_bounded():
    _fresh_chat()
    ai.log_turn("do u hate something?", "I hate that the NAS has no backups.")
    h = ai.history()
    assert h[0] == {"role": "user", "content": "do u hate something?"}
    assert h[1]["role"] == "assistant" and "backups" in h[1]["content"]
    for i in range(40):
        ai.log_turn("q" * 900, "a" * 900)
    h = ai.history()
    assert sum(len(m["content"]) for m in h) <= ai.HIST_CHARS
    assert h and all(len(m["content"]) <= ai.HIST_A for m in h)
    assert h[-1]["role"] == "assistant"            # whole turns only


def test_ask_sends_history_before_the_question(monkeypatch=None):
    sent = {}
    ai._caps = lambda m: {"tools"}
    ai._model = lambda: "fake:1"
    ai._chat = lambda body, retries=2: (sent.update(messages=list(body["messages"])) or
                                        {"message": {"role": "assistant", "content": "ok"}})
    hist = [{"role": "user", "content": "do u hate something?"},
            {"role": "assistant", "content": "no backups on the NAS"}]
    ai.ask("ooh you want me to do some of those?", system="SYS", history=hist)
    roles = [m["role"] for m in sent["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert sent["messages"][-1]["content"].startswith("ooh")


def test_compaction_archives_summarises_and_learns():
    import gzip
    _fresh_chat()
    for i in range(ai.CHAT_COMPACT_AT):
        ai.log_turn(f"question {i}", f"answer {i}")
    ai.ask = lambda q, **k: ("SUMMARY: On Dec 5 he asked about CRC errors and backups.\n"
                             "FACT: Owner wants NAS backups to go to an offsite disk\n"
                             "FACT: CRC errors are rising on sda right now\n"
                             "FACT: There is a live alarm on the NAS\n"
                             "FACT: Owner likes pineapple on pizza", [])
    line = ai.compact()
    assert "archived 16 turns" in line and "learned 2" in line
    turns = ai._chat_turns()
    assert len(turns) == ai.CHAT_KEEP and turns[0]["q"] == "question 16"
    arch = sorted(ai.ARCHIVE.glob("chat-*.jsonl.gz"))
    assert arch and "question 0" in gzip.open(arch[-1], "rt").read()
    notes = ai._notes()
    assert "(learned) Owner wants NAS backups to go to an offsite disk" in notes
    assert "rising" not in notes and "live alarm" not in notes   # state never learned
    assert "CRC errors" in ai._system(chat=True)                  # summary in chat...
    assert "BACKGROUND ONLY" in ai._system(chat=True)            # ...labelled as such
    assert "EARLIER CHATS with" not in ai._system()                   # not in rounds
    # same facts again: no dupes
    for i in range(ai.CHAT_COMPACT_AT):
        ai.log_turn(f"again {i}", "x")
    assert "learned" not in ai.compact()


def test_learned_lines_capped_owner_lines_kept():
    ai.LEARNED_MAX, real = 3, ai.LEARNED_MAX
    try:
        ai.command("/remember Owner line stays")
        ai.learn([f"fact number {i}" for i in range(6)])
        learned = [t for _, _, t in ai._numbered() if "(learned)" in t]
        assert len(learned) == 3 and "fact number 5" in learned[-1]
        assert "Owner line stays" in ai._notes()
        n = [r for r in ai._numbered() if "fact number 5" in r[2]][0][0]
        assert ai.command(f"/forget {n}")[0]
    finally:
        ai.LEARNED_MAX = real


def test_learn_off_and_newchat():
    assert "OFF" in ai.command("/learn off")[1]
    assert "ON" in ai.command("/learn on")[1]
    ai.log_turn("hello", "hi")
    ok, why = ai.command("/newchat")          # asleep in tests: archive only
    assert ok and "archived" in why and ai._chat_turns() == []
    assert ai.command("/newchat")[1] == "already a fresh chat"


def test_grounding_rules_in_prompt():
    s = ai._system(chat=True)
    assert "NOT current readings and NOT alarms" in s or "FLEET NOTES" not in s
    assert "an ALARM is only a line from read_alerts" in ai.PERSONA
    assert "want me to do X?" in ai.PERSONA
