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
        # mpv output selection: a Wayland/X11 output name like "HDMI-1"
        # (see `mpv --fs-screen-name`, `xrandr`, or GNOME Settings) is
        # preferred — indices shift with enumeration order. Integers and
        # "all"/"current" are passed to --screen/--fs-screen instead.
        "screen": "HDMI-1",
        # windowed mode only: --window-scale (2.0 = 2x video size)
        "window_scale": 2.0,
        # windowed mode only: --geometry "+X+Y" or "WxH+X+Y" (X11)
        "window_geometry": None,
    },
    "subtitles": {
        # first matching rendition is marked DEFAULT so mpv auto-enables
        # it; others stay selectable. cht/chs = traditional/simplified
        # Chinese (mpv-style codes), rest are BCP-47 prefixes.
        # empty = leave the playlist's own DEFAULT flags alone.
        "preferred_languages": [],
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
