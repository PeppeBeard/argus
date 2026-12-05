"""PI - Raspberry Pi specifics: model, and the firmware's undervoltage /
throttling flags (a weak PSU shows here long before it corrupts the SD).
vcgencmd needs the 'video' group; without it the model still shows."""
ID = "pi"
TITLE = "RASPBERRY PI"
ORDER = 20

DETECT = ("grep -q -i raspberry /proc/device-tree/model 2>/dev/null || exit 0; "
          "tr -d '\\0' < /proc/device-tree/model; echo")

FLAGS = [(0, "UNDERVOLT NOW"), (1, "FREQ CAPPED NOW"), (2, "THROTTLED NOW"),
         (3, "TEMP LIMIT NOW"), (16, "undervolted since boot"),
         (17, "freq capped since boot"), (18, "throttled since boot"),
         (19, "temp limit since boot")]


def detect(lines):
    model = " ".join(l.strip() for l in lines if l.strip())
    return {"state": "ok", "model": model} if model else None


def poll(info, tick):
    return "vcgencmd get_throttled 2>/dev/null"


def parse(lines, info, prev):
    for l in lines:
        if "throttled=" in l:
            try:
                return {"throttled": int(l.split("=")[1].strip(), 16)}, prev
            except ValueError:
                pass
    return {"throttled": None}, prev


def view(data, info):
    model = info.get("model", "Raspberry Pi").replace("Raspberry Pi", "PI").replace(
        " Model ", " ").replace(" Rev ", " r")
    t = data.get("throttled")
    tags = [(model.upper(), True, info.get("model", ""))]
    cards = []
    if t is None:
        cards.append({"key": "pi:power", "lab": "POWER / THROTTLE",
                      "val": "unknown (board account not in 'video' group)",
                      "short": "?"})
    else:
        now = [txt for bit, txt in FLAGS if bit < 16 and t >> bit & 1]
        past = [txt for bit, txt in FLAGS if bit >= 16 and t >> bit & 1]
        if now:
            tags.append((now[0], False, ", ".join(now)))
        cards.append({"key": "pi:power", "lab": "POWER / THROTTLE",
                      "val": ", ".join(now + past) or "clean since boot",
                      "short": "OK" if not now else "WARN",
                      "hot": bool(now), "alarm": t & 1 == 1})
    return {"tags": tags, "cards": cards}
