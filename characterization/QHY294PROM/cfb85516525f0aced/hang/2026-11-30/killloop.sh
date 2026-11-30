#!/bin/bash
# Usage: killloop.sh SDK CYCLES (log and outputs go to the folder it is started from). Each cycle starts killee.py,
# waits until it has taken 1 to 3 frames, then SIGKILLs it at a random point (0 to 2.8 s after a frame start: exposure
# or readout). The next cycle's first frame shows a hang.
export LC_ALL=C
S=$(pwd)
H=$(dirname "$(readlink -f "$0")")
cd "$H/../../../../.." || exit 1
LOG=$S/killloop.log
for i in $(seq 1 "$2"); do
  OUT=$S/killee_$i.out
  .venv/bin/python $H/killee.py "$1" > "$OUT" 2>&1 &
  P=$!
  want=$((RANDOM % 3 + 1))
  until [ "$(grep -c '^START' "$OUT")" -gt "$want" ] || ! kill -0 $P 2>/dev/null; do sleep 0.05; done
  if ! kill -0 $P 2>/dev/null && grep -q 'No camera found' "$OUT"; then
    echo "$(date +%T) cycle $i: no camera found, retry in 3 s" >> $LOG
    sleep 3
    continue
  fi
  if ! kill -0 $P 2>/dev/null; then
    echo "$(date +%T) cycle $i: process ended before kill: $(grep -E '^(FRAME|ERR)' "$OUT" | tail -2 | tr '\n' ' ')" >> $LOG
    exit 3
  fi
  d=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", r/32767*2.8}')
  sleep "$d"
  kill -9 $P; wait $P 2>/dev/null
  echo "$(date +%T) cycle $i: killed ${d}s after START $(grep -c '^START' "$OUT"), frames ok: $(grep -c 'ok=True' "$OUT")" >> $LOG
  rm -f "$OUT"
done
echo "$(date +%T) done" >> $LOG
