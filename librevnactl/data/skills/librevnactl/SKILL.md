---
name: librevnactl
description: Operate a LibreVNA vector network analyzer and LibreCAL calibration module via the librevnactl CLI and daemon.
---

# LibreVNA & LibreCAL Operations (`librevnactl`)

Use `librevnactl` to inspect, configure, calibrate, and capture RF measurements from a
connected **LibreVNA** (100 kHz–6 GHz fundamental, up to 18 GHz harmonic; full 2-port
`S11`, `S21`, `S12`, `S22`) and optional **LibreCAL** eCal module.

`librevnactl` manages one exclusive USB owner daemon per device and shares live state
(sweep regime, calibration, markers, de-embedding, memories) across CLI calls, TUI, and
Web UI. Never open the LibreVNA USB device directly or invoke destructive firmware tools.

## Agent Operating Rules

1. **Identify and request JSON.** Always pass `--as <agent-name>` and `--json` (or set
   `LIBREVNA_ACTOR=<agent-name>`).
2. **Inspect before mutating.** Start with `devices`, `describe`, and `summary` so you
   preserve the user's existing sweep range, active calibration, and markers unless asked
   to change them.
3. **Coordinate with cooperative locks.** Before multi-step sequences (sweeping multiple
   regimes, fixture changes, or calibration), acquire a lock, pass `--lock <token>` (or
   `export LIBREVNA_LOCK=...`) on write commands, and always `unlock` afterward.
4. **Verify calibration and hardware health before trusting RF numbers.** Check
   `calibration.enabled`, `calibration.interpolation` (`exact` vs `interpolated` vs
   `extrapolated`), and `hardware_status` (`source_locked`, `lo1_locked`, `adc_overload`).
   Warn the user if uncalibrated, extrapolated, overloaded, or unlocked.
5. **Hardware-free dry runs.** Pass `--demo` to test commands against a synthetic 2-port
   LibreVNA without touching hardware or the user's persisted session state.

## 1. Discovery, Permissions & Daemon Check

```bash
# Passive sysfs-only USB discovery (safe even while LibreVNA-GUI is open)
librevnactl devices --json

# Check live daemon state (instant, does not wait for a sweep)
librevnactl --as agent describe --json

# Fresh hardware status (PLL locks, ADC overload, internal IC die temperatures)
librevnactl --as agent status --json
```

- If `devices --json` reports `accessible: false`, ask the user to install the persistent
  Linux udev rule once:
  ```bash
  sudo "$(command -v librevnactl)" permissions install --user "$USER"
  ```
- If `claimed_driver` or another owner (such as `LibreVNA-GUI`) holds the USB interface,
  do not disrupt it—inform the user.
- If no daemon is running, single CLI commands can connect directly, or start a shared
  background owner with `librevnactl daemon run` (use `--listen 0.0.0.0` to share Web UI
  on LAN; `librevnactl web` prints the URL).
- Note: `hardware_status.temp_source_c`, `temp_lo1_c`, and `temp_mcu_c` are internal IC
  die temperatures (normally ~40–55 °C), not ambient enclosure temperature.

## 2. Read-Only Measurements & Exports (Preferred First Step)

```bash
# Structured RF metrics (best S11 return loss, SWR, bandwidths, S21 loss, markers)
librevnactl --as agent summary --json
librevnactl --as agent summary --threshold -15 --json

# Acquire one deterministic sweep (formats: table, csv, json, s2p, s1p)
librevnactl --as agent sweep --format json
librevnactl --as agent sweep --sweeps 3 --format csv
librevnactl --as agent sweep --raw --format json      # bypass cal & de-embedding

# Export Touchstone .s2p / .s1p (auto-names <dut>_<datetime>_<freq>_<pts>pt.s2p if dir)
librevnactl --as agent export ./captures/ --dut "bpf-5g8" --json
librevnactl --as agent export out.s2p --dut "bpf-5g8" --overwrite --json
librevnactl --as agent export out.s1p --ports 1 --json

# Time-domain reflectometry (C++17 FFT)
librevnactl --as agent tdr --param s11 --vf 0.66 --format json
```

## 3. Locking, Sweep Configuration & Markers

```bash
# Lock before multi-step mutations
TOKEN=$(librevnactl --as agent lock "antenna sweep" --json | python3 -c "import json,sys; print(json.load(sys.stdin)['token'])")
export LIBREVNA_LOCK="$TOKEN"

# Configure sweep regime (preserves unspecified parameters)
librevnactl --as agent set --start 5.6G --stop 6G --points 501 --ifbw 5k --power -10 --ports 1,2 --dut "patch-v2" --json
# Or center/span, averaging, harmonic (>6 GHz up to 18 GHz):
librevnactl --as agent set --center 2.45G --span 300M --points 401 --averaging 4 --json

# Shared markers (synced live with TUI & Web UI; evaluated at exact frequency)
librevnactl --as agent markers --json
librevnactl --as agent markers 1=5.8G:center 2=5.65G:low 3=5.95G:high --json
librevnactl --as agent markers none --json

# Always release lock when done
librevnactl --as agent unlock --json
unset LIBREVNA_LOCK
```

