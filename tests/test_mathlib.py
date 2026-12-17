"""Python tests for the compiled C++17 LibreVNA math library and RF analysis."""
from __future__ import annotations

import json
from pathlib import Path
import numpy as np
import pytest

from librevnactl import mathlib, touchstone

SAMPLE_CAL = Path(__file__).resolve().parent / "fixtures" / "sample_solt_5_60G-6_00G_501pt.cal"


def test_sample_cal_format3_load_and_self_consistency():
    cal = mathlib.NativeCalibration()
    info = cal.load_file(SAMPLE_CAL)
    assert info["active"] is True
    assert info["type"] == "SOLT"
    assert info["ports"] == [1, 2]
    assert info["device"] == "DEMO00000001"
    assert info["points"] == 501
    assert info["start_hz"] == pytest.approx(5.6e9)
    assert info["stop_hz"] == pytest.approx(6.0e9)

    raw_json = json.loads(SAMPLE_CAL.read_text(encoding="utf-8"))
    thru = next(m for m in raw_json["measurements"] if m["type"] == "Through")
    pts = thru["data"]["points"]
    f = np.array([p["frequency"] for p in pts], dtype=float)
    s11 = np.array([p["Sparam"]["m11_real"] + 1j * p["Sparam"]["m11_imag"] for p in pts])
    s21 = np.array([p["Sparam"]["m21_real"] + 1j * p["Sparam"]["m21_imag"] for p in pts])
    s12 = np.array([p["Sparam"]["m12_real"] + 1j * p["Sparam"]["m12_imag"] for p in pts])
    s22 = np.array([p["Sparam"]["m22_real"] + 1j * p["Sparam"]["m22_imag"] for p in pts])

    c11, c21, c12, c22, interp = cal.correct_2port(f, s11, s21, s12, s22)
    assert interp == "exact"
    assert np.max(np.abs(c11)) < 1e-12
    assert np.max(np.abs(c22)) < 1e-12
    assert np.max(np.abs(c21 - 1.0)) < 1e-12
    assert np.max(np.abs(c12 - 1.0)) < 1e-12

    # Interpolation statuses
    assert cal.interpolation_status(np.linspace(5.7e9, 5.9e9, 101)) == "interpolated"
    assert cal.interpolation_status(np.linspace(5.0e9, 6.0e9, 101)) == "extrapolated"

    # Format-3 JSON round-trip preserves uint64 standard IDs and error terms
    roundtrip = json.loads(cal.to_json())
    assert roundtrip["format"] == 3
    assert roundtrip["type"] == "SOLT"
    assert roundtrip["ports"] == [1, 2]
    orig_ids = {s["params"]["id"] for s in raw_json["calkit"]["standards"]}
    rt_ids = {s["params"]["id"] for s in roundtrip["calkit"]["standards"]}
    assert orig_ids == rt_ids


