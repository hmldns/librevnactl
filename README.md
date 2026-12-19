# librevnactl

A Linux command-line tool, terminal UI, collaborative web UI, local device owner daemon, and
compiled C++17 RF/calibration math library for the **LibreVNA** full 2-port vector network analyzer
(100 kHz–6 GHz fundamental, up to 18 GHz harmonic; `S11`, `S21`, `S12`, `S22`).

One exclusive USB connection is shared across the terminal UI, browser, scripts, and AI agents.
The ownership/daemon/web architecture follows the sibling `nanovnactl` and `tinysactl` tools; the
terminal UI adopts `tinysactl`'s keyboard ergonomics, `k`/`M`/`G` unit keypad, and amber/teal/rose
ANSI braille display; and all VNA calibration/de-embedding/TDR math is extracted directly from the
official [jankae/LibreVNA](https://github.com/jankae/LibreVNA) C++ implementation into a fast,
Qt-free compiled C++17 shared library (`liblibrevna_math.so`) with 100% **LibreVNA format-3 `.cal`**
file compatibility.

- [docs/protocol.md](docs/protocol.md): LibreVNA USB bulk binary protocol v14 reference & safety rules.
- [docs/architecture.md](docs/architecture.md): owner daemon, RPC v1, Web API, C++17 math core.
- [docs/verification_plan.md](docs/verification_plan.md): zero-noise math & live hardware parity verification against official `LibreVNA-GUI`.

## Screenshots

### Terminal UI (`librevnactl tui`)

![librevnactl Terminal UI](docs/tui.png)

### Web UI (`http://localhost:8794/`)

![librevnactl Web UI](docs/web.png)

## Install and quick start

Requires Linux, Python 3.11+, a C++17 compiler (`g++`/`clang++`), and `libusb-1.0`.

```bash
make dev                         # create .venv and compile C++17 math library
make check                       # run C++17 math tests, pytest suite, and ruff lint
make install                     # install `librevnactl` onto PATH (~/.local/bin) via uv tool
make skill-install               # install Agent Skill (~/.agents/skills/librevnactl + Codex/Claude/Gemini/Pi/Hermes)

librevnactl devices              # passively detect LibreVNA (shows if LibreVNA-GUI holds it)
librevnactl --demo tui           # synthetic 2-port LibreVNA with realistic 12-term error box
librevnactl --cal calibrations/SOLT_12_5_60G-6_00G_501pt.cal tui
librevnactl --config examples/config.toml daemon run
librevnactl web --open           # print & open Web UI (default http://localhost:8794/, no token needed; use --web-token to require auth)
```

## Preloading configuration, calibration & automatic session persistence

By default, `librevnactl` automatically preserves **all** session settings in
`~/.local/state/librevnactl/session.json` (layered with `~/.config/librevnactl/config.toml`):
- Sweep & hardware regime (start/stop, points, IFBW, power, dwell, excited ports, log/linear,
  suppress-peaks, fixed-power, harmonic, averaging, reference clock in/out, active preset)
- Calibration loading state (path to loaded `.cal` file, calibration ON/OFF state, loaded `.calkit`;
  calibrations themselves remain standard LibreVNA format-3 `.cal` files)
- De-embedding (Port 1 & 2 delay/loss, system impedance $Z_0$)
- Shared markers & paused/running acquisition state
- TUI display settings (active charts, Auto-Fit / Fit-Lock / per-chart Y ranges, ref/span dB,
  threshold, peak-hold overlay, and cursor marker frequency)

Plain `librevnactl tui` or `librevnactl daemon run` restores everything from the last session
automatically (`--demo` never reads or modifies your real session file). Explicit CLI flags
override the corresponding saved settings, and `--fresh` ignores the previous session:

```bash
librevnactl tui                           # restores all settings from previous session
librevnactl tui --fresh                   # ignore saved session; start from ~/.config/librevnactl/config.toml
librevnactl session show                  # inspect preserved session settings
librevnactl session clear                 # clear saved session state
librevnactl --config bench.toml tui
librevnactl --cal calibrations/SOLT_12_5_60G-6_00G_501pt.cal daemon run
librevnactl --cal calibrations/SOLT_12_5_60G-6_00G_501pt.cal --preset antenna-5g8 tui
```

Set `persist_state = false` in `~/.config/librevnactl/config.toml` to always boot strictly from
the config file without saving session state.

**Startup sweep adoption (`adopt_sweep`):**
- `auto` *(default)*: if a preset or `[sweep]` range is configured, keep that sweep (interpolating
  or clamping the calibration as needed); otherwise automatically adopt the preloaded `.cal` file's
  frequency span, point count, log/linear spacing, and ports.
- `always`: always adopt the `.cal` file's grid at startup.
- `never`: never change the sweep grid when loading a `.cal` file.

See [examples/config.toml](examples/config.toml) for all config keys (`[web]`, `[calibration]`,
`[sweep]`, `[deembedding]`, `[display]`).

## Terminal UI (`librevnactl tui`)

Uses `tinysactl`'s instrument keypad: inside frequency/IFBW modals, typing a bare number followed by
`k`, `M`, or `G` (or clicking the unit tile) submits immediately (`5.8` then `G` → 5.8 GHz).

| Key | Action |
| --- | --- |
| `Space` | Pause / resume sweeping |
| `f` `w` `a` `z` | Center / span / start / stop (`k`/`M`/`G` unit keypad) |
| `r` `t` `p` `g` | IF bandwidth / excitation power (dBm) / points / complex averaging |
| `u` | Cycle excited ports (`1,2` → `1` → `2`) |
| `+` / `-` | Zoom in / out around marker |
| `h` / `l` | Pan left / right by 10% |
| `←` / `→` (`Shift` ×10) | Move active marker (synced across TUI, Web UI & CLI) |
| `m` / `n` | Jump active marker to best S11 match / peak S21 |
| `M` / `Shift+1`–`4` (`!@#$`) | **Marker Setup** (`M1`–`M4`) / set `M1`–`M4` exact frequency directly (`k`/`M`/`G` keypad) |
| `x` / `X` | Delete active marker / clear all markers |
| `Enter` | Center sweep on active marker |
| `1`–`9` / `0` | Toggle charts (`1` Smith `2` S11 `3` SWR `4` S21 `5` S22 `6` S12 `7` Imp `8` Group delay `9` TDR; `0` default) |
| `F` / `A` / `V` | Toggle live per-chart Auto-Fit / one-shot Fit & Lock every chart / reset fixed scale |
| `[` `]` / `{` `}` | Shift reference level ±10 dB / vertical scale ±10 dB |
| `H` / `c` | Trace hold overlay on/off / clear hold |
| `K` | **Calibration Manager** (tabs: `1 Load` default · `2 Calibrate` · `3 Save & Kit`, full keyboard hotkeys) |
| `C` | Quick toggle active calibration ON / OFF |
| `D` | De-embedding (Port 1 & 2 delay/loss, Auto-fit Open/Short, system $Z_0$ renormalization) |
| `P` | **Preset Manager** (apply, save current to `~/.config/librevnactl/config.toml`, delete) |
| `N` / `s` | Set DUT name (for `.s2p` export filenames & headers) / store trace to shared memory |
| `e` / `R` | Export full 4-parameter `.s2p` (`<dut>_<datetime>_<freq>_<pts>pt.s2p`) / start–stop JSONL recording |
| `L` / `T` / `o` / `O` | Lock–unlock control / take control / show Web UI link / open Web UI in browser |
| `?` / `q` | Help / quit (stops only an owner started by this TUI) |

The offline Web UI (`http://localhost:8794/`, zero external assets) shares the same keyboard shortcuts,
synced `M1`–`M4` markers, tabbed Calibration Manager (`K`), middle-click chart auto-fit, clipboard PNG
copy (`y`), DUT Touchstone export, and Dark/Light/System themes.

## Agentic CLI cookbook

Every command accepts `--json` for machine-readable output, `--as NAME` (`LIBREVNA_ACTOR`) for
activity-log attribution, and `--lock TOKEN` (`LIBREVNA_LOCK`) for exclusive control coordination.
Single-shot sweeps use LibreVNA's hardware `standby=1` + `InitiateSweep` mode for deterministic
acquisition without stale continuous-sweep races.

```bash
# Acquire exclusive control lock for an automated run
eval "$(librevnactl --as agent lock '5.8 GHz antenna sweep')"

# Switch regime atomically (or apply a full TOML profile)
librevnactl --as agent set --start 5.6G --stop 6.0G --points 501 --ifbw 1k --power -10 --ports 1,2 --averaging 4 --dut patch-5g8 --json
librevnactl --as agent apply-config bench.toml --json

# Load a LibreVNA format-3 .cal file (or perform calibration via CLI)
librevnactl --as agent cal load calibrations/SOLT_12_5_60G-6_00G_501pt.cal --adopt-sweep --json
librevnactl --as agent cal status --json

# Structured RF metrics, raw/calibrated sweeps, Touchstone & TDR
librevnactl summary --threshold -10 --json
librevnactl sweep --format json
librevnactl sweep --raw --format s2p > raw.s2p
librevnactl export captures/ --json           # auto-named <dut>_<datetime>_<freq>_<pts>pt.s2p
librevnactl tdr --param s11 --vf 0.66 --format json
librevnactl stream --count 5 > sweeps.jsonl

librevnactl --as agent unlock
```

## USB permissions

```bash
librevnactl permissions show
make permissions   # sudo librevnactl permissions install --user $USER
```

Matches VID:PID `1209:4121`, `0483:4121`, and `0483:564e` with `ATTR{product}=="VNA"`.

## License

GNU General Public License v3.0 ([LICENSE](LICENSE)), preserving attribution to
[jankae/LibreVNA](https://github.com/jankae/LibreVNA) for the extracted C++17 math sources,
Eigen 3.4 (MPL-2.0), `nlohmann/json` (MIT), and Project Nayuki FFT (MIT).
