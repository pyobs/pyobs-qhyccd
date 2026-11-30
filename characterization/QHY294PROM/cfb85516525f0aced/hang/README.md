# Hang tests, 26 and 27 Nov 2026

Results are in the [unit report](../README.md#camera-hang-with-empty-frames-open-problem). Run the scripts from the
repository root (they import `tools/characterize.py`); the shell scripts write their logs to the folder they are
started from, the Python scripts to the current folder.

- `scripts/cycle_one.py`, `cycleloop.sh`: open, one bias, close in mode 0, `CloseQHYCCD` every second cycle
  (`logs/cycleloop.log`).
- `scripts/cycle_mode.py`, `modeloop.sh`, `modeloop2.sh CALL_CLOSE SECONDS`: the same, alternating read mode 0 and 1;
  `modeloop2.sh` recovers via the other mode and goes on (`logs/modeloop.log`, `logs/modeloop2.log`).
- `scripts/coolstress.py DURATION [unlocked POLL_S]`: one process, cooler phases (`logs/coolstress_*.jsonl`).
- `scripts/longrun.py DURATION`: one process like the module at the telescope (`logs/longrun.jsonl`).
- `scripts/longrun2.py DURATION [SDK]`: the same with the telescope settings and SDK 25.6.16.15, 70 h
  (`logs/longrun2.jsonl.gz`). `scripts/powerpull.py DURATION [SDK]`: short exposures while the 12 V plug is pulled by
  hand (`logs/powerpull.jsonl`).
- `scripts/stress.py`, `calltime.py`: concurrent SDK calls during a readout; `usbtest.py`: `usbreset` tests.
- `scripts/telescope_episodes.py LOG`: finds slow readouts in a pyobs log; `telescope/episodes.txt` is its output
  for the frontend log (QHY lines only, from Feb 2025 to Mar 2026).
- `2026-11-30/`: reboot, kill and second-process tests of 30 Nov. `frames.py SDK N` (open, N frames, normal close;
  `clean_prereboot.out`, `clean_postreboot.out`, `postreboot.out`, `usb_only_replug.out`), `cancel.py SDK`
  (`cancel.out`), `killee.py` and `killloop.sh SDK CYCLES`
  (`killloop.log`), `intruder.py SDK STAGES...` with `intruder_main.py` (`intruder*.jsonl`), `hang_1130/` (outputs of
  the recovery attempts after the first reboot), `frontend_boots.txt` (boots of the telescope PC).
- `logs/hang_2026-11-26_1247/`: `lsusb`, kernel log and outputs of the first reproduced hang.
