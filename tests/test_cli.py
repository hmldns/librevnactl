"""CLI tests (agentic JSON outputs, preloading, offline apply-cal & compare, permissions)."""
from __future__ import annotations

import json
from pathlib import Path
import numpy as np

from librevnactl import touchstone
from librevnactl.cli import build_parser, main

SAMPLE_CAL = Path(__file__).resolve().parent / "fixtures" / "sample_solt_5_60G-6_00G_501pt.cal"


def test_cli_demo_sweep_summary_export(capsys, tmp_path: Path):
    rc = main(["--demo", "--cal", str(SAMPLE_CAL), "summary", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert "best" in out and "s21" in out and out["cal_interpolation"] == "exact"

    out_s2p = tmp_path / "demo.s2p"
    rc = main(["--demo", "--preset", "antenna-5g8", "export", str(out_s2p), "--json"])
    assert rc == 0
    exp = json.loads(capsys.readouterr().out)
    assert exp["ports"] == 2 and exp["points"] == 501
    ts = touchstone.read(out_s2p)
    assert len(ts["frequencies_hz"]) == 501
    assert ts["s12"] is not None and ts["s22"] is not None


def test_cli_offline_apply_cal_and_compare(capsys, tmp_path: Path):
    # Extract raw Through measurement from sample .cal into raw.s2p, apply-cal, compare with ideal thru!
    raw_cal = json.loads(SAMPLE_CAL.read_text(encoding="utf-8"))
    thru = next(m for m in raw_cal["measurements"] if m["type"] == "Through")["data"]["points"]
    f = np.array([p["frequency"] for p in thru], dtype=float)
    s11 = np.array([p["Sparam"]["m11_real"] + 1j * p["Sparam"]["m11_imag"] for p in thru])
    s21 = np.array([p["Sparam"]["m21_real"] + 1j * p["Sparam"]["m21_imag"] for p in thru])
    s12 = np.array([p["Sparam"]["m12_real"] + 1j * p["Sparam"]["m12_imag"] for p in thru])
    s22 = np.array([p["Sparam"]["m22_real"] + 1j * p["Sparam"]["m22_imag"] for p in thru])

    raw_s2p = tmp_path / "raw_thru.s2p"
    ideal_s2p = tmp_path / "ideal_thru.s2p"
    cal_s2p = tmp_path / "cal_thru.s2p"
    touchstone.write(raw_s2p, f, s11, s21, s12, s22, ports=2)
    touchstone.write(ideal_s2p, f, np.zeros_like(f), np.ones_like(f), np.ones_like(f), np.zeros_like(f), ports=2)

    rc = main(["apply-cal", str(raw_s2p), "--cal-file", str(SAMPLE_CAL), "-o", str(cal_s2p), "--json"])
    assert rc == 0
    res = json.loads(capsys.readouterr().out)
    assert res["interpolation"] == "exact"

    rc = main(["compare", str(ideal_s2p), str(cal_s2p), "--json"])
    assert rc == 0
    cmp = json.loads(capsys.readouterr().out)
    assert cmp["same_grid"] is True
    for k in ("s11", "s21", "s12", "s22"):
        assert cmp["parameters"][k]["max_complex_err"] < 1e-10


def test_cli_permissions_show(capsys):
    rc = main(["permissions", "show", "--json"])
    assert rc == 0
    res = json.loads(capsys.readouterr().out)
    assert "1209" in res["rule"] and "4121" in res["rule"] and 'ATTR{product}=="VNA"' in res["rule"]


def test_cli_session_show_clear_and_fresh_flag(capsys, monkeypatch, tmp_path: Path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    p = build_parser()
    assert p.parse_args(["--fresh", "tui"]).fresh is True
    assert p.parse_args(["tui", "--fresh"]).fresh is True
    assert p.parse_args(["tui"]).fresh is False
    assert p.parse_args(["daemon", "run", "--fresh"]).fresh is True

    sess_file = tmp_path / "librevnactl" / "session.json"
    sess_file.parent.mkdir(parents=True)
    sess_file.write_text(json.dumps({"sweep": {"points": 321}}), encoding="utf-8")

    rc = main(["session", "show", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["exists"] is True and out["session"]["sweep"]["points"] == 321

    rc = main(["session", "clear", "--json"])
    assert rc == 0
    assert not sess_file.exists()