def test_interactive_solt_and_osl_and_thru_norm():
    f = np.linspace(1e9, 5e9, 41)
    # Forward 1-port + 2-port error model
    d1, r1, s1 = 0.04 + 0.02j, 0.85 - 0.1j, 0.06 - 0.03j
    d2, r2, s2 = -0.03 + 0.01j, 0.82 + 0.08j, 0.05 + 0.02j
    l21, t21 = 0.05 + 0.01j, 0.78 - 0.12j
    l12, t12 = 0.04 - 0.02j, 0.76 - 0.10j

    def fwd(s11, s21, s12, s22):
        det = s11 * s22 - s12 * s21
        df = 1 - s1 * s11 - l21 * s22 + s1 * l21 * det
        dr = 1 - l12 * s11 - s2 * s22 + l12 * s2 * det
        return (
            d1 + r1 * (s11 - l21 * det) / df,
            t21 * s21 / df,
            t12 * s12 / dr,
            d2 + r2 * (s22 - l12 * det) / dr,
        )

    cal = mathlib.NativeCalibration()
    o1, _, _, o2 = fwd(np.ones_like(f), np.zeros_like(f), np.zeros_like(f), np.ones_like(f))
    sh1, _, _, sh2 = fwd(-np.ones_like(f), np.zeros_like(f), np.zeros_like(f), -np.ones_like(f))
    ld1, _, _, ld2 = fwd(np.zeros_like(f), np.zeros_like(f), np.zeros_like(f), np.zeros_like(f))
    t11, t21m, t12m, t22 = fwd(np.zeros_like(f), np.ones_like(f), np.ones_like(f), np.zeros_like(f))

    cal.set_oneport("Open", 1, f, o1)
    cal.set_oneport("Short", 1, f, sh1)
    cal.set_oneport("Load", 1, f, ld1)
    cal.set_oneport("Open", 2, f, o2)
    cal.set_oneport("Short", 2, f, sh2)
    cal.set_oneport("Load", 2, f, ld2)
    cal.set_twoport("Through", 1, 2, f, t11, t21m, t12m, t22)
    cal.compute("SOLT", [1, 2])

    dut11 = 0.3 * np.exp(-1j * f / 1e9)
    dut21 = 0.65 * np.exp(-2j * f / 1e9)
    dut12 = 0.62 * np.exp(-2.1j * f / 1e9)
    dut22 = 0.25 * np.exp(0.8j * f / 1e9)
    m11, m21, m12, m22 = fwd(dut11, dut21, dut12, dut22)
    c11, c21, c12, c22, _ = cal.correct_2port(f, m11, m21, m12, m22)
    assert np.max(np.abs(c11 - dut11)) < 1e-12
    assert np.max(np.abs(c21 - dut21)) < 1e-12
    assert np.max(np.abs(c12 - dut12)) < 1e-12
    assert np.max(np.abs(c22 - dut22)) < 1e-12

    # 1-port OSL
    cal.compute("OSL", [1])
    c11_1p, _, _, _, _ = cal.correct_2port(f, fwd(dut11, np.zeros_like(f), np.zeros_like(f), np.zeros_like(f))[0],
                                           np.zeros_like(f), np.zeros_like(f), np.zeros_like(f))
    assert np.max(np.abs(c11_1p - dut11)) < 1e-12


def test_port_extension_renorm_group_delay_tdr_and_touchstone(tmp_path: Path):
    f = np.linspace(30e6, 6.0e9, 200)  # harmonic grid: step=30M = start!
    delay = 80e-12
    refl = np.exp(-1j * 4 * np.pi * f * delay)
    fit = mathlib.autofit_port_extension(f, refl)
    assert fit["delay_s"] == pytest.approx(delay, abs=1e-13)
    c11, _, _, _ = mathlib.apply_port_extension_2port(1, fit["delay_s"], fit["dc_loss_db"], fit["loss_db"],
                                                      fit["ref_freq_hz"], f, refl, refl, refl, refl)
    assert np.max(np.abs(c11 - 1.0)) < 1e-9

    # Impedance renorm
    z = np.zeros(5, dtype=np.complex128)
    r11, _, _, _ = mathlib.renormalize_impedance_2port(50.0, 75.0, z, z, z, z)
    assert np.allclose(r11, -0.2, atol=1e-12)

    # Group delay
    s21 = np.exp(-1j * 2 * np.pi * f * 1.5e-9)
    gd = mathlib.group_delay(f, s21, aperture=5)
    assert gd[100] == pytest.approx(1.5e-9, abs=1e-13)

    # TDR bandpass & lowpass_step
    tdr_res = mathlib.tdr(f, 0.5 * np.exp(-1j * 2 * np.pi * f * (2 * 1.2 / (299_792_458 * 0.66))),
                          mode="bandpass", velocity_factor=0.66)
    assert any(abs(p["distance_m"] - 1.2) < 0.05 for p in tdr_res["peaks"])

    # Full 4-param Touchstone round-trip + compare_sweeps
    s2p = tmp_path / "dut.s2p"
    touchstone.write(s2p, f, refl * 0.2, s21 * 0.8, s21 * 0.75, refl * 0.15, ports=2)
    loaded = touchstone.read(s2p)
    cmp = mathlib.compare_sweeps(loaded, loaded)
    assert cmp["same_grid"] is True
    assert cmp["parameters"]["s12"]["max_complex_err"] == 0.0
    assert cmp["parameters"]["s22"]["max_complex_err"] == 0.0
