import logging
import sys

from . import config, discovery, server

if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG if "-v" in sys.argv else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s")
    cfg = config.load()
    name = "AirPlay-YT"
    port = 7000
    pubs = discovery.advertise(name, port)
    try:
        server.run(port, player_cfg=cfg["player"],
                   on_player_quit=lambda: config.save(cfg),
                   ads_seconds=cfg["ads"]["skip_shorter_than_seconds"],
                   sub_langs=cfg["subtitles"]["preferred_languages"])
    finally:
        for p in pubs:
            p.terminate()
