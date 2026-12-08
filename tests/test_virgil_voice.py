"""VIRGIL's voice with a fake engine: what he says and what he never says,
locked = silent, /mute works, nothing is installed or downloaded while the
voice is off. No audio, no PowerShell, no pip. python tests\\test_virgil_voice.py"""
import os
import sys
import tempfile
import threading
import time

HOME = tempfile.mkdtemp(prefix="argus-virgil-voice-")
os.environ["ARGUS_HOME"] = HOME
os.environ["ARGUS_MODELS"] = os.path.join(HOME, "models")   # no real Kokoro/Whisper
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import local_ai as ai             # noqa: E402
import overwatch_auth             # noqa: E402
import virgil_voice as vv         # noqa: E402

UNLOCKED = [True]
overwatch_auth.unlocked = lambda: UNLOCKED[0]
ai.rail = lambda *a, **k: None
ai._maybe_compact = lambda: None
ai._CFG["console"] = None
ai._CFG["snapshot"] = lambda: {}
SPOKEN, RUNS = [], []
vv.speak_now = lambda engine, target, text: SPOKEN.append((engine, target, text))
vv.best_sapi = lambda voices=None: "Microsoft George"


def fake_run(args, **k):
    RUNS.append(list(args))

    class R:
        returncode, stdout, stderr = 0, "", ""
    return R()


vv._run = fake_run


def settle():
    for _ in range(100):
        if vv._Q.unfinished_tasks == 0:
            return
        time.sleep(0.02)


def heard():
    settle()
    out = [t for _, _, t in SPOKEN]
    SPOKEN.clear()
    return out


def test_off_by_default_and_nothing_downloads():
    assert ai._vcfg()["voice"] is False
    assert ai._vcfg()["voice_name"] == "en_GB-alan-medium"
    assert not ai._speak("hello") and not ai._speak_answer(["[gripe] hi"])
    assert not ai.command("/voice test")[0]
    ai.command("/voice en_GB-alan-medium")           # renaming alone fetches nothing
    time.sleep(0.1)
    assert RUNS == [] and heard() == []
    assert not vv.VOICES.exists()


def test_sapi_engine_needs_no_download():
    assert ai._vcfg()["voice_engine"] == "sapi"         # the default
    ok, why = ai.command("/voice on")
    assert ok and "Microsoft George" in why
    time.sleep(0.1)
    assert RUNS == []
    assert ai.command("/voice test")[0]
    assert heard() == ["Good evening, sir. VIRGIL, at your service. The house is in order."]
    assert SPOKEN == []


def test_answers_are_spoken_tags_and_unverified_stripped():
    ai._CHAT_PENDING[0] += 1
    ai._answer("you anything in GRIPE", None)
    assert heard() == ["Gripe is empty. Nothing requires your attention, sir."]
    assert vv.speakable("[board] NAS reachable: SSH up\nGPU 85C ⚠ unverified\n"
                        "(opinion) All quiet. Truly. Very.") == "NAS reachable: SSH up All quiet."


def test_only_error_takes_are_spoken():
    assert not ai._speak_take("WARN", "NAS temp >=55C", "Warm, sir.")
    assert ai._speak_take("ERROR", "qBit UP but VPN DOWN (tunnel leak)",
                          "The tunnel is down. qBit should stop.")
    said = heard()
    assert len(said) == 1 and said[0].startswith("Pardon me, sir. qBit UP but VPN DOWN")


def test_rounds_and_briefs_never_speak():
    import inspect
    for fn in (ai.round_report, ai.morning_brief, ai._report_loop, ai.fixed_brief_lines):
        assert "_speak" not in inspect.getsource(fn)


def test_locked_board_is_silent():
    UNLOCKED[0] = False
    try:
        assert not ai._speak_take("ERROR", "x", "y")
        assert not ai.command("/voice test")[0]
    finally:
        UNLOCKED[0] = True
    gate = threading.Event()
    real = vv.speak_now
    vv.speak_now = lambda e, t, x: (gate.wait(2), SPOKEN.append((e, t, x)))
    try:
        assert ai._speak("first line.") and ai._speak("second line.")
        UNLOCKED[0] = False                           # locks while they wait
        gate.set()
        settle()
        assert [t for _, _, t in SPOKEN] in ([], ["first line."])
    finally:
        UNLOCKED[0] = True
        vv.speak_now = real
        SPOKEN.clear()


