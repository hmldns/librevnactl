"""Tests for LibreCAL SCPI driver, safety guardrails, auto-port detection, auto-SOLT, and setup metadata."""
from __future__ import annotations

import json
from pathlib import Path
import time

import numpy as np
import pytest

from librevnactl import mathlib, permissions
from librevnactl.config import AppConfig, SweepConfig
from librevnactl.control import WRITES
from librevnactl.demo import _synthetic_dut, make_demo_pair
from librevnactl.errors import ControlError
from librevnactl.hub import Hub
from librevnactl.identity import Identity
from librevnactl.ipc import Client, Endpoint, Service
from librevnactl.librecal import (
    assert_safe_scpi,
    clear_coefficient_cache,
    list_librecal_devices,
    parse_touchstone_lines,
)
from librevnactl.library import Library, default_cal_filename, extract_cal_metadata
from librevnactl.session import SessionStore
from librevnactl.worker import DeviceWorker


def test_librecal_blocks_destructive_scpi_commands():
    for bad in (
        ":BOOTloader",
        "BOOT",
        ":FACT:ENABLEWRITE I_AM_SURE",
        ":FACTORY:DELETE",
        ":COEFF:CREATE USER1 P1_OPEN",
        ":COEFF:DEL USER1 P1_OPEN",
        ":COEFF:ADD 1.0 0.0 0.0",
        ":COEFF:FIN",
        ":TEMP 40",
        ":TEMPERATURE 35",
    ):
        with pytest.raises(ControlError) as exc_info:
            assert_safe_scpi(bad)
        assert exc_info.value.code == "forbidden"

    for good in (
        "*IDN?",
        ":FIRMWARE?",
        ":PORTS?",
        ":TEMP?",
        ":TEMP:STABLE?",
        ":HEAT:POW?",
        ":PORT? 1",
        ":PORT 1 OPEN",
        ":PORT 1 THROUGH 2",
        ":COEFF:LIST?",
        ":COEFF:NUM? FACTORY P1_OPEN",
        ":COEFF:GET? FACTORY P1_OPEN",
        ":COEFF:GET? FACTORY P12_THROUGH 0",
    ):
        assert assert_safe_scpi(good) == good


def test_passive_sysfs_librecal_discovery_and_permissions_rule(tmp_path: Path):
    dev_dir = tmp_path / "1-8"
    (dev_dir / "1-8:1.0" / "tty" / "ttyACM99").mkdir(parents=True)
    (dev_dir / "idVendor").write_text("1209\n", encoding="utf-8")
    (dev_dir / "idProduct").write_text("4122\n", encoding="utf-8")
    (dev_dir / "manufacturer").write_text("LibreVNA\n", encoding="utf-8")
    (dev_dir / "product").write_text("LibreCAL\n", encoding="utf-8")
    (dev_dir / "serial").write_text("SYNTHCAL0001\n", encoding="utf-8")
    (dev_dir / "busnum").write_text("1\n", encoding="utf-8")
    (dev_dir / "devnum").write_text("23\n", encoding="utf-8")

    # Unrelated device should be ignored
    other = tmp_path / "1-4"
    other.mkdir()
    (other / "idVendor").write_text("1209\n", encoding="utf-8")
    (other / "idProduct").write_text("4121\n", encoding="utf-8")
    (other / "product").write_text("VNA\n", encoding="utf-8")

    found = list_librecal_devices(sysfs_root=tmp_path)
    assert len(found) == 1
    assert found[0]["location"] == "1-8"
    assert found[0]["serial"] == "SYNTHCAL0001"
    assert found[0]["vid_pid"] == "1209:4122"
    assert found[0]["devnode"] == "/dev/bus/usb/001/023"

    rule = permissions.prepare_rule()
    assert 'ATTR{idProduct}=="4121"' in rule.text
    assert 'ATTR{idProduct}=="4122"' in rule.text
    assert 'SUBSYSTEM=="tty"' in rule.text and 'ATTRS{product}=="LibreCAL"' in rule.text


def test_touchstone_parser_swaps_s21_s12_for_format3():
    lines = [
        "! test 2-port",
        "# MHz S RI R 50",
        "1000.0 0.1 0.2 0.8 -0.1 0.7 -0.05 0.3 -0.4",
    ]
    tbl = parse_touchstone_lines(lines, 2, filename="LibreCAL/P12_THROUGH")
    assert len(tbl.datapoints) == 1
    freq, sp = tbl.datapoints[0]
    assert freq == pytest.approx(1e9)
    # Touchstone row is S11, S21, S12, S22 -> LibreVNA internal is [S11, S12, S21, S22]
    assert sp[0] == complex(0.1, 0.2)
    assert sp[1] == complex(0.7, -0.05)  # S12
    assert sp[2] == complex(0.8, -0.1)   # S21
    assert sp[3] == complex(0.3, -0.4)   # S22


