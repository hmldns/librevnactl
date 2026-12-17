"""Driver tests against protocol-level FakeUSBTransport."""
from __future__ import annotations

import numpy as np
import pytest

from librevnactl.driver import LibreVNA
from librevnactl.errors import ControlError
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