def test_mute_and_unmute():
    ok, why = ai.send("/mute")                       # the rail chip: a toggle
    assert ok and "muted" in why and vv.muted()
    assert not ai._speak("nope.") and not ai.command("/voice test")[0]
    assert vv.MUTE_FILE.is_file()                    # survives a board restart
    ok, why = ai.send("/mute")
    assert ok and why == "voice unmuted" and not vv.muted()
    ok, why = ai.send("/mute 1h")
    assert ok and "1 hour" in why and vv.muted()
    assert ai.command("/unmute")[0] and not vv.muted()
    assert ai._speak("back.") and heard() == ["back."]


def test_kokoro_engine_when_its_files_are_there():
    assert vv.engine_for({"voice_engine": "kokoro"})[0] == "sapi"   # not downloaded
    real = vv.kokoro_ready
    vv.kokoro_ready = lambda: True
    try:
        assert vv.engine_for({"voice_engine": "kokoro"}) == ("kokoro", "bm_george")
        assert vv.engine_for({"voice_engine": "auto", "voice_name": "bf_emma"})             == ("kokoro", "bf_emma")
        assert vv.engine_for({"voice_engine": "sapi", "voice_name": "bm_george"})             == ("sapi", "Microsoft George")        # a Kokoro name isn't a SAPI voice
    finally:
        vv.kokoro_ready = real
    assert ai.command("/voice engine kokoro")[0] and ai._vcfg()["voice_engine"] == "kokoro"
    ai.command("/voice engine sapi")


def test_spoken_question_is_never_a_command():
    import virgil_ears as ve
    assert ve.MIC == ai.MIC
    assert ve.clean("  /butler approve abc ") == "butler approve abc"
    seen = []
    real = ai.command
    ai.command = lambda t: seen.append(t) or (True, "x")
    try:
        ok, why = ai.send(ai.MIC + "/use evil:latest")
        assert seen == []                            # went down the question path
        ok, why = ai.send(ai.MIC + "  ")
        assert not ok
    finally:
        ai.command = real
    assert ai._vcfg()["ears"] is False               # opt-in
    assert ai.command("/ears key nope")[0] is False


def test_queue_drops_beyond_two_waiting():
    gate = threading.Event()
    real = vv.speak_now
    vv.speak_now = lambda e, t, x: (gate.wait(2), SPOKEN.append((e, t, x)))
    try:
        before = vv._S["dropped"]
        ok = [ai._speak(f"line {i}.") for i in range(6)]
        assert ok.count(False) >= 3 and vv._S["dropped"] - before >= 3
        gate.set()
        assert len(heard()) <= 3
    finally:
        vv.speak_now = real


def test_auto_never_installs():
    RUNS.clear()
    ai._set_vcfg(voice=False, voice_engine="auto")
    ok, why = ai.command("/voice on")
    assert ok and "Piper" not in why
    ai.command("/voice en_GB-alan-medium")
    time.sleep(0.1)
    assert RUNS == [] and vv._S["setup"] is None


def test_only_engine_piper_sets_piper_up_in_the_argus_folder():
    RUNS.clear()
    ok, why = ai.command("/voice engine piper")
    assert ok and "Setting it up" in why and "GPL" in why
    for _ in range(100):
        if vv._S["setup"] in ("done", "failed"):
            break
        time.sleep(0.02)
    assert RUNS and RUNS[0][:4] == [sys.executable, "-m", "pip", "install"]
    assert RUNS[0][-1] == "piper-tts"
    assert vv._S["setup"] == "failed"                 # fake pip: not really there
    assert str(vv.VOICES).startswith(HOME)
    eng, target = vv.engine_for(ai._vcfg())
    assert (eng, target) == ("sapi", "Microsoft George")   # falls back
    assert not ai.command("/voice not;a|name")[0]


def test_missing_or_bad_engine_falls_back_to_sapi_not_auto():
    real = vv.piper_installed, vv.piper_model
    vv.piper_installed = lambda: True                 # even with Piper ready...
    vv.piper_model = lambda name: vv.VOICES / f"{name}.onnx"
    try:
        assert vv.engine_for({"voice_engine": "auto"})[0] == "piper"
        for vc in ({}, {"voice_engine": None}, {"voice_engine": "bogus"}):
            assert vv.engine_for(vc) == ("sapi", "Microsoft George"), vc
    finally:
        vv.piper_installed, vv.piper_model = real


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
