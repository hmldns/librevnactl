# AGENTS.md

Guardrails and design principles for AI coding agents working on this repo and AI agents operating a live LibreVNA via `librevnactl`.

Reference material (architecture, USB protocol, CLI usage, `LibreVNA-GUI` parity procedure) lives in [README.md](README.md) and `docs/` — read the code and docs directly rather than expecting specifics to be duplicated here.

## 1. Hard Safety & Compatibility Invariants

- **Never transmit destructive USB packets.** Firmware flash, bootloader, and device-reset packet types must remain blocked in `protocol.py`.
- **Never probe USB by opening the device.** Availability checks must stay passive (sysfs-only) so an active `LibreVNA-GUI` or `librevnactl` owner is never disrupted.
- **Never touch real hardware or user state in tests or `--demo`.** Automated tests use mocks/synthetic fixtures under `tests/fixtures/`; `--demo` must stay completely isolated from persisted user session state.
- **Keep personal bench data out of git.** User `.cal` files, captures, and real device serials stay untracked and out of source/docs.
- **Preserve LibreVNA format-3 `.cal` interoperability and GPL-3.0 compliance.** Changes to `native/src/` must remain Qt-free, retain upstream `jankae/LibreVNA` attribution, and stay GPL-3.0-compatible.

## 2. Upstream LibreVNA Alignment (Firmware, Protocol & Math)

[jankae/LibreVNA](https://github.com/jankae/LibreVNA) is the upstream authority for USB packet layouts (`Protocol.hpp`), hardware status quirks, `.cal` format-3 schema, and RF calibration/de-embedding math.

- **Audit before bumping protocol support.** Never relax protocol version checks or guess struct layouts when new LibreVNA firmware releases. Compare against upstream `Protocol.hpp` and verify packed struct sizes/field offsets mechanically (e.g. via `g++` `offsetof`/`sizeof` checks) before updating `protocol.py` or `driver.py`.
- **Fail explicitly on unknown protocol versions.** Reject mismatched firmware protocols with a clear error rather than risking misaligned binary packets.
- **Re-verify parity after upstream math or driver syncs.** When porting fixes or updates from upstream LibreVNA into `native/src/` or `driver.py`, keep C++17 tests passing and validate against official `LibreVNA-GUI` per [docs/verification_plan.md](docs/verification_plan.md).

## 3. Enduring UX Principles

- **One instrument, two peer frontends.** TUI and Web UI sit over the same owner daemon and should feel cohesive. New instrument workflows should stay keyboard-first and parallel across both UIs, using bindings that work cleanly in both terminals and browsers (avoiding shortcuts commonly hijacked by browsers or window managers like `Ctrl`/`Alt`+digits). Web UI layers natural pointer ergonomics on top without breaking keyboard parity.
- **Shared live state, responsive interaction.** Instrument state lives in the owner daemon and syncs live across TUI, Web, and CLI with automatic persistence. Pure metadata or UI-state updates should resolve locally without waiting for slow hardware sweeps.
- **Instrument-grade clarity and stability.** Live RF readouts must not jitter horizontally; markers should evaluate accurately at their exact requested frequency rather than snapping display to discrete sweep bins; visual encoding should stay uncluttered and semantically consistent (keep alert/limit colors distinct from trace/marker colors).
- **Offline, self-contained Web UI.** Zero external network dependencies (strict CSP, all assets bundled) with low-friction local defaults and opt-in auth when needed.
- **Verify layout programmatically.** Modal geometry should stay stable across state/tab transitions, and TUI modal layouts should be verified against container bounds in headless Pilot tests.

## 4. Verification Loop

- Run `node --check` on modified Web JS files.
- Run `make check` (C++17 math tests, pytest suite, ruff lint).
- Reinstall the local CLI entrypoint (`uv tool install --force --reinstall .`) when validating end-to-end changes.

## 5. Operating a Live LibreVNA as an Agent

- **Inspect before mutating:** read current state (`describe --json`) first so existing user settings (such as markers or active calibration) are preserved unless explicitly changed.
- **Identify and coordinate:** always pass `--as <name>` and `--json`; use cooperative control locks (`lock` / `unlock`) for multi-step runs when humans or other tools may be attached.
- **Minimize disruption:** prefer read-only queries (`describe`, `summary`, `export`) over altering hardware sweep regimes unless requested.
