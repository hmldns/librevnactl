"""Tests for LibreVNA binary protocol v14 framing, bitfields, safety denylist and parsers."""
from __future__ import annotations

import struct
import pytest

from librevnactl.errors import ControlError
from librevnactl.protocol import (
    DANGEROUS_TX_TYPES,
    PacketDecoder,
    PacketType,
    ReferenceSettings,
    SweepSettings,
    encode_packet,
    format_frequency,
    format_frequency_fixed,
    parse_frequency,
    parse_power_dbm,
    parse_time_s,
    unpack_device_info,
    unpack_device_status,
    unpack_vna_datapoint,
)
from tests.fake_librevna import pack_device_info, pack_device_status, pack_vna_datapoint


def test_dangerous_packets_refused():
    for bad in DANGEROUS_TX_TYPES:
        with pytest.raises(ControlError) as exc:
            encode_packet(bad, b"")
        assert exc.value.code == "refused"


def test_framing_resync_and_crc():
    p1 = encode_packet(PacketType.ACK)
    p2 = encode_packet(PacketType.DEVICE_INFO, pack_device_info())
    corrupt = bytearray(p1)
    corrupt[-1] ^= 0xFF  # bad CRC
    stream = b"\x00\xFF\x12garbage" + bytes(corrupt) + p1 + p2
    dec = PacketDecoder()
    # Feed byte-by-byte to exercise partial buffer stitching
    out = []
    for b in stream:
        out.extend(dec.feed(bytes([b])))
    assert len(out) == 2
    assert out[0] == (int(PacketType.ACK), b"")
    assert out[1][0] == int(PacketType.DEVICE_INFO)
    info = unpack_device_info(out[1][1])
    assert info.firmware == "1.6.5"
    assert info.limits_max_freq == 6_000_000_000
    assert info.limits_max_points == 4501
    assert dec.crc_errors == 1


def test_sweep_settings_pack_exact_31_bytes():
    sw = SweepSettings(
        f_start=5_600_000_000, f_stop=6_000_000_000, points=501,
        if_bandwidth=1000, power_dbm=-10.5, standby=True,
        suppress_peaks=True, fixed_power=True, log_sweep=False,
        excited_ports=(1, 2), dwell_time_us=100,
    )
    packed = sw.pack()
    assert len(packed) == 31
    f0, f1, pts, ifbw, p1, flags, stages_word, p2, dwell = struct.unpack("<QQHIhBHhH", packed)
    assert (f0, f1, pts, ifbw, p1, p2, dwell) == (5_600_000_000, 6_000_000_000, 501, 1000, -1050, -1050, 100)
    assert flags == (1 | (1 << 2) | (1 << 3))
    assert (stages_word & 0x7) == 1          # 2 stages - 1
    assert ((stages_word >> 3) & 0x7) == 0   # port 1 = stage 0
    assert ((stages_word >> 6) & 0x7) == 1   # port 2 = stage 1
    assert ((stages_word >> 9) & 0x7) == 2   # port 3 disabled

    # Port 2 only
    sw2 = SweepSettings(f_start=1_000_000, f_stop=2_000_000, points=11, excited_ports=(2,))
    _, _, _, _, _, _, sw_w, _, _ = struct.unpack("<QQHIhBHhH", sw2.pack())
    assert (sw_w & 0x7) == 0
    assert ((sw_w >> 3) & 0x7) == 1  # port 1 disabled
    assert ((sw_w >> 6) & 0x7) == 0  # port 2 = stage 0


def test_vna_datapoint_soa_and_zero_crc():
    raw = pack_vna_datapoint(7, 5_800_000_000, -1000, 0.2 - 0.1j, 0.7 + 0.3j, 0.65 + 0.25j, -0.1 + 0.2j, (1, 2))
    assert len(raw) == 74  # 8 overhead + 12 header + 9*6
    assert raw[-4:] == b"\x00\x00\x00\x00"
    dec = PacketDecoder()
    pkts = dec.feed(raw)
    assert len(pkts) == 1
    dp = unpack_vna_datapoint(pkts[0][1], {1: 0, 2: 1})
    assert dp.point_num == 7
    assert dp.frequency_hz == 5_800_000_000
    assert dp.s11 == pytest.approx(0.2 - 0.1j, abs=1e-6)
    assert dp.s21 == pytest.approx(0.7 + 0.3j, abs=1e-6)
    assert dp.s12 == pytest.approx(0.65 + 0.25j, abs=1e-6)
    assert dp.s22 == pytest.approx(-0.1 + 0.2j, abs=1e-6)


def test_reference_and_status_and_parsers():
    ref = ReferenceSettings(ref_in="auto", ref_out_hz=10_000_000).pack()
    assert len(ref) == 5
    assert struct.unpack("<IB", ref) == (10_000_000, 0x01)
    st = unpack_device_status(pack_device_status())
    assert st.source_locked and st.lo1_locked and not st.adc_overload
    assert st.temp_source_c == 41

    assert parse_frequency("5.8G") == 5_800_000_000
    assert parse_frequency("400MHz") == 400_000_000
    assert format_frequency(5_800_000_000, unit=True) == "5.8 GHz"
    assert len(format_frequency_fixed(5_800_000_000, 4, unit=True)) == len(
        format_frequency_fixed(5_812_400_000, 4, unit=True)
    )
    assert format_frequency_fixed(5_800_000_000, 4, unit=True).strip() == "5.8000 GHz"
    assert parse_power_dbm("-12.5 dBm") == -12.5
    assert parse_time_s("120ps") == pytest.approx(120e-12)
    assert parse_time_s("1.5ns") == pytest.approx(1.5e-9)
