# Verification Plan vs. Official `LibreVNA-GUI`

Because only one process may claim USB interface 0 at a time, `librevnactl devices` passively
reports `BUSY(usbfs)` when official `LibreVNA-GUI` is connected (and `librevnactl tui` waits and
auto-attaches the moment you disconnect in `LibreVNA-GUI`).

To verify both **exact math parity** and **live hardware parity** against `LibreVNA-GUI`:

## 1. Zero-noise math parity check (raw `.s2p` → calibrated `.s2p`)

1. In official `LibreVNA-GUI`, load `calibrations/SOLT_12_5_60G-6_00G_501pt.cal`.
2. Export two Touchstone files of the same connected DUT:
   - With calibration **disabled**: `gui_raw.s2p`
   - With calibration **enabled**: `gui_cal.s2p`
3. Run our C++17 math engine on `gui_raw.s2p` and compare point-by-point against `gui_cal.s2p`:
   ```bash
   librevnactl apply-cal gui_raw.s2p --cal-file calibrations/SOLT_12_5_60G-6_00G_501pt.cal -o ours_from_raw.s2p --overwrite
   librevnactl compare gui_cal.s2p ours_from_raw.s2p --json
   ```
   Expected result: `max_complex_err < 1e-9` across `s11`, `s21`, `s12`, `s22`.

## 2. Live hardware A/B comparison

1. In `LibreVNA-GUI`, disconnect the device (**Device → Disconnect**; no need to close the window).
2. Capture a live calibrated sweep with matching regime (IFBW, power, averaging) in `librevnactl`:
   ```bash
   librevnactl --cal calibrations/SOLT_12_5_60G-6_00G_501pt.cal \
     set --ifbw 1k --power -10 --averaging 4
   librevnactl --cal calibrations/SOLT_12_5_60G-6_00G_501pt.cal \
     export ours_live.s2p --overwrite
   librevnactl compare gui_cal.s2p ours_live.s2p --json
   ```
3. **Format-3 `.cal` round-trip check:** save a calibration in `librevnactl` (`cal save test.cal`),
   open `test.cal` in official `LibreVNA-GUI`, and confirm it loads with zero warnings and identical
   corrected traces.
