#!/usr/bin/env bash
# One half of an NSE session on a cloud runner (a runner job may last at most 6 hours):
#   the paper bot itself (auto.py run-day --until ...),
#   the market-mood reads at fixed IST times (auto.py mood),
#   and a save of trader/ to the state-nse branch every 5 minutes, so a lost runner loses little.
# Usage: ci/nse-session.sh [HH:MM]   (stop time, IST; default 12:05 before 11:00, else the close)
set -uo pipefail
cd "$(dirname "$0")/.."

ist() { TZ=Asia/Kolkata date "$@"; }
mins() { local h=${1%%:*} m=${1##*:}; echo $((10#$h * 60 + 10#$m)); }

until_at=${1:-}
if [ -z "$until_at" ]; then
  if [ "$(mins "$(ist +%H:%M)")" -lt "$(mins 11:00)" ]; then until_at=12:05; else until_at=15:25; fi
fi
echo "session half until $until_at IST"

mood_loop() {
  trap 'exit 0' TERM
  for t in 08:50 09:25 10:30 11:30 12:30 13:30 14:30; do
    [ "$(mins "$t")" -ge "$(mins "$until_at")" ] && break
    wait_s=$(( $(mins "$t") * 60 - $(mins "$(ist +%H:%M)") * 60 - 10#$(ist +%S) ))
    [ "$wait_s" -lt -300 ] && continue          # more than 5 minutes late: skip this read
    [ "$wait_s" -gt 0 ] && { sleep "$wait_s" & wait $!; }
    python3 trader-auto/auto.py mood || echo "mood read failed at $t"
  done
}

sync_loop() {
  trap 'exit 0' TERM                            # runs between pushes, never in the middle of one
  while true; do
    sleep 300 & wait $!
    ci/state.sh push state-nse trader "nse live $(ist '+%F %H:%M')" || echo "state save failed; next try in 5 minutes"
  done
}

mood_loop & mood_pid=$!
sync_loop & sync_pid=$!
python3 trader-auto/auto.py run-day --until "$until_at"
rc=$?
kill -TERM "$sync_pid" "$mood_pid" 2>/dev/null
wait 2>/dev/null
exit $rc
