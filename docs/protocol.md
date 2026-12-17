# LibreVNA USB Binary Protocol v14 Notes

Derived from `jankae/LibreVNA` (`Software/VNA_embedded/Application/Communication/{Protocol.hpp,Protocol.cpp,PacketConstants.h}` and `Software/PC_Application/LibreVNA-GUI/Device/LibreVNA/`).

## USB Transport

- **Valid VID:PID pairs** (with USB string descriptor `iProduct == "VNA"`):
  - `1209:4121` (current pid.codes official ID)
  - `0483:4121` (transitional ST ID)
  - `0483:564e` (legacy ST ID)
- **Interface 0** (`bInterfaceClass = 0xFF`, Vendor Specific, USB 2.0 Full Speed):
  - `0x01` Bulk OUT (64 B): Host → Device binary commands
  - `0x81` Bulk IN (64 B): Device → Host responses & streaming `VNADatapoint`s
  - `0x82` Bulk IN (64 B): Device → Host ASCII firmware debug logs (`\n`-terminated)
- **Serial number:** 12-char uppercase hex string from STM32 96-bit UID (e.g., `0123456789AB`), also stored in `"device"` inside `.cal` files.

## Wire Framing

All multi-byte fields are **little-endian**, 1-byte packed (`#pragma pack(1)`):

```
Offset   Size   Field
0        1 B    0x5A sync header
1        2 B    uint16 total_length = payload_len + 8 (8..522)
3        1 B    uint8 PacketType
4        N B    Payload
4+N      4 B    uint32 CRC32 (IEEE 802.3 / zlib over bytes [0..4+N-1])
                EXCEPTION: PacketType::VNADatapoint (27) always sets CRC32 = 0x00000000
```

## Critical Firmware Rules

1. **Stop-and-wait commands:** Only one host→device command may be in flight at a time; wait for `Ack (7)` or `Nack (10)` before transmitting the next command (firmware uses a single static `recv_packet` slot).
2. **Stale datapoint discarding:** When sending new `SweepSettings (2)`, datapoints from a prior sweep may still sit in the USB FIFO and arrive before `Ack`. Discard `VNADatapoint`s until `Ack` arrives.
3. **Standby single sweeps:** Setting `SweepSettings.standby = 1` uploads the FPGA point table without sweeping; subsequent `InitiateSweep (32)` packets execute exactly one sweep per trigger without re-uploading FPGA memory.
4. **Reference clock transitions:** Firmware defers `Reference (11)` changes during active sweeps and TCXO ppm calibration interactions require switching via `SetIdle (20)` → `Reference (11)` → `SweepSettings (2)`.
5. **USB backpressure watchdog:** Firmware halts every 40 points to check TX buffer space; if the host stops draining EP `0x81` for >1 s during an active sweep, firmware drops to Idle. The driver keeps a dedicated RX thread continuously draining EP `0x81`.
6. **Hardware point limit & segmentation:** `limits_maxPoints = 4501`, minimum `points = 2` (`points == 1` divides by zero in firmware). Sweeps >4501 points are automatically segmented on the host.
7. **Harmonic mixing:** Any frequency `> limits_maxFreq` (6 GHz) automatically engages 5th source / 3rd LO harmonic mixing up to `limits_maxFreqHarmonic` (18 GHz).

## Safety Denylist (`protocol.DANGEROUS_TX_TYPES`)

`librevnactl` refuses at the encoder layer to transmit any flash-modifying or factory-calibration packets:
- `FirmwarePacket (6)`
- `ClearFlash (8)`
- `PerformFirmwareUpdate (9)`
- `SourceCalPoint (18)`
- `ReceiverCalPoint (19)`
- `FrequencyCorrection (22)`
- `DeviceConfiguration (24)`
- `PerformAction (33)`

## `VNADatapoint (27)` S-Parameter Reconstruction

Payload is Structure-of-Arrays: `uint64 frequency_hz`, `int16 cdBm`, `uint16 pointNum`, followed by `float32 real[N]`, `float32 imag[N]`, `uint8 descr[N]` where `N = (payload_len - 12) / 9` (`N = 6` for 2-port, `N = 3` for 1-port).

Each `descr[k]` packs `stage = (d >> 5) & 7`, `is_ref = bool(d & 0x10)`, and port mask bits `0..3` (`P1=0x01`, `P2=0x02`). For each excited port `src` mapped to `stage`, complex `S_{rcv, src} = receiver(stage, rcv) / reference(stage, src)`.
