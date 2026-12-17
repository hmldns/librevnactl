# Architecture

`librevnactl` combines the single-owner daemon/IPC/Web architecture of `nanovnactl` & `tinysactl` with a compiled Qt-free C++17 RF math core extracted directly from `jankae/LibreVNA`.

```
LibreVNA ── libusb-1.0 bulk ── LibreVNA Driver (RX thread + stop-and-wait TX)
                                      │
                               DeviceWorker (single USB-owner thread)
                                 ├── ProcessingPipeline ──► liblibrevna_math.so (C++17 + Eigen)
                                 │     • Format-3 .cal (SOLT / OSL / ThruNorm / TRL / SlidingLoad)
                                 │     • Polar error-term interpolation + endpoint clamping
                                 │     • PortExtension + ImpedanceRenormalization
                                 │     • Nayuki FFT TDR + linear-regression Group Delay
                                 └── StateStore + EventBus
                                         │
                                        Hub (lock, attribution, shared state)
                            ┌────────────┴────────────┐
                     Unix socket RPC v1        HTTP + SSE Web UI (:8794)
                     CLI · TUI · Agents        Browsers (local or LAN)
```

## Compiled C++17 Math Core (`native/`)

Built automatically via `setup.py` into `librevnactl/_librevna_math*.so` (and standalone via `native/CMakeLists.txt` into `native/build/liblibrevna_math.so` + `test_math`):

- **Zero Qt runtime dependencies.** Only header-only Eigen 3.4, `nlohmann/json` 3.11.2, and Nayuki FFT (all vendored from LibreVNA).
- **C ABI (`native/include/librevna_math.h`):** Exposes opaque `lvna_cal_t` handles and zero-copy vectorized `complex128` pointers (`lvna_cal_correct_2port`, `lvna_port_extension_apply_2port`, `lvna_port_extension_autofit`, `lvna_impedance_renorm_2port`, `lvna_tdr_json`, `lvna_group_delay`), usable directly from Python `ctypes`, C, Rust, or Go.
- **Performance:** Full 4501-point 2-port 12-term SOLT correction with polar error-term interpolation executes in ~2.6 ms (stack-allocated `Eigen::Matrix2cd` on the 2-port hot path).
- **Exact `.cal` Format-3 Fidelity:** Reads and writes official LibreVNA format-3 JSON (`format: 3`, `type`, 1-indexed `ports`, `device`, `version`, embedded `calkit` with uint64 standard IDs and optional embedded Touchstone standards, and raw `measurements`).

## Ownership & Passive Busy Detection

- Device identity prefers the LibreVNA's unique 12-hex-char STM32 serial number (falling back to physical USB location `bus-port`).
- Runtime files live in `$XDG_RUNTIME_DIR/librevnactl/` (`0700`) with `flock` ownership.
- While disconnected, `identity.presence()` polls `/sys/bus/usb/devices` every 0.5 s without opening USB handles, distinguishing `absent`, `no_access`, `busy` (interface 0 bound to `usbfs`, e.g., official `LibreVNA-GUI`), and `ready`.

## RPC v1 & Web API

- **Unix socket RPC v1:** Newline-delimited JSON (`{"v":1,"id":"...","op":"...","params":{...},"actor":"...","lock":"..."}`), max 16 MiB lines, `NaN`/`Infinity` rejected. Subscriptions stream `ready`, `state`, `sweep`, `activity`, `trace`.
- **Web UI (`127.0.0.1:8794` default):** Tokenless by default on loopback (opt-in `--web-token` / `require_token = true` with `$XDG_STATE_HOME/librevnactl/web-token`, `0600`, HttpOnly `SameSite=Strict` cookie), 100% offline strict CSP, loopback Host check against DNS rebinding, Same-Origin check on `POST /api/op`, SSE on `/api/events`, Touchstone export on `/api/export`, and format-3 `.cal` download on `/api/cal.cal`.
