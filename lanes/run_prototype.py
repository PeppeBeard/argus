"""Boot the v2 prototype LIVE with the real host heartbeat — the actual
prototype window, staying open. Run this to SEE it."""
import importlib.util, sys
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
    import argus_taskbar
    argus_taskbar.set_process_aumid()
    proto.main()
