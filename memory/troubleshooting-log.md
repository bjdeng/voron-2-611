# Troubleshooting log

Symptoms encountered, root cause when found, and the fix that worked. Newest at the top. Use this to recognize recurring failure modes before they bite again.

---

## Open

### First Blobifier blob curls into the nozzle and stays stuck (2026-12-15): FIX APPLIED, NOT YET CONFIRMED
- **Symptom:** PLA blob from the initial purge mashed into the tip. Two prints stopped on layer 1.
- **Likely cause:** since #153 (2026-11-20), `PRINT_START` skipped the post-QGL tap, so the initial purge and brush wipe ran on eddy-only Z. The tap after the purge found contact at z=-0.931 and -0.940, so the nozzle was about 1.1 mm above the tray instead of 0.2 (`purge_start`).
- **Fix:** the post-QGL `G28 Z` taps again. `PRINT_START_TAP` is unchanged.
- **Underlying problem, OPEN:** the eddy error grew from -0.10 (2026-11-20) to -0.77/-0.80 (12-07) to -0.93/-0.94 (12-15) with an unchanged probe calibration. Coil temperature was 42-66 °C across the December taps with little effect. The coil now sits lower relative to the nozzle than when it was calibrated, so check the probe mount and the hotend/nozzle seating before recalibrating. The tap hides this, it doesn't fix it.
- **Known gap:** if QGL was already applied by hand and Z was never tapped, `PRINT_START` skips this block and the purge still runs on eddy-only Z.
- **Doubt:** ABS prints finished on 2026-12-07 with -0.8, so PLA may be what exposed it. PLA blobs did still stick with the tap restored.
- **Second cause, same day:** `tray_top` was 2.4 but the tray measured about 2.65, and the stock blob settings didn't release cleanly even after correcting it. Retuned, see `tuning-log.md` 2026-12-15.
- **Plate:** the same print failed on an old smooth plate and had a good first layer on the textured PEI. Final tap: -0.93 smooth, -0.80 textured, so the plate explains only about 0.13 mm of the eddy error.
- **First tap can cancel a print:** at 17:03 its first sample was rejected (depress 0.021 mm, minimum 0.030). Cause not confirmed.
- **Confirm by:** several real print starts where the blob drops at the tray. `PRINT_START_TAP` will still report about -0.9, because its `G28 Z` re-homes on the eddy before tapping.