**Hardware limits to respect:**
- Fundamental range: `100 kHz – 6 GHz` (pass `--harmonic` for up to `18 GHz`).
- Single hardware sweep supports up to **`4501` points**. Requesting `>4501` points
  auto-segments across multiple sweeps (much slower)—prefer `≤4501` unless required.
- Lower `--ifbw` (`1k` or `500`) improves noise floor and dynamic range at the cost of
  sweep speed.
- Pause/resume continuous background sweeping with `librevnactl --as agent acquire off|on --json`.

## 4. Calibration (LibreVNA Format-3 `.cal`)

All `.cal` files are interoperable with official `LibreVNA-GUI` format-3 and live in
`~/.local/share/librevnactl/calibrations/`.

### Loading, Inspecting & Toggling

```bash
librevnactl --as agent cal status --json
librevnactl --as agent cal list --json
librevnactl --as agent cal load "<cal-name-or-path>" --adopt-sweep --json
librevnactl --as agent cal on --json
librevnactl --as agent cal off --json
librevnactl --as agent cal setup "coax-30cm" --json      # rename setup & update .cal metadata
librevnactl --as agent cal save --setup "coax-30cm" --replace --json
```

### Automatic Calibration with LibreCAL

```bash
# Passive USB list & live temperature / thermal stability check
librevnactl librecal list --json
librevnactl librecal status --json

# Auto-detect VNA P1/P2 -> LibreCAL port wiring
librevnactl --as agent librecal detect --json

# Run full automated 2-port SOLT (or 1-port OSL with --port2 unused) and auto-save .cal
librevnactl --as agent cal auto \
  --setup "coax-30cm" --start 5.6G --stop 6G --points 501 --ifbw 5k \
  --port1 1 --port2 2 --sweeps 3 --json

# Manual LibreCAL switching for post-cal verification (OPEN, SHORT, LOAD, THROUGH, NONE)
librevnactl --as agent librecal port 1 LOAD --json
librevnactl --as agent librecal port 1 THROUGH --dest 2 --json
librevnactl --as agent librecal reset --json
```

- Wait for `stabilized: true` on LibreCAL before calibrating unless the user explicitly
  requests `--allow-unstable-temp`.

### Manual Calibration (SOLT, SOLR Unknown Through, OSL, TRL)

Guide the user through connecting each standard before calling `cal measure`:

```bash
librevnactl --as agent cal clear --json
# Optional: load a non-ideal calkit definition first
librevnactl --as agent cal calkit "<calkit-name-or-path>" --json

# Measure OSL on Port 1 & Port 2 (ask user before each physical connection!)
librevnactl --as agent cal measure Open  --port 1 --sweeps 3 --json
librevnactl --as agent cal measure Short --port 1 --sweeps 3 --json
librevnactl --as agent cal measure Load  --port 1 --sweeps 3 --json
librevnactl --as agent cal measure Open  --port 2 --sweeps 3 --json
librevnactl --as agent cal measure Short --port 2 --sweeps 3 --json
librevnactl --as agent cal measure Load  --port 2 --sweeps 3 --json
librevnactl --as agent cal measure Through --port1 1 --port2 2 --sweeps 3 --json
# Optional: Isolation with loads on both ports
librevnactl --as agent cal measure Isolation --sweeps 3 --json

# Compute standard 12-term SOLT (known through in calkit)
librevnactl --as agent cal compute SOLT --ports 1,2 --setup "my-fixture" --json

# OR compute SOLR (Unknown Through) for ANY reciprocal passive through/adapter/barrel
librevnactl --as agent cal compute SOLR --ports 1,2 --setup "unknown-adapter" --json
# Optional SOLR flags if auto-delay or ±180° branch needs an override:
#   --thru-delay 280ps   --flip-phase
```

- Saving a `SOLR` calibration exports a standard `LibreVNA-GUI` format-3 `SOLT` `.cal`
  file with the solved reciprocal through embedded as a Touchstone standard.

## 5. De-Embedding, Memories, Presets & Offline Parity

```bash
# Port extension & system impedance renormalization
librevnactl --as agent deembed set --p1-delay 45ps --p2-delay 45ps --z0 50 --json
librevnactl --as agent deembed autofit 1 --standard open --sweeps 3 --json
librevnactl --as agent deembed reset --json

# Shared memory traces & presets
librevnactl --as agent memory store baseline --json
librevnactl --as agent preset list --json
librevnactl --as agent preset apply antenna-5g8 --json
librevnactl --as agent preset save my-bench --replace --json

# Offline calibration & Touchstone comparison (no hardware needed)
librevnactl apply-cal raw.s2p --cal-file bench.cal -o calibrated.s2p --overwrite --json
librevnactl compare ref.s2p candidate.s2p --json
```

## 6. Post-Calibration Verification Checklist

After loading or computing a calibration, verify sanity before reporting results:
- **Load** connected → `S11` / `S22` typically `< -30 dB` (near Smith center).
- **Open** / **Short** connected → `|S11| ≈ 0 dB`, phase near `0°` (Open) or `180°` (Short).
- **Through** connected → `S21` / `S12` near `0 dB` and `0°` (for zero-length reference).
- Confirm `describe --json` shows `calibration.enabled: true` and `interpolation: "exact"`
  (or `"interpolated"` if sweeping a sub-band of the `.cal` file).
