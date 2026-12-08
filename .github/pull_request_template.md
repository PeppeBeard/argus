<!-- Not a lane? Delete the lane section and describe the change. -->

## What and why


## New or changed lane

- Lane id:
- What it shows (one line):
- Internet hosts it calls, and why each one (or "none"):
- What a **locked** board shows on this tile:
- Config it reads outside its own `lane_settings` block, and why (or "none"):

Checklist ([docs/lanes/AUTHORING.md](../docs/lanes/AUTHORING.md), [TRUST.md](../docs/lanes/TRUST.md)):

- [ ] `python scripts/check-lane.py <id>` passes
- [ ] `python scripts/privacy-scan.py` is clean on my branch
- [ ] The PR touches only `lanes/<id>_lane.py`, `lanes/<id>.lane.json` and at most one `manifest.py` line
- [ ] No new dependencies, and no code that downloads or loads other code
- [ ] I tried it on my own board (ADD +), including with the board locked
