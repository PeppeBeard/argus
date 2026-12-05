"""MAIN PC LANE — ARCHITECTURE v2 pilot (local rig telemetry).
Declarative content spec: collect stays psutil+nvidia-smi; render builds
{pre, heroes, groups} for the HOST layout engine (hybrid/cards/rows).
"""
import importlib
import lane_layout
importlib.reload(lane_layout)   # shared lane look: edits go live on the next lane save
import subprocess
import time

import psutil

import argus_config as _cfg

LANE_ID = "katana"
TITLE = (_cfg.board_self()[0] or "MAIN PC").upper()   # board_host.name in config
RENDER_FN = "render_katana"
COLLECT_KEYS = [
    "cpu", "cores_hot", "ram_pct", "ram_total_gb", "disks",
    "net_sent_mb", "net_recv_mb", "net_up_bps", "net_down_bps",
    "gpu_name", "gpu_util", "gpu_mem_used", "gpu_mem_total", "gpu_temp",
]
CONSUME_KEYS = []

_CREATE_NO_WINDOW = 0x08000000
_PREV_NET = (0, 0, 0)   # (bytes_sent, bytes_recv, ts) shadow for rate calc


def collect(ctx):
    """Local PC snapshot — mirrors the monolith's collect_pc()."""
    d = {}
    try:
        d["cpu"] = psutil.cpu_percent(interval=None)
        d["cores_hot"] = sum(
            1 for p in psutil.cpu_percent(interval=None, percpu=True) if p > 80)
        vm = psutil.virtual_memory()
        d["ram_pct"] = vm.percent
        d["ram_total_gb"] = round(vm.total / 1024**3)
        disks = []
        for part in psutil.disk_partitions(all=False):
            try:
                u = psutil.disk_usage(part.mountpoint)
                disks.append({"mount": part.mountpoint, "pct": u.percent,
                              "free_gb": round(u.free / 1024**3)})
            except OSError:
                pass
        d["disks"] = disks
        n = psutil.net_io_counters()
        d["net_sent_mb"] = round(n.bytes_sent / 1024**2)
        d["net_recv_mb"] = round(n.bytes_recv / 1024**2)
        # true rates since last collect (clean after-boot trend, not lifetime avg)
        global _PREV_NET
        now = time.time()
        p_sent, p_recv, p_ts = _PREV_NET
        dt = now - p_ts if p_ts else 0
        d["net_up_bps"] = round(max(0, n.bytes_sent - p_sent) / dt) if dt > 0.5 else None
        d["net_down_bps"] = round(max(0, n.bytes_recv - p_recv) / dt) if dt > 0.5 else None
        _PREV_NET = (n.bytes_sent, n.bytes_recv, now)
        try:
            s = subprocess.run(
                ["nvidia-smi",
                 "--query-gpu=name,utilization.gpu,memory.used,memory.total,"
                 "temperature.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=10,
                creationflags=_CREATE_NO_WINDOW)
            if s.returncode == 0 and s.stdout.strip():
                p = [x.strip() for x in s.stdout.strip().splitlines()[0].split(",")]
                if len(p) == 5:
                    d["gpu_name"] = p[0]
                    d["gpu_util"] = p[1]
                    d["gpu_mem_used"] = p[2]
                    d["gpu_mem_total"] = p[3]
                    d["gpu_temp"] = p[4]
        except Exception:
            pass
    except Exception as e:
        d["_err"] = str(e)
    return d


CSS = lane_layout.css("#lkatana") + """
/* katana lane extras (engine owns the uniform classes) */
"""

BODY_HTML = (
    '<div id="lkatana">'
    '<div id="lkatana-body">> waking up...</div>'
    '</div>'
)

RENDER_JS = r"""
function render_katana(d){
  const pc = d.katana || {};
  const el = document.getElementById('lkatana-body');
  if(!el) return;
  if(pc._err){ el.innerHTML = '<div style="color:var(--purple)">&gt; lane error: '
    + esc(pc._err) + '</div>'; return; }
  // ---- heroes ----
  const heroes = [];
  if(pc.cpu != null) heroes.push({ num: String(Math.round(pc.cpu)), unit: '%',
    lab: 'CPU', alert: pc.cpu >= 90 });
  if(pc.ram_pct != null) heroes.push({ num: String(Math.round(pc.ram_pct)), unit: '%',
    lab: 'RAM \u00B7 ' + (pc.ram_total_gb || '?') + ' GB', alert: pc.ram_pct >= 90 });
  if(pc.gpu_name && pc.gpu_util != null){
    heroes.push({ num: String(Math.round(parseFloat(pc.gpu_util))), unit: '%',
      lab: 'GPU \u00B7 ' + esc(pc.gpu_temp) + '\u00B0C',
      alert: (parseFloat(pc.gpu_util) >= 95 || parseFloat(pc.gpu_temp) >= 85) });
  }
  // ---- groups ----
  const groups = [];
  const gpu = [];
  if(pc.gpu_name){
    const vr = pc.gpu_mem_total
      ? Math.round(100 * parseInt(pc.gpu_mem_used) / parseInt(pc.gpu_mem_total)) : 0;
    gpu.push({ lab: 'GPU',
      val: esc(pc.gpu_name.split('NVIDIA ')[1] || pc.gpu_name) });
    gpu.push({ lab: 'VRAM',
      val: esc(pc.gpu_mem_used + ' / ' + pc.gpu_mem_total + ' MiB'),
      pct: vr, hot: vr >= 90 });
    groups.push({ t: 'GPU', cards: gpu });
  }
  const drives = [];
  for(const x of pc.disks || []){
    drives.push({ lab: 'DISK ' + esc(x.mount),
      val: x.pct.toFixed(0) + '% \u00B7 ' + x.free_gb + ' GB free',
      pct: x.pct, hot: x.pct >= 85 });
  }
  if(drives.length) groups.push({ t: 'DRIVES', cards: drives });
  const net = [
    { lab: 'SENT', val: (pc.net_sent_mb || '?') + ' MB' },
    { lab: 'RECV', val: (pc.net_recv_mb || '?') + ' MB' } ];
  groups.push({ t: 'NET TOTALS', cards: net });

  /* NET GRAPH: down (solid pink) + up (dotted red) byte-rate trend */
  const graph = {
    label: 'NET \u2014 B/S', canvasId: 'ng-katana',
    series: [
      { name: 'DOWN', color: '#FF2A6D', dotted: false,
        data: pc.net_down_bps || 0 },
      { name: 'UP',   color: '#FF003C', dotted: true,
        data: pc.net_up_bps || 0 } ]
  };
  LANE_GRAPHS.katana = graph;

  laneSetHtml(el, laneBodyHtml({ heroes: heroes, groups: groups, graph: graph }));
}
"""