### Toolhead USB hub drops → "Lost communication with MCU 'EBB'/'eddy'" (recurring since 2026-08-17) — MAJOR CONTRIBUTOR FOUND, not fully resolved
- **Root cause (2026-10-17 ~22:35 BST, Ben):** the **XT30 2+2 USB/power connector at the EBB (toolhead) end was not fully pushed in.** Power pins made contact (power LED stayed on) while the USB data/ground contact was marginal. Fully seated at 22:30 → drop interval went from ~2–10 min to ~43 min (next drop 23:13:10 BST, Klipper ready/idle, EBB_NTC 39.5 °C) — much better but NOT fixed. Next drop 23:38:39 (~25 min). **Key fact (Ben): the XT30 2+2 USB cable was hand-SPLICED during the 2026-06 EBB board swap** (connections + shielding redone by hand). The Pi↔EBB-hub link through that cable runs at USB *high speed* (480 Mb/s; the FE1.1s hub is on the EBB), which needs a twisted, length-matched ~90 Ω D+/D− pair and continuous shield — a splice is a prime suspect, and the drops first appear after the June splice. Next: replace with an unspliced cable (BTT sells the SB2209 USB cable) and soak-test. Likely partially seated since the 2026-06 EBB board swap (last time it was unplugged). Everything below is the investigation trail; keep it — the signature (`clear tt … -71` burst → whole-hub disconnect, clean traffic beforehand, worse when warm) is the fingerprint of a bad toolhead connector. **Status:** verify over a few real prints before moving to Resolved. **2026-10-18: unspliced replacement cable installed → soak test 60+ min with Klipper `ready`, zero `usb 1-1.4` events (old cable: a drop every 25–45 min fully seated).** Strong evidence the splice was the cause; confirm under real print heat/motion.
- **Symptom:** Klipper emergency-shuts down with `Lost communication with MCU 'EBB'` (or `'eddy'`), including when completely idle (heaters off, no motion).
- **Kernel signature:** a burst of `usb 1-1.4: clear tt 1 (90x1) error -71` (EPROTO) within ~20 ms, then `usb 1-1.4: USB disconnect` of the **hub itself**, re-enumerating ~250 ms later. 1-1.4 is the EBB SB2209's onboard FE1.1s hub (`1a40:0101`); eddy = 1-1.4.3, EBB = 1-1.4.4, so both MCUs drop together. Often a second clean (no `-71`) hub disconnect follows 14–16 s later.
- **Ruled out (2026-10-17):** the EBB board (swapped 2026-06, drops persisted in Aug + Oct); Pi power (`vcgencmd get_throttled` = `0x0` throughout); Pi CPU load; `klipper-mcu-watchdog` (logged no rebinds — `recover_once` returns early when all MCUs are present); `usb-rca-monitor` (read-only); USB autosuspend (`runtime_status=active`); cable flex from motion (drops happen idle).
- **Key observation:** drops only occur **while Klipper is talking to the toolhead MCUs**. With Klipper down (HH v4 import failure, 21:10–21:51 BST) there were zero drops in ~45 min; within seconds of Klipper reconnecting (21:51:18) the hub dropped again. Interval with Klipper connected: ~2–10 min. EBB_NTC ~36–39 °C at drop time (rises ~8 °C after cold power-on — weak, unproven correlation).
- **Tonight's drops (BST):** 20:50:01 (+20:52:02), 20:59:52 (+21:00:08), 21:05:26 (+21:05:40), 21:51:18 (during Klipper connect — also triggered the HH v4 `mmu_buffer` startup race, see CLAUDE.md quirks), 21:57:38.
- **usbmon packet analysis (21:57 and 22:20 drops, from `usb-rca` captures):** ~3 s of 100 %-clean traffic beforehand (no errors, no retries), then EBB and eddy transfers fail `-71` within ~50 µs of each other and the hub's *own* high-speed control requests fail ~100 µs later; nothing behind the hub ever answers again. **No precursor errors → not noise/EMI** (that shows as scattered, recovered errors). It's an abrupt total loss of the toolhead-side USB — consistent with a contact opening (data/GND pins) or a momentary hub power interruption. Idle Klipper only talks to each MCU every ~300 ms, so the exact instant can't be resolved below ~95 ms.
- **22:21–22:30 BST:** hub dropped and then **refused to re-enumerate** (`device not accepting address … -22`) for 9 min with the EBB power LED **on**; a firm reseat of the **XT30 at the EBB/toolhead end** brought it back first try. Klipper's process hung during the outage (repeated `Unable to open serial port` for the EBB) and needed `systemctl restart klipper`, not just FIRMWARE_RESTART. **Prime suspect: the EBB-end XT30 2+2 connection** — inspect pins, strain-relieve, or replace the cable.
- **Remaining suspects, test in order (one change at a time, 30 min with Klipper `ready`):** (1) unplug HP HD 5210 webcam on Pi port 1-1.2; (2) reseat/inspect + wiggle-test XT30 2+2 USB cable both ends and adapter-board USB cable; (3) move adapter board to another Pi port; (4) run eddy direct to the Pi to unload the EBB hub; (5) replace the XT30 USB cable.
- **Evidence:** `usb-rca-monitor.service` on the Pi (`/home/pi/usb-rca-monitor/usb_rca_monitor.py`, **not in this repo**) writes per-incident captures (kernel log, usbmon, power, `lsusb -t`) to `~/printer_data/logs/usb-rca/incident-*` — readable over Moonraker at `/server/files/logs/usb-rca/...`. Live watch used: `sudo journalctl -k -f` filtered to `usb 1-1\.[34]:` hub-level events.

