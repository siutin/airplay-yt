import logging
import sys

from . import discovery, server

if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG if "-v" in sys.argv else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s")
    name = "AirPlay-YT"
    port = 7000
    pubs = discovery.advertise(name, port)
    try:
        server.run(port)
    finally:
        for p in pubs:
            p.terminate()
