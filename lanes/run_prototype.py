"""Boot the v2 prototype LIVE with the real host heartbeat — the actual
prototype window, staying open. Run this to SEE it."""
import importlib.util, sys
from pathlib import Path

LD = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('proto', LD / 'lane_composer_prototype.py')
proto = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proto)

if __name__ == '__main__':
    # Own taskbar identity, so Windows shows the window icon instead of
    # grouping the board under pythonw.exe's Python icon.
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('Argus.HUD.Board')
    except Exception:
        pass
    proto.main()
