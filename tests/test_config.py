import json

from airplay_yt import config


def test_load_defaults_creates_file(tmp_path):
    path = str(tmp_path / "sub" / "config.json")
    cfg = config.load(path)
    assert cfg["player"]["mode"] == "fullscreen"
    with open(path) as f:
        assert json.load(f)["player"]["screen"] == "HDMI-1"


def test_load_merges_user_overrides(tmp_path):
    path = str(tmp_path / "config.json")
    with open(path, "w") as f:
        json.dump({"player": {"mode": "windowed", "window_scale": 3}}, f)
    cfg = config.load(path)
    assert cfg["player"]["mode"] == "windowed"
    assert cfg["player"]["window_scale"] == 3
    assert cfg["player"]["screen"] == "HDMI-1"  # default kept


def test_load_bad_json_falls_back(tmp_path):
    path = str(tmp_path / "config.json")
    path and open(path, "w").write("{oops")
    cfg = config.load(path)
    assert cfg["player"]["mode"] == "fullscreen"