### moonraker-timelapse — never functional
- **Symptom:** Ben has never gotten timelapse to record/produce video.
- **Status:** unconfirmed root cause. Could be ffmpeg config, camera path, frame-trigger, or upstream bug.
- **Plan:** decide whether to debug or remove the `[include timelapse.cfg]` + `[update_manager timelapse]` + `[timelapse]` sections.
- **Logs to check first:** `~/printer_data/logs/moonraker.log` for `timelapse` entries.

### Webcam timing issues
- **Symptom:** webcam streaming was interfering with print timing.
- **Mitigation:** Ben unplugged the webcam. Crowsnest + Sonar services still run with nothing to serve.
- **Update 2026-10-17:** the webcam (HP HD 5210, `03f0:cf07`, Pi hub port 1-1.2) is plugged back in and streaming — present in every USB-RCA capture since 2026-08-17. Now a suspect in the toolhead USB hub drops above.
- **Plan:** re-enable after `eddy-ng` → native Klipper Eddy migration (the suspicion is the eddy-ng polling loop conflicts with the webcam pipeline).

### CI klippy-smoke job is disabled
- **Symptom:** `test_klippy.py` against `config/printer.cfg` fails with `mcu 'eddy': Unknown command: ldc1612_ng_start_stop`.
- **Root cause:** the committed `tests/dict/eddy.dict` was built on the Pi without eddy-ng's `src/sensor_ldc1612_ng.c` firmware patch applied. `vendor/eddy-ng/ldc1612_ng.py` hardcodes calls to those MCU commands. The Pi's actually-running Eddy firmware is also missing them (the .c file existed but the Makefile patch didn't), so on the Pi too `[probe_eddy_ng]` couldn't be using the ng-specific commands — needs investigation alongside the migration.
- **Was hidden by:** missing `set -o pipefail` in the workflow (Codex P1, fixed in d9f53f4). Before the pipefail fix, `tee` swallowed the non-zero exit code from `test_klippy.py` and CI reported green. Multiple "green" CI runs in this session were silently failing.
- **Mitigation:** `klippy-smoke` job disabled with `if: false` in `.github/workflows/ci.yml`. Lint+refcheck job remains active and works.
- **Plan:** re-enable after the eddy migration removes `[probe_eddy_ng]` and switches to upstream `[probe_eddy_current]`, which uses vanilla `ldc1612_*` commands that ARE in eddy.dict. The eddy migration plan (docs/superpowers/plans/2026-05-13-eddy-ng-to-native-migration.md) has been cross-referenced with this requirement.

---

## Resolved

### 2026-10-18 — MMU gate loads fail: "Couldn't pick up filament at gate (encoder didn't report enough movement)"
- **Looked like:** encoder misreading after the HH v4 migration; selector seemed misaligned.
- **Ruled out, in order:** HH settings (39/41 overrides verified live via `configfile.settings`; the 2 "mismatches" were formatting + `selector_touch_enabled`, inert without a stall-detect endstop); phantom encoder counts (0.0 mm at rest, during selector-only moves, and while spinning the gear on an empty gate); encoder hardware (hand-pushed filament counted continuously); selector calibration (re-measured gate 0/5 = identical v3 offsets 2.2/119.2).
- **Proof:** `MMU_TEST_MOVE MOVE=50` → measured 8.7 mm; same move with `MMU_TEST_CONFIG UNIT=0 servo_active_down=1` → 50.4 mm. The servo arm only held while powered.
- **Root cause / fix:** worn selector servo arm no longer reached its detent → replaced with a spare; servo pulse range reset to HH default (0.00240) and angles re-calibrated (down 65 / move 118 / up 130). See `memory/hardware-changes.md` 2026-10-18 and CLAUDE.md servo-calibration notes.
- **Also noted:** the 154 mm the encoder "counted" during an earlier `MMU_CALIBRATE_SELECTOR GATE=5` was never explained (could not be reproduced); don't chase it unless it recurs.

### 2026-05-28 — MMU gate-entry sensors + endless-spool grouping wiped by a deploy
- **Symptoms:** the 6 pre-gate filament sensors stopped showing/registering; endless spool stopped pairing gates. klippy.log showed `MMU: Filament sensor mmu_pre_gate_0..5 is not defined in [mmu_sensors]`.
- **Root cause:** the `[mmu_sensors]` `pre_gate_switch_pin_0..5` pins (wired to `mcu z`: `^z:P1.24/.25/.26/.29/.28` and `^z:P0.10`) were edited **only on the Pi and never committed**. Since `deploy_to_pi.sh` mirrors the repo, a deploy rsync'd the repo's stock template (`^mmu:MMU_PRE_GATE_*`, empty aliases) over them — HH silently skips sensors whose pins resolve to nothing. Separately, the live `endless_spool_groups` in `mmu_vars.cfg` had reverted to identity `[0,1,2,3,4,5]`, overriding the configured `0,0,1,1,2,2` in `mmu_parameters.cfg`.
- **Recovery — the reusable trick:** **Klipper writes the full resolved config into `klippy.log` at every startup.** Pi-only config lost to a clobber is recoverable from a pre-incident boot: `grep -a "pre_gate_switch_pin" ~/printer_data/logs/klippy.log*` surfaced the exact `^z:` pins from the last good startup. Rotated logs are `klippy.log.YYYY-MM-DD`.
- **Fix:** PR #121 — committed the z: pins to `config/mmu/base/mmu_hardware.cfg` (so deploys now preserve them), set `gate_autoload: 0` (sensors present but no auto-load-on-insert per Ben), deployed (FIRMWARE_RESTART), confirmed all 6 `mmu_pre_gate_*` registered, then `MMU_ENDLESS_SPOOL RESET=1` to re-apply the `0,0,1,1,2,2` grouping to the live state + persist it.
- **Gotchas hit:**
  - The reset command is **`MMU_ENDLESS_SPOOL RESET=1`** — `MMU_ENDLESS_SPOOL_GROUPS RESET=1` (as the `mmu_parameters.cfg:786` comment suggests) is an **Unknown command** on this HH version. Moonraker `/printer/gcode/script` returns `{"result":"ok"}` even for unknown commands, so verify the *effect* (query the `mmu` object), not the HTTP response.
  - `endless_spool_groups` keeps a **live value in `mmu_vars.cfg`** that overrides the `mmu_parameters.cfg` default at load (HH `mmu.py:1195`). Editing the cfg alone does nothing; `MMU_ENDLESS_SPOOL RESET=1` (or `GROUPS=…`) re-applies and persists it.
- **Forensics access (this Pi):** `/var/log/auth.log*` is readable **without** sudo (`pi` is in the `adm` group) — clustered `Accepted publickey for pi` bursts there are the signature of a `deploy_to_pi` run. `journalctl` / `journalctl --list-boots` need sudo; the password is in the repo's gitignored `.env` (`PI_SSH_PASSWORD`), usable as `... | ssh pi@… 'sudo -S …'`. Pi clock is **Europe/London (BST, UTC+1)** — all log timestamps are BST, not UTC.
- **Systemic fix:** the deploy drift gate failed *open* (silently clobbered Pi-only edits — it should have refused). Hardened in PR #122: fail-closed on can't-verify, auto-capture Pi-only edits to a `pi-drift-capture-<ts>` branch before any overwrite, and a Pi-side `deploy-to-pi.log`. **Lesson: any config edited only on the Pi will be clobbered by the next deploy — commit it to the repo.**

### 2026-05-17 — MMU load/unload failures (issue #15) — calibration drift
- **Symptoms:** load failure rates 3.9%–19.7% across gates. Gates 0–1 at ~5%; gates 2–5 at 14–20%. Pattern tracked a 3.6% spread in `mmu_gear_rotation_distances` (gates 0–1 clustered at ~23.7, gates 2–5 at 22.9–23.4) — too clean to be random.
- **Diagnosis:** per-gate gear RDs had drifted (or were never accurately set for gates 2–5) and HH's auto-correction was structurally inactive: `autotune_rotation_distance: 1` was set but the upstream branch is `False and …`-guarded at `mmu_calibration_manager.py:499`. Re-cal was also blocked: `skip_cal_rotation_distance: 1` was rejecting `MMU_CALIBRATE_GEAR`.
- **Fix:** PR #57 flipped both flags to 0, then ran the full HH-canonical recalibration sequence: encoder (cal'd against gate 0's caliper-measured RD as the anchor), per-gate gear RDs, bowden length. Encoder resolution corrected from 0.998752 → 0.9699 (-2.9%). Per-gate RDs converged with cal ratios all in 0.9699–0.9724 (very tight).
- **Validation soak (post-recal stats reset → fresh):**
  - Pass 1 (`MMU_SOAKTEST_LOAD_SEQUENCE LOOP=3 RANDOM=0 FULL=0`): 0 failures / 18 sequences, quality 98.4%–101.4%, slippage within ±2.3%.
  - Pass 2 (`LOOP=2 RANDOM=1 FULL=1`, full toolchange w/ cut-tip): 0 failures / 12 sequences, quality 99.2%–100.7%, slippage within ±1.7%.
  - Combined: 0 failures across 30 sequences (target was ≤2 + ≤1 = ≤3).
- **Toolhead cal sidebar:** `MMU_CALIBRATE_TOOLHEAD CLEAN=1` ran but the cold-push procedure measured ~21.9–27.7mm for `toolhead_sensor_to_nozzle` regardless of priming attempts — systematic bias unrelated to nozzle position (likely measures to the Filametrix blade rest position, or to wherever cold filament physically stops at 70°C). CAD-derived values (102.1 / 79.1 / 9.9 / 23) kept; HH's cal procedure isn't trustworthy for this toolhead geometry without proper cold-pull conditioning. Revisit only if a real print exposes a load/unload distance symptom.
- **Open follow-up:** drift cleanup PR (Task 17 of plan, deferred) — only `toolhead_residual_filament: 23` is a candidate, but the DIRTY cal gave a clearly biased 51.4mm so we kept 23 until natural print residue gives us a better measurement.

### 2026-05-13 — Moonraker missing `[update_manager klipper]` block (non-issue)
- **Concern:** Initial repo-init review flagged the absence of `[update_manager klipper]` from `config/moonraker.conf` as a potential quirk.
- **Resolution:** Verified against Moonraker docs (`vendor/moonraker/docs/configuration.md:2017-2026`). Moonraker auto-detects Klipper; the explicit block is only for overriding update channel, pinned commit, or refresh interval. Current behavior is correct.

### 2026-05-13 — CI scaffold eddy-migration acid test
- **Goal:** Verify `scripts/macro_refcheck.py`'s ALLOWLIST coupling catches an eddy migration that updates `config/eddy.cfg` without cleaning up callers of `PROBE_EDDY_NG_*`.
- **Method:** On a scratch branch, removed the eddy-ng block from `ALLOWLIST` while leaving `config/macros/print_start.cfg` untouched, ran refcheck.
- **Result: PASS** — refcheck flagged:
  - `config/macros/print_start.cfg:67: [gcode_macro PRINT_START] references unknown command 'PROBE_EDDY_NG_TAP'`
  - `config/macros/print_start.cfg:93: [gcode_macro PRINT_END] references unknown command 'PROBE_EDDY_NG_SET_TAP_OFFSET'`
- **Implication for the eddy migration:** the migration PR must update `config/eddy.cfg`, remove the eddy-ng entries from `scripts/macro_refcheck.py`'s ALLOWLIST, AND update `config/macros/print_start.cfg` — in a single PR (or atomic sequence). If any are out of sync, CI catches it.
