#!/bin/bash
# Start the airplay-yt receiver (advertises as "AirPlay-YT" on the LAN).
cd "$(dirname "$0")"
exec python3 -m airplay_yt "$@"
