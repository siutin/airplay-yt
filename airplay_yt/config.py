"""User configuration, persisted at ~/.config/airplay-yt/config.json.

Created with defaults on first run. `player` controls how mpv's window
opens; `window_scale`/`window_geometry`/`screen` are written back when
mpv quits in windowed mode so the last placement is remembered.
"""
import copy
import json
import logging
import os

log = logging.getLogger("airplay-yt")

PATH = os.environ.get(
    "AIRPLAY_YT_CONFIG",
    os.path.expanduser("~/.config/airplay-yt/config.json"))

DEFAULTS = {
    "player": {
        # "fullscreen" | "maximized" | "windowed"
        "mode": "fullscreen",
        # mpv --screen/--fs-screen: display index in compositor
        # enumeration order ("2" = HDMI-1 = the external monitor on this machine;
        # GNOME mutter order: DP-2, DP-3, HDMI-1). This mpv build does
        # not accept output names, only indices 0-32 / all / current.
        "screen": "2",
        # windowed mode only: --window-scale (2.0 = 2x video size)
        "window_scale": 2.0,
        # windowed mode only: --geometry "+X+Y" or "WxH+X+Y" (X11)
        "window_geometry": None,
    },
    "ads": {
        # items whose delivered playlist totals less than this many
        # seconds are treated as ads: never played, instantly reported
        # as ended so the phone advances its queue. 0 = play everything.
        # NOTE: the phone rejects an instant-EOF item — it tears down and
        # retries the same item instead of advancing, so this is off by
        # default. Also skips real short content (e.g. Shorts).
        "skip_shorter_than_seconds": 0,
    },
    "subtitles": {
        # first matching rendition is marked DEFAULT so mpv auto-enables
        # it; others stay selectable. cht/chs = traditional/simplified
        # Chinese (mpv-style codes), rest are BCP-47 prefixes.
        "preferred_languages": ["cht", "chs", "eng"],
    },
}


def load(path=PATH):
    cfg = copy.deepcopy(DEFAULTS)
    try:
        with open(path) as f:
            user = json.load(f)
        for sect, vals in user.items():
            cfg.setdefault(sect, {}).update(vals)
    except FileNotFoundError:
        save(cfg, path)
    except (json.JSONDecodeError, AttributeError) as e:
        log.warning("config %s unreadable (%s), using defaults", path, e)
    return cfg


def save(cfg, path=PATH):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
    except OSError as e:
        log.warning("config %s not saved: %s", path, e)
