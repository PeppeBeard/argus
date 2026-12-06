"""Boot the v2 prototype LIVE with the real host heartbeat — the actual
prototype window, staying open. Run this to SEE it."""
import importlib.util, json, os, sys, time
from pathlib import Path

LD = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('proto', LD / 'lane_composer_prototype.py')
proto = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proto)

if __name__ == '__main__':
    # Own taskbar identity, so Windows shows the Argus eye instead of
    # grouping the board under pythonw.exe's Python icon. Must run before
    # the window exists; the window itself is stamped in proto.main().
    sys.path.insert(0, str(LD))
    import argus_config
    import argus_taskbar
    # The owner closing the window is a real exit, not a crash: the
    # watchdog sees this marker and stands down instead of respawning.
    # A crash (exception) or a kill never writes it, so those still respawn.
    closed = argus_config.STATE_DIR / "closed_by_user.json"
    try:
        closed.unlink()                      # stale from an earlier close
    except OSError:
        pass
    argus_taskbar.set_process_aumid()
    proto.main()                             # returns when the window is closed
    try:
        argus_config.ensure_dirs()
        closed.write_text(json.dumps({"pid": os.getpid(), "ts": time.time()}),
                          encoding="utf-8")
    except OSError:
        pass