def test_librecal_fast_and_slow_coeff_download_and_cache():
    clear_coefficient_cache()
    _, cal_factory_fast, _, _ = make_demo_pair(firmware="0.2.3")
    with cal_factory_fast() as dev:
        c1 = dev.load_coefficients("FACTORY", (1, 2), use_cache=False)
        assert len(c1.opens[1].datapoints) == 121
        assert (1, 2) in c1.throughs

    clear_coefficient_cache()
    _, cal_factory_slow, _, _ = make_demo_pair(firmware="0.2.0")
    with cal_factory_slow() as dev:
        c2 = dev.load_coefficients("FACTORY", (1, 2), use_cache=True)
        assert len(c2.opens[1].datapoints) == len(c1.opens[1].datapoints)
        assert c2.throughs[(1, 2)].datapoints[50][1][2] == pytest.approx(c1.throughs[(1, 2)].datapoints[50][1][2])
        # Second call returns cached object
        assert dev.load_coefficients("FACTORY", (1, 2), use_cache=True) is c2


def _start_demo_stack(tmp_path: Path, *, port_wiring=None, noise_std=0.0, stabilized=True):
    clear_coefficient_cache()
    vna_factory, cal_factory, cal_list_fn, cal_state = make_demo_pair(
        port_wiring=port_wiring, noise_std=noise_std, stabilized=stabilized,
    )
    ident = Identity(location="demo", serial="DEMO-LC-TEST")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")
    session = SessionStore(tmp_path / "session.json", enabled=True)
    cfg = AppConfig(sweep=SweepConfig(start_hz=1_000_000_000, stop_hz=6_000_000_000, points=51))
    worker = DeviceWorker(
        ident, app_config=cfg, factory=vna_factory,
        librecal_factory=cal_factory, library=lib, session=session,
    )
    hub = Hub(
        worker.store, lib, worker.submit,
        pipeline=worker.pipeline, session=session,
        librecal_factory=cal_factory, librecal_list_fn=cal_list_fn,
    )
    svc = Service(ep, hub, worker.store).start()
    worker.start()
    client = Client(ep, actor="lc-test", writes=WRITES)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if client.request("describe")["connection"]["state"] == "connected":
            break
        time.sleep(0.05)
    return client, worker, svc, lib, session, cal_state


