#!/bin/sh
# Nightly restart: the container updates yt-dlp on every start. Only when nobody is listening.
#   10 6 * * * root /opt/issa-wave/scripts/nightly-update.sh
DIR=${DIR:-/opt/issa-wave}
grep -q '"now": null' $DIR/state/state.json || exit 0
docker restart ${C:-issa-wave}
