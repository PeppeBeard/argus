"""LANE LAYOUT - shared in-tile organization for the v2 data lanes (not a lane).

2026-12-05: "the data cards in every lane feel scattered". One look for
every lane body the host layout engine (laneBodyHtml) draws:
  * section headers: red tick + label + fading rule, same gap above/below
  * one card grid: 2 columns, 4 when the tile is dragged wide (container
    query on the lane root), an odd last card spans the row (no orphans)
  * every card the same minimum height, a card's bar sits on its floor,
    so cards with and without bars line up
  * hero row: equal-width, equal-height tiles
  * status tags (SSH/HTTP/FEED...) one tidy strip, net graph same margins
Colors/backings stay with HOST_CSS + board_resize.CSS (dark cards) - this
only touches geometry and the section headers.

WHY PER LANE (scoped), not one host <style>: lane CSS hot-reloads, host CSS
needs a board restart. Each lane does
    import lane_layout; importlib.reload(lane_layout)
    CSS = lane_layout.css("#lkatana") + <its own extras>
so an edit here goes live the next time any lane file is saved (the reload
picks up this file). LAYOUT: ROWS mode (.rows) is left alone on purpose.
"""


def css(scope):
    s = scope
    return f"""
/* ==== LANE LAYOUT (lane_layout.py) for {s} ==== */
{s} {{ container-type:inline-size; }}
{s} .hero-row {{ display:grid; grid-auto-flow:column; grid-auto-columns:minmax(0,1fr);
  gap:5px; margin:0 0 2px 0; }}
{s} .hero {{ min-height:46px; box-sizing:border-box; display:flex; flex-direction:column;
  justify-content:center; padding:6px 6px 5px; }}
{s} .hero .num {{ white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
{s} .grp {{ display:flex; align-items:center; gap:6px; margin:11px 0 5px 0;
  padding:0; border:none; color:var(--red); font-size:9px; letter-spacing:1.5px; }}
{s} .grp::before {{ content:''; flex:0 0 3px; height:9px; background:var(--red);
  box-shadow:0 0 4px rgba(255,0,60,.7); }}
{s} .grp::after {{ content:''; flex:1 1 auto; height:1px;
  background:linear-gradient(90deg, rgba(255,0,60,.40), rgba(255,0,60,0)); }}
{s} .grid {{ grid-template-columns:repeat(2, minmax(0,1fr)); gap:5px; }}
{s} .grid > .card:last-child:nth-child(odd) {{ grid-column:1 / -1; }}
{s} .card {{ min-height:40px; box-sizing:border-box; display:flex; flex-direction:column;
  padding:5px 8px 6px; }}
{s} .card .lab {{ margin-bottom:2px; white-space:nowrap; overflow:hidden;
  text-overflow:ellipsis; }}
{s} .card .val {{ line-height:1.3; }}
{s} .card .bar {{ margin-top:auto; padding-top:0; }}
{s} .card .val + .bar {{ margin-top:auto; }}
{s} .card:has(.bar) .val {{ margin-bottom:4px; }}
{s} .netgraph {{ margin:11px 0 2px 0; }}
{s} .tp-tag, {s} .np-tag {{ margin:0 4px 4px 0; }}
@container (min-width:720px) {{
  {s} .grid {{ grid-template-columns:repeat(4, minmax(0,1fr)); }}
  {s} .grid > .card:last-child:nth-child(odd) {{ grid-column:auto; }}
}}
"""