def test_librecal_auto_solt_recovers_dut_and_persists_setup_metadata(tmp_path: Path):
    client, worker, svc, lib, session, cal_state = _start_demo_stack(
        tmp_path, port_wiring={1: 1, 2: 2}, noise_std=0.0, stabilized=True,
    )
    try:
        st = client.request("librecal_status")
        assert st["connected"] is True
        assert st["stabilized"] is True
        assert st["coeff_sets"] == ["FACTORY"]

        res = client.request("cal_librecal", {
            "port1": "auto",
            "port2": "auto",
            "coeff_set": "FACTORY",
            "sweeps": 1,
            "setup": "blue coax rig 01",
            "save": True,
            "replace": True,
        })
        assert res["port_map"] == {"port1": 1, "port2": 2}
        assert res["setup"] == "blue coax rig 01"
        assert res["saved"] is not None
        assert res["calibration"]["auto_cal"] is None
        saved_path = Path(res["saved"])
        assert saved_path.is_file()
        assert saved_path.name.startswith("blue_coax_rig_01_SOLT_12_")
        # Ports always returned to NONE after calibration
        assert all(v == "NONE" for v in cal_state.ports.values())

        # Format-3 JSON preserves upstream fields + librevnactl setup & params
        raw_cal = json.loads(saved_path.read_text(encoding="utf-8"))
        assert raw_cal["format"] == 3
        assert raw_cal["type"] == "SOLT"
        assert raw_cal["calkit"]["Manufacturer"] == "LibreCAL (FACTORY)"
        assert "blue coax rig 01" in raw_cal["calkit"]["Description"]
        setup_out, params_out = extract_cal_metadata(raw_cal)
        assert setup_out == "blue coax rig 01"
        assert params_out is not None
        assert params_out["source"] == "librecal"
        assert params_out["librecal"]["port_map"] == {"port1": 1, "port2": 2}

        # Verify cal_list summarizes setup & LibreCAL manufacturer
        cals = [c for c in client.request("cal_list")["calibrations"] if c["name"] == saved_path.stem]
        assert len(cals) == 1
        assert cals[0]["setup"] == "blue coax rig 01"
        assert cals[0]["calkit_manufacturer"] == "LibreCAL (FACTORY)"

        # Renaming current calibration setup updates metadata & saves back to the .cal file at once (no stacked prefix)
        renamed = client.request("cal_setup", {"setup": "sma bench cables", "save_file": True})
        assert renamed["setup"] == "sma bench cables"
        assert renamed["saved"] == str(saved_path)
        raw_cal2 = json.loads(saved_path.read_text(encoding="utf-8"))
        setup2, _ = extract_cal_metadata(raw_cal2)
        assert setup2 == "sma bench cables"
        assert raw_cal2["calkit"]["Description"].startswith("sma bench cables | ")
        assert "blue coax rig 01" not in raw_cal2["calkit"]["Description"]

        # Verify calibrated sweep recovers exact synthetic DUT despite non-ideal LibreCAL standards + 12-term error box!
        sw = client.request("sweep", {})
        f = np.asarray(sw["frequencies_hz"], dtype=float)
        t11, t21, t12, t22 = _synthetic_dut(f, "dut")
        c11 = mathlib.as_complex(sw["s11"])
        c21 = mathlib.as_complex(sw["s21"])
        c12 = mathlib.as_complex(sw["s12"])
        c22 = mathlib.as_complex(sw["s22"])
        assert np.max(np.abs(c11 - t11)) < 5e-3
        assert np.max(np.abs(c21 - t21)) < 5e-3
        assert np.max(np.abs(c12 - t12)) < 5e-3
        assert np.max(np.abs(c22 - t22)) < 5e-3

        # Re-loading the saved format-3 file into a brand-new NativeCalibration succeeds cleanly
        reloaded = mathlib.NativeCalibration()
        rinfo = reloaded.load_file(saved_path)
        assert rinfo["active"] is True
        assert rinfo["type"] == "SOLT"
        assert rinfo["ports"] == [1, 2]

        # Starting a new unnamed auto-cal does NOT silently inherit the prior active cal's setup name
        unnamed = client.request("cal_librecal", {
            "port1": 1,
            "port2": 2,
            "sweeps": 1,
            "save": False,
        })
        assert unnamed["setup"] == ""
        assert unnamed["calibration"]["setup"] == ""
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_librecal_reversed_wiring_sets_reverse_standard_and_recovers_dut(tmp_path: Path):
    # VNA Port 1 -> LibreCAL Port 2, VNA Port 2 -> LibreCAL Port 1
    client, worker, svc, _, _, _ = _start_demo_stack(
        tmp_path, port_wiring={1: 2, 2: 1}, noise_std=0.0, stabilized=True,
    )
    try:
        det = client.request("librecal_detect_ports", {})
        assert det["port1"] == 2 and det["port2"] == 1

        res = client.request("cal_librecal", {
            "port1": "auto",
            "port2": "auto",
            "sweeps": 1,
            "save": False,
        })
        assert res["port_map"] == {"port1": 2, "port2": 1}
        meas = res["calibration"]["info"]["measurements"]
        thru = [m for m in meas if m["type"] == "Through"][0]
        assert thru["reverse_standard"] is True

        sw = client.request("sweep", {})
        f = np.asarray(sw["frequencies_hz"], dtype=float)
        t11, t21, t12, t22 = _synthetic_dut(f, "dut")
        assert np.max(np.abs(mathlib.as_complex(sw["s11"]) - t11)) < 5e-3
        assert np.max(np.abs(mathlib.as_complex(sw["s21"]) - t21)) < 5e-3
        assert np.max(np.abs(mathlib.as_complex(sw["s12"]) - t12)) < 5e-3
        assert np.max(np.abs(mathlib.as_complex(sw["s22"]) - t22)) < 5e-3
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_librecal_unstable_temperature_gate_and_one_port_osl(tmp_path: Path):
    client, worker, svc, _, _, _ = _start_demo_stack(
        tmp_path, port_wiring={1: 1, 2: 2}, noise_std=0.0, stabilized=False,
    )
    try:
        with pytest.raises(ControlError) as exc_info:
            client.request("cal_librecal", {"port1": 1, "port2": "unused", "sweeps": 1, "save": False})
        assert exc_info.value.code == "not_ready"

        res = client.request("cal_librecal", {
            "port1": 1,
            "port2": "unused",
            "sweeps": 1,
            "allow_unstable_temp": True,
            "save": False,
            "setup": "p1-only-test",
        })
        assert res["calibration"]["type"] == "OSL"
        assert res["calibration"]["ports"] == [1]
        assert res["setup"] == "p1-only-test"

        # Verify 1-port OSL removes P1 directivity/source-match/tracking on 1-port standards (S21=0)
        client.request("demo_fixture", {"fixture": "load"})
        sw_load = client.request("sweep", {})
        assert np.max(np.abs(mathlib.as_complex(sw_load["s11"]))) < 5e-3
        client.request("demo_fixture", {"fixture": "short"})
        sw_short = client.request("sweep", {})
        assert np.max(np.abs(mathlib.as_complex(sw_short["s11"]) + 1.0)) < 5e-3
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_librecal_grid_overrides_and_setup_save_unsaved(tmp_path: Path):
    client, worker, svc, _, _, _ = _start_demo_stack(
        tmp_path, port_wiring={1: 1, 2: 2}, noise_std=0.0, stabilized=True,
    )
    try:
        res = client.request("cal_librecal", {
            "port1": 1,
            "port2": 2,
            "start": "2G",
            "stop": "4G",
            "points": 41,
            "ifbw": "2k",
            "power_dbm": -15.0,
            "sweeps": 1,
            "setup": "band 2g 4g",
            "save": False,
        })
        cinfo = res["calibration"]["info"]
        assert cinfo["start_hz"] == pytest.approx(2_000_000_000.0)
        assert cinfo["stop_hz"] == pytest.approx(4_000_000_000.0)
        assert cinfo["points"] == 41
        desc = client.request("describe")
        assert desc["settings"]["start_hz"] == 2_000_000_000
        assert desc["settings"]["stop_hz"] == 4_000_000_000
        assert desc["settings"]["points"] == 41
        assert desc["settings"]["ifbw_hz"] == 2000
        assert desc["settings"]["power_dbm"] == pytest.approx(-15.0)
        assert res["calibration"]["source"] is None

        # Renaming setup on an unsaved active cal saves it immediately using '_' for spaces
        renamed = client.request("cal_setup", {"setup": "renamed unsaved rig", "save_file": True})
        assert renamed["setup"] == "renamed unsaved rig"
        assert renamed["saved"] is not None
        saved_path = Path(renamed["saved"])
        assert saved_path.is_file()
        assert saved_path.name == "renamed_unsaved_rig_SOLT_12_2G-4G_41pt.cal"
        raw = json.loads(saved_path.read_text(encoding="utf-8"))
        assert extract_cal_metadata(raw)[0] == "renamed unsaved rig"
        assert raw["calkit"]["Description"].startswith("renamed unsaved rig | ")
        assert "band 2g 4g" not in raw["calkit"]["Description"]
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_librecal_error_does_not_disconnect_librevna(tmp_path: Path):
    client, worker, svc, _, _, _ = _start_demo_stack(
        tmp_path, port_wiring={1: 1, 2: 2}, noise_std=0.0, stabilized=True,
    )
    try:
        gen_before = client.request("describe")["connection"]["generation"]

        class _FailingLibreCAL:
            def __init__(self, **_kw):
                pass

            def open(self):
                raise ControlError("librecal_error", "simulated LibreCAL serial drop")

            def close(self):
                pass

            def reset_ports(self):
                pass

        worker.controller.librecal_factory = _FailingLibreCAL
        with pytest.raises(ControlError) as exc_info:
            client.request("cal_librecal", {"port1": 1, "port2": 2, "sweeps": 1, "save": False})
        assert exc_info.value.code == "librecal_error"

        # LibreVNA MUST remain connected on the exact same generation!
        desc = client.request("describe")
        assert desc["connection"]["state"] == "connected"
        assert desc["connection"]["generation"] == gen_before
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_default_cal_filename_with_setup_slug():
    assert default_cal_filename("SOLT", [1, 2], 5.6e9, 6.0e9, 501, setup_name="small blue cables / #1") == (
        "small_blue_cables_1_SOLT_12_5_6G-6G_501pt.cal"
    )
    assert default_cal_filename("SOLT", [1, 2], 5.6e9, 6.0e9, 501, setup_name="bare ports") == (
        "bare_ports_SOLT_12_5_6G-6G_501pt.cal"
    )
    assert default_cal_filename("SOLT", [1, 2], 5.6e9, 6.0e9, 501) == "SOLT_12_5_6G-6G_501pt.cal"
