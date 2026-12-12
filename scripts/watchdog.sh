#!/bin/sh
# Restarts Issa Wave if it crashed or froze. Run every minute from cron, e.g.:
#   * * * * * root /opt/issa-wave/scripts/watchdog.sh
DIR=${DIR:-/opt/issa-wave}          # folder with docker-compose.yml and state/
C=${C:-issa-wave}                    # container name
S=$DIR/state
if [ "$(docker inspect -f '{{.State.Running}}' $C 2>/dev/null)" != true ]; then
  echo "$(date '+%F %T') container stopped, starting" >> /var/log/issa-wave-watchdog.log
  docker start $C
  exit 0
fi
started=$(date -d "$(docker inspect -f '{{.State.StartedAt}}' $C)" +%s)
now=$(date +%s)
[ $((now - started)) -lt 240 ] && exit 0          # give it time to log in after a start
hb=$(cat $S/heartbeat 2>/dev/null || echo 0)       # the bot writes this every 20 s
if [ $((now - hb)) -gt 150 ]; then
  echo "$(date '+%F %T') no heartbeat for $((now - hb)) s, restarting" >> /var/log/issa-wave-watchdog.log
  echo hang > $S/restart-reason                    # the bot tells the channel why it restarted
  docker restart $C
fi
