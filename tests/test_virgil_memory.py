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


# ------------------------------------------------- grounding: G.R.I.P.E. --
# Live on v0.1.3-alpha.3: "you anything in GRIPE" got a 1s, no-tool, six-item
# invented list (SnapRAID sync failed, pending reallocation on drive 3...).
import threading                  # noqa: E402
import gripe_store                # noqa: E402

_REAL_ASK = ai.ask                 # earlier tests swap ai.ask for good


def _capture_rail():
    seen = []
    ai.rail = lambda task, event, msg: seen.append((event, task, msg))
    return seen


def _no_model(*a, **k):
    raise AssertionError("the model must not be called for a gripe question")


def test_gripe_question_empty_board_never_calls_the_model():
    real_ask, real_chat = ai.ask, ai._chat
    ai.ask, ai._chat = _no_model, _no_model
    seen = _capture_rail()
    try:
        assert gripe_store.items() == []
        assert ai._is_gripe_q("you anything in GRIPE")
        assert ai._is_gripe_q("what's on the G.R.I.P.E. board?")
        assert ai._is_gripe_q("any chores for me") and ai._is_gripe_q("my to-do list")
        assert not ai._is_gripe_q("how hot is the NAS?")
        ai._CHAT_PENDING[0] += 1
        ai._answer("you anything in GRIPE", "")
        steps = [m for e, _, m in seen if e == "STEP"]
        assert "checked: gripe board" in steps
        assert any("G.R.I.P.E. is empty" in m for m in steps)
        assert seen[-1][0] == "DONE"
        assert "G.R.I.P.E. is empty" in ai._chat_turns()[-1]["a"]
        # send() answers it even while VIRGIL is asleep (no model picked)
        seen.clear()
        ok, why = ai.send("anything in gripe?")
        assert ok and "gripe board" in why
        for t in threading.enumerate():
            if t.name == "virgil-chat":
                t.join(5)
        assert any("G.R.I.P.E. is empty" in m for _, _, m in seen)
    finally:
        ai.ask, ai._chat = real_ask, real_chat
        ai.rail = lambda *a, **k: None


def test_gripe_question_lists_exactly_the_open_items():
    gripe_store.add_alarm("WARN", "NAS sdb temp 71C", "Check the NAS fan")
    gripe_store.add_owner("buy a backup disk")
    real_ask = ai.ask
    ai.ask = _no_model
    seen = _capture_rail()
    try:
        ai._CHAT_PENDING[0] += 1
        ai._answer("you anything in GRIPE", "")
        steps = [m for e, _, m in seen if e == "STEP"][1:]   # past "checked:"
        assert steps[0] == "[gripe] G.R.I.P.E. has 2 open:"
        assert steps[1] == "[gripe] 1. Check the NAS fan (because: NAS sdb temp 71C, seen 1x)"
        assert steps[2] == "[gripe] 2. buy a backup disk (because: you added it, seen 1x)"
        assert len(steps) == 3
        assert "has 2 open" in ai.t_read_gripe()
        assert "read_gripe" in ai.TOOLS and "read_gripe" in ai.PERSONA
    finally:
        ai.ask = real_ask
        ai.rail = lambda *a, **k: None


def test_chat_question_gets_gripes_and_the_hard_rule():
    sent = {}
    real = (ai.ask, ai._chat, ai._caps, ai._model, ai._maybe_compact)
    ai.ask = _REAL_ASK
    ai._caps = lambda m: {"tools"}
    ai._model = lambda: "fake:1"
    ai._maybe_compact = lambda: None
    ai._chat = lambda body, retries=2: (sent.update(messages=list(body["messages"]))
                                        or {"message": {"role": "assistant",
                                                        "content": "ok"}})
    try:
        ai._CHAT_PENDING[0] += 1
        ai._answer("do u hate something?", "")
        q = sent["messages"][-1]["content"]
        assert q.startswith("do u hate something?")
        assert "[alarm]" in q and "Opinion and banter" in q        # tag rule
        assert "[G.R.I.P.E. open items: 1. Check the NAS fan" in q
        assert "buy a backup disk" in q
        assert ai.HARD_RULE in q
        assert ai.HARD_RULE in sent["messages"][0]["content"]       # system too
        assert "Never list an alarm, failure, number or item" in ai.PERSONA
    finally:
        ai.ask, ai._chat, ai._caps, ai._model, ai._maybe_compact = real


def test_read_alerts_separates_alarms_from_activity():
    ai.ACTIVITY.parent.mkdir(parents=True, exist_ok=True)
    ai.ACTIVITY.write_text(
        "STEP|LUMO REPLY|Darner build verified, ready for game test\n"
        "WARN|ARGUS ROUND|NAS sdb temp 71C\n"
        "WARN|DARNER-CHECK|profile dropped, falling back\n"
        "DONE|DARNER-CHECK|built clean in 38s\n", encoding="utf-8")
    out = ai.t_read_alerts(40)
    head, _, other = out.partition("OTHER RAIL ACTIVITY (not alarms")
    assert head.startswith("RULEBOOK ALARMS (WARN/ERROR from ARGUS ROUND):")
    assert "WARN|ARGUS ROUND|NAS sdb temp 71C" in head
    assert "LUMO REPLY" not in head and "DARNER-CHECK" not in head
    assert "STEP|LUMO REPLY|Darner build verified" in other
    assert "WARN|DARNER-CHECK|profile dropped" in other
    assert "ARGUS ROUND" not in other
    ai.ACTIVITY.write_text("STEP|LUMO REPLY|hi\n", encoding="utf-8")
    assert "RULEBOOK ALARMS (WARN/ERROR from ARGUS ROUND):\nnone" in ai.t_read_alerts()


def test_history_tags_my_earlier_replies():
    _fresh_chat()
    ai.log_turn("anything in gripe?", "1. SnapRAID sync failed")
    h = ai.history()
    assert h[0]["content"] == "anything in gripe?"
    assert h[1]["content"] == "(my earlier reply, not data) 1. SnapRAID sync failed"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
