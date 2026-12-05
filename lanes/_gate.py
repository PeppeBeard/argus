"""Gate the tile board: parse all, then node --check the FULL composed JS."""
import ast, subprocess, sys, importlib.util, os

LD = os.path.dirname(os.path.abspath(__file__))
for f in ('lane_composer_prototype.py', 'manifest.py', 'katana_lane.py',
          'nas_lane.py', 'torrentpi_lane.py', 'fleet.py', 'linux_lane.py'):
    ast.parse(open(os.path.join(LD, f), encoding='utf-8').read())
    print('parse OK:', f)

spec = importlib.util.spec_from_file_location('proto', os.path.join(LD, 'lane_composer_prototype.py'))
proto = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proto)

installed = proto.load_installed()
proto.fleet.boot_lanes(installed)          # ADD + lanes from config.json
# and one LINUX BOX built from scratch, so its JS is gated even with none
probe = proto.fleet.build({'id': 'lx_gate_probe', 'type': 'linux',
                           'machine': 'gate_probe', 'title': 'probe'})
installed.setdefault(probe.LANE_ID, probe)
proto.verify_contracts(installed)
js = proto.build_static_js(installed)

p = os.path.join(LD, '_chk.js')
open(p, 'w', encoding='utf-8').write(js)
r = subprocess.run(['node', '--check', p], capture_output=True, text=True)
os.remove(p)
if r.returncode != 0:
    print('JS GATE FAIL:')
    print(r.stderr.encode('ascii', 'replace').decode()[:600])
    sys.exit(1)
print('JS GATE: composed board OK (', len(js), 'chars )')
