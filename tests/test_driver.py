"""Driver tests against protocol-level FakeUSBTransport."""
from __future__ import annotations

from pathlib import Path
import time

import numpy as np
import pytest

from librevnactl.driver import LibreVNA
from librevnactl.errors import ControlError
from librevnactl.identity import presence, select_identity
from librevnactl.protocol import PacketType, ReferenceSettings, SweepSettings
from tests.fake_librevna import FakeUSBTransport


def test_driver_handshake_sweep_and_stale_discard():
    transport = FakeUSBTransport()
    transport.inject_stale_before_ack = True

    with LibreVNA(transport_factory=lambda **kw: transport) as vna:
        assert vna.firmware == "1.6.5"
        assert vna.info()["serial"] == "FAKE37453479"

        sw = SweepSettings(f_start=1_000_000_000, f_stop=2_000_000_000, points=51, if_bandwidth=5000)
        res = vna.sweep_once(sw)
        assert len(res.frequencies_hz) == 51
        assert res.frequencies_hz[0] == pytest.approx(1e9)  # stale 123456 Hz discarded!
        assert res.frequencies_hz[-1] == pytest.approx(2e9)
        assert np.all(np.abs(res.s21) > 0.7)

        # Second sweep reuses standby config without re-sending SweepSettings
        before = transport.seen_commands.count(PacketType.SWEEP_SETTINGS)
        res2 = vna.sweep_once(sw)
        assert len(res2.frequencies_hz) == 51
        assert transport.seen_commands.count(PacketType.SWEEP_SETTINGS) == before

        # Reference switch sends SetIdle before Reference
        vna.set_reference(ReferenceSettings(ref_in="external", ref_out_hz=10_000_000))
        ref_idx = transport.seen_commands.index(PacketType.REFERENCE)
        assert transport.seen_commands[ref_idx - 1] == PacketType.SET_IDLE


def test_driver_auto_segmentation_above_hw_limit():
    transport = FakeUSBTransport(max_points=50)
    with LibreVNA(transport_factory=lambda **kw: transport) as vna:
        sw = SweepSettings(f_start=1_000_000_000, f_stop=2_000_000_000, points=101, if_bandwidth=5000)
        res = vna.sweep_once(sw)
        assert len(res.frequencies_hz) == 101
        assert res.frequencies_hz[0] == pytest.approx(1e9)
        assert res.frequencies_hz[-1] == pytest.approx(2e9)
        assert np.all(np.diff(res.frequencies_hz) > 0)


def test_driver_rejects_wrong_protocol_version():
    transport = FakeUSBTransport(proto_ver=99)
    with pytest.raises(ControlError) as exc:
        LibreVNA(transport_factory=lambda **kw: transport).open()
    assert exc.value.code == "protocol"


def test_driver_recovers_from_dropped_point_and_mid_sweep_abort():
    transport = FakeUSBTransport()
    with LibreVNA(transport_factory=lambda **kw: transport) as vna:
        sw = SweepSettings(f_start=1_000_000_000, f_stop=2_000_000_000, points=21, if_bandwidth=5000)

        # Simulate a dropped point in standby sweep -> driver detects at point N-1 and retries quickly (<2s)
        transport.drop_point_once = 5
        t0 = time.monotonic()
        res = vna.sweep_once(sw, timeout=5.0)
        assert res is not None and len(res.frequencies_hz) == 21
        assert time.monotonic() - t0 < 2.0
        assert transport.seen_commands.count(PacketType.INITIATE_SWEEP) == 2

        # Simulate mid-sweep abort -> next sweep_once re-uploads SWEEP_SETTINGS to reset FPGA cleanly
        before_cfg = transport.seen_commands.count(PacketType.SWEEP_SETTINGS)
        aborted = vna.sweep_once(sw, abort_check=lambda: True)
        assert aborted is None
        res2 = vna.sweep_once(sw)
        assert res2 is not None and len(res2.frequencies_hz) == 21
        assert transport.seen_commands.count(PacketType.SWEEP_SETTINGS) == before_cfg + 1


def test_identity_follows_serial_across_usb_port_reconnect(tmp_path: Path, monkeypatch):
    def _make_usb_entry(sysfs: Path, loc: str, serial: str, devnode: Path):
        dev = sysfs / loc
        dev.mkdir(parents=True, exist_ok=True)
        (dev / "idVendor").write_text("1209\n", encoding="utf-8")
        (dev / "idProduct").write_text("4121\n", encoding="utf-8")
        (dev / "product").write_text("VNA\n", encoding="utf-8")
        (dev / "serial").write_text(f"{serial}\n", encoding="utf-8")
        (dev / "busnum").write_text("1\n", encoding="utf-8")
        (dev / "devnum").write_text("24\n", encoding="utf-8")
        return dev

    sysfs = tmp_path / "sysfs"
    devnode = tmp_path / "devnode"
    devnode.write_text("", encoding="utf-8")
    _make_usb_entry(sysfs, "1-8", "AABBCCDDEEFF", devnode)

    import librevnactl.identity as ident_mod
    import librevnactl.usb as usb_mod

    orig_list = usb_mod.list_devices

    def _patched_list(root=sysfs):
        devs = orig_list(sysfs)
        for d in devs:
            d["devnode"] = str(devnode)
            d["accessible"] = True
        return devs

    monkeypatch.setattr(usb_mod, "list_devices", _patched_list)
    monkeypatch.setattr(ident_mod, "list_devices", _patched_list)

    # Auto-selected identity does NOT pin USB port location
    auto_id = select_identity()
    assert auto_id.serial == "AABBCCDDEEFF" and auto_id.location == "1-8" and auto_id.pin_location is False

    # Explicit --device pins USB port location
    pinned_id = select_identity(location="1-8")
    assert pinned_id.pin_location is True

    # Simulate unplugging from USB 1-8 and reconnecting on USB 1-4
    for p in (sysfs / "1-8").iterdir():
        p.unlink()
    (sysfs / "1-8").rmdir()
    _make_usb_entry(sysfs, "1-4", "AABBCCDDEEFF", devnode)

    # Auto-selected identity immediately detects 'ready' on new port 1-4 and resolves to 1-4!
    st, tok = presence(auto_id, sysfs)
    assert st == "ready" and tok[0] == "1-4"
    resolved = auto_id.resolve()
    assert resolved.location == "1-4" and resolved.serial == "AABBCCDDEEFF"

    # Explicitly location-pinned identity (--device 1-8) stays absent until 1-8 returns
    st_pin, _ = presence(pinned_id, sysfs)
    assert st_pin == "absent"
