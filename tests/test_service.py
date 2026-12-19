"""Service, Hub, Unix RPC, Web API, preloading (A3), locks and live demo SOLT calibration tests."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import time
import urllib.request
import urllib.error

import numpy as np
import pytest

from librevnactl import touchstone
from librevnactl.cli import build_parser
from librevnactl.config import AppConfig, CalibrationConfig, SweepConfig, load_config
from librevnactl.control import WRITES
from librevnactl.demo import DemoLibreVNA, _error_box, _synthetic_dut
from librevnactl.driver import RawSweep
from librevnactl.errors import ControlError
from librevnactl.hub import Hub
from librevnactl.identity import Identity
from librevnactl.ipc import Client, Endpoint, Service
from librevnactl.library import Library, extract_cal_metadata
from librevnactl.mathlib import NativeCalibration, as_complex
from librevnactl.session import SessionStore
from librevnactl.web import WebConfig, WebServer
from librevnactl.worker import DeviceWorker

SAMPLE_CAL = Path(__file__).resolve().parent / "fixtures" / "sample_solt_5_60G-6_00G_501pt.cal"


def _wait_connected(client: Client, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        desc = client.request("describe")
        if desc["connection"]["state"] == "connected":
            return desc
        time.sleep(0.05)
    raise AssertionError("worker did not reach connected state")


def test_preloading_a3_rules(tmp_path: Path):
    # Case 1: --cal only, no explicit sweep -> adopt_sweep='auto' adopts 5.6G-6.0G 501pt!
    cfg_auto = AppConfig(calibration=CalibrationConfig(file=SAMPLE_CAL, enabled=True, adopt_sweep="auto"))
    ident = Identity(location="demo", serial="DEMO-A3-1")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")
    worker = DeviceWorker(ident, app_config=cfg_auto, factory=DemoLibreVNA, library=lib)
    hub = Hub(worker.store, lib, worker.submit, pipeline=worker.pipeline)
    svc = Service(ep, hub, worker.store).start()
    worker.start()
    try:
        client = Client(ep, actor="agent", writes=WRITES)
        desc = _wait_connected(client)
        assert desc["settings"]["start_hz"] == 5_600_000_000
        assert desc["settings"]["stop_hz"] == 6_000_000_000
        assert desc["settings"]["points"] == 501
        assert desc["calibration"]["enabled"] is True
        assert desc["calibration"]["type"] == "SOLT"
    finally:
        worker.stop()
        worker.join()
        svc.close()

    # Case 2: config.toml specifies explicit sweep + .cal -> adopt_sweep='auto' keeps config sweep!
    toml_file = tmp_path / "bench.toml"
    toml_file.write_text(
        f'[calibration]\nfile = "{SAMPLE_CAL}"\nadopt_sweep = "auto"\n\n'
        '[sweep]\nstart = "5.7G"\nstop = "5.9G"\npoints = 101\nifbw = "2k"\npower_dbm = -15\n',
        encoding="utf-8",
    )
    cfg_override = load_config(toml_file)
    ident2 = Identity(location="demo", serial="DEMO-A3-2")
    ep2 = Endpoint(ident2, tmp_path)
    worker2 = DeviceWorker(ident2, app_config=cfg_override, factory=DemoLibreVNA, library=lib)
    hub2 = Hub(worker2.store, lib, worker2.submit, pipeline=worker2.pipeline)
    svc2 = Service(ep2, hub2, worker2.store).start()
    worker2.start()
    try:
        client2 = Client(ep2, actor="agent", writes=WRITES)
        desc2 = _wait_connected(client2)
        assert desc2["settings"]["start_hz"] == 5_700_000_000
        assert desc2["settings"]["stop_hz"] == 5_900_000_000
        assert desc2["settings"]["points"] == 101
        assert desc2["settings"]["ifbw_hz"] == 2000
        assert desc2["settings"]["power_dbm"] == -15.0
        sw = client2.request("sweep", {})
        assert sw["cal_interpolation"] == "interpolated"
    finally:
        worker2.stop()
        worker2.join()
        svc2.close()


def test_full_demo_solt_calibration_locks_and_web_api(tmp_path: Path):
    ident = Identity(location="demo", serial="DEMO-FULL")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")
    cfg = AppConfig(sweep=SweepConfig(start_hz=5_600_000_000, stop_hz=6_000_000_000, points=51))
    worker = DeviceWorker(
        ident, app_config=cfg,
        factory=lambda **kw: DemoLibreVNA(**kw, noise_std=0.0),
        library=lib,
    )
    hub = Hub(worker.store, lib, worker.submit, pipeline=worker.pipeline)
    web = WebServer(hub, worker.store, WebConfig(listen="127.0.0.1", port=0)).start()
    web_auth = WebServer(
        hub, worker.store,
        WebConfig(listen="127.0.0.1", port=0, token="test-secret-token-1234567890", require_token=True),
    ).start()
    svc = Service(ep, hub, worker.store, extra={"web": web.public()}).start()
    worker.start()
    try:
        c1 = Client(ep, actor="agent-1", writes=WRITES)
        c2 = Client(ep, actor="agent-2", writes=WRITES)
        _wait_connected(c1)

        # Control lock enforcement
        lk = c1.request("lock", {"purpose": "calibrating"})
        c1.lock = lk["token"]
        with pytest.raises(ControlError) as exc:
            c2.request("configure", {"points": 101})
        assert exc.value.code == "locked"

        # Measure full 2-port SOLT standards in demo mode (zero noise!)
        for fix, mtype, port_args in [
            ("open", "Open", {"port": 1}),
            ("short", "Short", {"port": 1}),
            ("load", "Load", {"port": 1}),
            ("open", "Open", {"port": 2}),
            ("short", "Short", {"port": 2}),
            ("load", "Load", {"port": 2}),
            ("thru", "Through", {"port1": 1, "port2": 2}),
            ("isolation", "Isolation", {}),
        ]:
            c1.request("demo_fixture", {"fixture": fix})
            c1.request("cal_measure", {"type": mtype, "sweeps": 1, **port_args})

        cal_res = c1.request("cal_compute", {"type": "SOLT", "ports": [1, 2]})
        assert cal_res["enabled"] is True and cal_res["active"] is True

        # Switch back to DUT and verify calibrated sweep matches true synthetic DUT to < 1e-6!
        c1.request("demo_fixture", {"fixture": "dut"})
        sw = c1.request("sweep", {})
        assert sw["cal_interpolation"] == "exact"
        f = np.asarray(sw["frequencies_hz"], dtype=float)
        t11, t21, t12, t22 = _synthetic_dut(f, "dut")
        assert np.max(np.abs(as_complex(sw["s11"]) - t11)) < 1e-6
        assert np.max(np.abs(as_complex(sw["s21"]) - t21)) < 1e-6
        assert np.max(np.abs(as_complex(sw["s12"]) - t12)) < 1e-6
        assert np.max(np.abs(as_complex(sw["s22"]) - t22)) < 1e-6

        # Save format-3 .cal and verify valid LibreVNA JSON
        saved = c1.request("cal_save", {"name": "demo_solt", "replace": True})
        cal_json = json.loads(Path(saved["saved"]).read_text(encoding="utf-8"))
        assert cal_json["format"] == 3 and cal_json["type"] == "SOLT" and len(cal_json["measurements"]) == 8

        c1.request("unlock")

        # Default Web UI works without a token
        base = web.public()["url"]
        assert "?token=" not in web.link()
        with urllib.request.urlopen(f"{base}api/describe") as resp:
            body = json.loads(resp.read().decode("utf-8"))
            assert body["result"]["calibration"]["type"] == "SOLT"

        with urllib.request.urlopen(f"{base}api/cal.cal") as resp:
            downloaded = json.loads(resp.read().decode("utf-8"))
            assert downloaded["format"] == 3

        # Verify Web UI HTML & interactive assets serve cleanly
        with urllib.request.urlopen(base) as resp:
            html = resp.read().decode("utf-8")
            assert 'id="cal-modal"' in html and 'data-tab="load"' in html and 'data-tab="calibrate"' in html
            assert 'id="dut-name"' in html and 'id="export-preview"' in html
            assert 'id="marker-modal"' in html and 'id="mm-list"' in html
            assert 'id="sec-settings"' in html and 'id="theme-select"' in html
            assert 'id="dev-info-btn"' in html and 'id="dev-popover"' in html
        for asset in ("style.css", "charts.js", "app.js"):
            with urllib.request.urlopen(f"{base}static/{asset}") as resp:
                assert resp.status == 200 and len(resp.read()) > 500

        # Trigger a live sweep via a sweep subscriber, set DUT name, and verify Web /api/export filename + header
        sub = worker.store.bus.subscribe({"sweep"})
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and worker.store.sweep is None:
                time.sleep(0.05)
        finally:
            worker.store.bus.unsubscribe(sub)
        assert worker.store.sweep is not None
        c1.request("configure", {"dut_name": "bpf 5.8G"})
        with urllib.request.urlopen(f"{base}api/export?source=live&ports=2") as resp:
            cd = resp.headers.get("Content-Disposition") or ""
            s2p_text = resp.read().decode("utf-8")
            assert re.search(r'filename="bpf-5\.8G_\d{8}-\d{6}_5\.6G-6G_51pt\.s2p"', cd), cd
            assert "! DUT: bpf 5.8G" in s2p_text

        # Opt-in --web-token / require_token=True enforces token auth
        auth_base = web_auth.public()["url"]
        assert "?token=" in web_auth.link()
        with pytest.raises(urllib.error.HTTPError) as http_err:
            urllib.request.urlopen(f"{auth_base}api/describe")
        assert http_err.value.code == 401

        req = urllib.request.Request(
            f"{auth_base}api/describe",
            headers={"Authorization": f"Bearer {web_auth.token}"},
        )
        with urllib.request.urlopen(req) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            assert body["result"]["calibration"]["type"] == "SOLT"

        # Port fallback: starting a second WebServer on the same occupied port falls back cleanly
        web2 = WebServer(
            hub, worker.store,
            WebConfig(listen="127.0.0.1", port=web.port, allow_port_fallback=True),
        ).start()
        try:
            assert web2.port != web.port
        finally:
            web2.close()
    finally:
        worker.stop()
        worker.join()
        svc.close()
        web.close()
        web_auth.close()


def test_session_persistence_all_settings_and_overrides(tmp_path: Path):
    global_cfg = tmp_path / "global_config.toml"
    global_cfg.write_text(
        f'persist_state = true\n\n[calibration]\nfile = "{SAMPLE_CAL}"\nenabled = true\n\n'
        '[sweep]\nifbw = "5k"\npower_dbm = -10\n',
        encoding="utf-8",
    )
    custom_calkit = tmp_path / "bench.calkit"
    sample_raw = json.loads(SAMPLE_CAL.read_text(encoding="utf-8"))
    ck_data = dict(sample_raw["calkit"])
    ck_data["Description"] = "Custom Bench SMA Kit"
    custom_calkit.write_text(json.dumps(ck_data, indent=2), encoding="utf-8")

    session = SessionStore(tmp_path / "session.json", enabled=True)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")

    def _run_session(tag: str, cfg: AppConfig, fn):
        ident = Identity(location="demo", serial=f"DEMO-SESS-{tag}")
        ep = Endpoint(ident, tmp_path)
        worker = DeviceWorker(
            ident, app_config=cfg,
            factory=lambda **kw: DemoLibreVNA(**kw, noise_std=0.0),
            library=lib, session=session,
        )
        hub = Hub(worker.store, lib, worker.submit, pipeline=worker.pipeline, session=session)
        svc = Service(ep, hub, worker.store).start()
        worker.start()
        try:
            client = Client(ep, actor="tester", writes=WRITES)
            desc = _wait_connected(client)
            return fn(client, desc)
        finally:
            worker.stop()
            worker.join()
            svc.close()

    def _load_global_non_explicit() -> AppConfig:
        cfg = load_config(global_cfg)
        cfg.explicit_config = False  # simulate ~/.config/librevnactl/config.toml auto-load
        return cfg

    # Session 1: configure EVERY setting (sweep, cal, calkit, deembedding, markers, paused)
    def _s1(c: Client, _desc: dict):
        c.request("configure", {
            "start": "5.65G", "stop": "5.95G", "points": 201, "ifbw": "2k",
            "power_dbm": -15.0, "dwell_us": 250, "excited_ports": [1],
            "log_sweep": True, "suppress_peaks": False, "fixed_power": False,
            "averaging": 4, "ref_in": "external", "ref_out_hz": 10_000_000, "dut_name": "antenna-v3",
        })
        c.request("cal_load", {"path": str(SAMPLE_CAL), "adopt_sweep": False})
        c.request("cal_calkit_load", {"path": str(custom_calkit)})
        c.request("deembed_set", {
            "port1_delay": "42ps", "port1_dc_loss_db": 0.1, "port1_loss_db": 0.4,
            "port1_ref_freq": "1G", "port2_delay": "15ps", "z0_ohm": 75.0,
        })
        c.request("markers", {"markers": [{"id": 1, "frequency_hz": 5.8e9, "label": "ctr"}]})
        c.request("acquire", {"running": False})

    _run_session("1", _load_global_non_explicit(), _s1)
    assert not session.auto_cal_path.exists()  # file-backed .cal is referenced directly, not duplicated

    # Session 2: plain restart restores EVERY SINGLE setting identically
    def _s2(c: Client, desc: dict):
        s = desc["settings"]
        assert s["start_hz"] == 5_650_000_000
        assert s["stop_hz"] == 5_950_000_000
        assert s["points"] == 201
        assert s["ifbw_hz"] == 2000
        assert s["power_dbm"] == -15.0
        assert s["dwell_us"] == 250
        assert s["excited_ports"] == [1]
        assert s["log_sweep"] is True
        assert s["suppress_peaks"] is False
        assert s["fixed_power"] is False
        assert s["averaging"] == 4
        assert s["ref_in"] == "external"
        assert s["ref_out_hz"] == 10_000_000
        assert s["dut_name"] == "antenna-v3"
        assert desc["calibration"]["enabled"] is True
        assert desc["calibration"]["active"] is True
        assert desc["calibration"]["source"] == str(SAMPLE_CAL.resolve())
        assert desc["calibration"]["calkit_source"] == str(custom_calkit.resolve())
        assert desc["deembedding"]["port1"]["delay_s"] == pytest.approx(42e-12)
        assert desc["deembedding"]["port1"]["loss_db"] == pytest.approx(0.4)
        assert desc["deembedding"]["port2"]["delay_s"] == pytest.approx(15e-12)
        assert desc["deembedding"]["z0_ohm"] == pytest.approx(75.0)
        assert desc["markers"] == [{"id": 1, "frequency_hz": 5.8e9, "label": "ctr"}]
        assert desc["acquisition"]["running"] is False
        # Toggle calibration OFF while keeping .cal loaded
        c.request("cal_enable", {"enabled": False})

    _run_session("2", _load_global_non_explicit(), _s2)

    # Session 3: plain restart keeps .cal loaded AND remembers enabled=False, then clears cal
    def _s3(c: Client, desc: dict):
        assert desc["calibration"]["active"] is True
        assert desc["calibration"]["enabled"] is False
        assert desc["calibration"]["source"] == str(SAMPLE_CAL.resolve())
        c.request("cal_clear")

    _run_session("3", _load_global_non_explicit(), _s3)

    # Session 4: plain restart respects cal_clear even though global config.toml has a default .cal
    def _s4(_c: Client, desc: dict):
        assert desc["calibration"]["active"] is False
        assert desc["calibration"]["enabled"] is False

    _run_session("4", _load_global_non_explicit(), _s4)

    # Session 5: --fresh ignores saved session and boots cleanly from global config.toml
    fresh_cfg = _load_global_non_explicit()
    fresh_cfg.restore_state = False

    def _s5(_c: Client, desc: dict):
        assert desc["settings"]["ifbw_hz"] == 5000
        assert desc["settings"]["power_dbm"] == -10.0
        assert desc["calibration"]["enabled"] is True
        assert desc["calibration"]["source"] == str(SAMPLE_CAL.resolve())
        assert desc["deembedding"]["z0_ohm"] == pytest.approx(50.0)
        assert desc["markers"] == []
        assert desc["acquisition"]["running"] is True

    _run_session("5", fresh_cfg, _s5)

    # Session 6: explicit --preset overrides sweep while preserving saved de-embedding & markers
    preset_cfg = _load_global_non_explicit()
    preset_cfg.display.preset = "antenna-2g4"
    preset_cfg.explicit_preset = True

    def _s6(c: Client, desc: dict):
        assert desc["settings"]["start_hz"] == 2_300_000_000
        assert desc["settings"]["stop_hz"] == 2_600_000_000
        assert desc["settings"]["preset"] == "antenna-2g4"
        assert desc["deembedding"]["z0_ohm"] == pytest.approx(75.0)
        # Also test interactive unsaved cal compute persists via last.cal
        c.request("configure", {"points": 21, "excited_ports": [1]})
        for fix, mtype in (("open", "Open"), ("short", "Short"), ("load", "Load")):
            c.request("demo_fixture", {"fixture": fix})
            c.request("cal_measure", {"type": mtype, "port": 1, "sweeps": 1})
        res = c.request("cal_compute", {"type": "OSL", "ports": [1]})
        assert res["active"] is True and res["enabled"] is True

    _run_session("6", preset_cfg, _s6)
    assert session.auto_cal_path.is_file()

    # Session 7: plain restart restores the unsaved interactive OSL calibration too
    def _s7(_c: Client, desc: dict):
        assert desc["calibration"]["active"] is True
        assert desc["calibration"]["enabled"] is True
        assert desc["calibration"]["type"] == "OSL"
        assert desc["calibration"]["ports"] == [1]

    _run_session("7", _load_global_non_explicit(), _s7)


def test_progressive_scan_events(tmp_path: Path):
    ident = Identity(location="demo", serial="DEMO-PROG")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")
    cfg = AppConfig(sweep=SweepConfig(start_hz=5_600_000_000, stop_hz=6_000_000_000, points=101))
    worker = DeviceWorker(ident, app_config=cfg, factory=DemoLibreVNA, library=lib)
    hub = Hub(worker.store, lib, worker.submit, pipeline=worker.pipeline)
    svc = Service(ep, hub, worker.store).start()
    worker.start()
    try:
        client = Client(ep, actor="prog-test", writes=WRITES)
        _wait_connected(client)
        prog_events = []
        full_sweeps = 0
        for ev in client.events(("progress", "sweep"), client="viewer"):
            if ev["event"] == "progress":
                prog_events.append(ev["data"])
            elif ev["event"] == "sweep":
                full_sweeps += 1
                if full_sweeps >= 1:
                    break
        assert full_sweeps == 1
        assert len(prog_events) >= 2
        # Chunks advance left-to-right across the frequency span
        offsets = [p["offset"] for p in prog_events]
        assert offsets == sorted(offsets) and offsets[-1] > offsets[0]
        cursors = [p["cursor_hz"] for p in prog_events]
        assert all(5_600_000_000 <= c <= 6_000_000_000 for c in cursors)
        assert cursors[-1] > cursors[0]
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_touchstone_default_filename():
    fixed = datetime(2026, 12, 16, 18, 5, 22)
    sw = {"start_hz": 5_600_000_000, "stop_hz": 6_000_000_000, "points": 501}
    assert touchstone.default_filename(sw, ports=2, now=fixed) == "vna_20261216-180522_5.6G-6G_501pt.s2p"
    assert (
        touchstone.default_filename(sw, ports=2, dut_name="Patch 5.8GHz / #2", now=fixed)
        == "Patch-5.8GHz-2_20261216-180522_5.6G-6G_501pt.s2p"
    )
    sw_wide = {"start_hz": 100_000, "stop_hz": 6_000_000_000, "points": 201}
    assert (
        touchstone.default_filename(sw_wide, ports=1, dut_name="lna1", source="baseline", now=fixed)
        == "lna1_baseline_20261216-180522_100k-6G_201pt.s1p"
    )
    assert touchstone.sanitize_dut_name("  ../bad/name!  ") == "bad-name"


def test_solr_unknown_through_end_to_end_and_format3_interop(tmp_path: Path):
    """SOLR (Ferrero-Pisani Unknown Through) recovers DUT accurately with an unknown lossy/mismatched
    reciprocal through and exports a LibreVNA-GUI format-3 compatible SOLT .cal file."""

    class _UnknownThruDemoVNA(DemoLibreVNA):
        """8-term error box + completely unknown lossy, mismatched, asymmetric ~280 ps through."""

        def _generate(self, settings, *, on_progress=None, abort_check=None):
            freqs = np.linspace(settings.f_start, settings.f_stop, settings.points, dtype=np.float64)
            if self.fixture == "thru":
                tau = 280e-12
                gamma = np.exp(-1j * 2 * np.pi * freqs * tau) * np.exp(-0.34 - 0.08 * (freqs / 6e9))
                s11 = 0.16 * np.exp(1j * (0.4 - 1.1 * (freqs / 6e9)))
                s22 = 0.11 * np.exp(1j * (-0.7 + 0.9 * (freqs / 6e9)))
                s21 = gamma
                s12 = gamma.copy()  # reciprocal (S21 == S12)
            else:
                s11, s21, s12, s22 = _synthetic_dut(freqs, self.fixture)

            # Physical 8-term port error model (e22 == e22p, e11 == e11p, (e10*e32)*(e23*e01) == (e10*e01)*(e23*e32)) + crosstalk
            e00, e11, e10e01, _e22, e10e32, e30, e33, e22p, e23e32, _e11p, _e23e01, e03 = _error_box(freqs)
            e23e01 = (e10e01 * e23e32) / e10e32
            delta = s11 * s22 - s12 * s21
            denom = 1.0 - e11 * s11 - e22p * s22 + e11 * e22p * delta
            m11 = e00 + e10e01 * (s11 - e22p * delta) / denom
            m21 = e30 + e10e32 * s21 / denom
            m22 = e33 + e23e32 * (s22 - e11 * delta) / denom
            m12 = e03 + e23e01 * s12 / denom
            return RawSweep(
                frequencies_hz=np.ascontiguousarray(freqs, dtype=np.float64),
                s11=np.ascontiguousarray(m11, dtype=np.complex128),
                s21=np.ascontiguousarray(m21, dtype=np.complex128),
                s12=np.ascontiguousarray(m12, dtype=np.complex128),
                s22=np.ascontiguousarray(m22, dtype=np.complex128),
                duration_s=0.01,
                power_dbm=settings.power_dbm,
                excited_ports=settings.excited_ports,
            )

    ident = Identity(location="demo", serial="DEMO-SOLR")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")
    cfg = AppConfig(sweep=SweepConfig(start_hz=5_600_000_000, stop_hz=6_000_000_000, points=51))
    worker = DeviceWorker(
        ident, app_config=cfg,
        factory=lambda **kw: _UnknownThruDemoVNA(**kw, noise_std=0.0),
        library=lib,
    )
    hub = Hub(worker.store, lib, worker.submit, pipeline=worker.pipeline)
    svc = Service(ep, hub, worker.store).start()
    worker.start()
    try:
        client = Client(ep, actor="solr-test", writes=WRITES)
        _wait_connected(client)

        for fix, mtype, extra in [
            ("open", "Open", {"port": 1}),
            ("short", "Short", {"port": 1}),
            ("load", "Load", {"port": 1}),
            ("open", "Open", {"port": 2}),
            ("short", "Short", {"port": 2}),
            ("load", "Load", {"port": 2}),
            ("thru", "Through", {"port1": 1, "port2": 2}),
            ("isolation", "Isolation", {}),
        ]:
            client.request("demo_fixture", {"fixture": fix})
            client.request("cal_measure", {"type": mtype, "sweeps": 1, **extra})

        # Naive SOLT assumes ideal 0 ps lossless through -> badly wrong on this unknown adapter
        client.request("cal_compute", {"type": "SOLT", "ports": [1, 2]})
        client.request("demo_fixture", {"fixture": "dut"})
        sw_solt = client.request("sweep", {})
        f = np.asarray(sw_solt["frequencies_hz"], dtype=float)
        t11, t21, t12, t22 = _synthetic_dut(f, "dut")
        assert np.max(np.abs(as_complex(sw_solt["s21"]) - t21)) > 0.4

        # SOLR solves the unknown reciprocal through automatically with zero user hint!
        cal_res = client.request("cal_compute", {"type": "SOLR", "ports": [1, 2], "setup": "unknown adapter"})
        assert cal_res["enabled"] is True and cal_res["active"] is True
        assert cal_res["type"] == "SOLR"
        assert cal_res["params"]["method"] == "SOLR"
        thrus = cal_res["info"]["solr"]["throughs"]
        assert len(thrus) == 1
        assert abs(thrus[0]["estimated_delay_ps"] - 280.0) < 2.0
        assert -4.5 < thrus[0]["s21_min_db"] <= thrus[0]["s21_max_db"] < -3.0

        sw_solr = client.request("sweep", {})
        assert sw_solr["cal_interpolation"] == "exact"
        assert np.max(np.abs(as_complex(sw_solr["s11"]) - t11)) < 1e-7
        assert np.max(np.abs(as_complex(sw_solr["s21"]) - t21)) < 1e-7
        assert np.max(np.abs(as_complex(sw_solr["s12"]) - t12)) < 1e-7
        assert np.max(np.abs(as_complex(sw_solr["s22"]) - t22)) < 1e-7

        # Save to .cal -> format-3 LibreVNA-GUI compatible "SOLT" with synthesized Touchstone Through
        saved = client.request("cal_save", {"name": "demo_solr", "replace": True})
        saved_text = Path(saved["saved"]).read_text(encoding="utf-8")
        cal_json = json.loads(saved_text)
        assert cal_json["format"] == 3
        assert cal_json["type"] == "SOLT"
        assert any(
            st.get("type") == "Through"
            and "SOLR Unknown Through" in st.get("params", {}).get("name", "")
            and "touchstone" in st.get("params", {})
            for st in cal_json["calkit"].get("standards", [])
        )
        setup_meta, params_meta = extract_cal_metadata(cal_json)
        assert setup_meta == "unknown adapter"
        assert params_meta["method"] == "SOLR"
        assert abs(params_meta["solr"]["throughs"][0]["estimated_delay_ps"] - 280.0) < 2.0

        # Reload in a fresh NativeCalibration and via daemon cal_load -> identical exact correction!
        fresh = NativeCalibration()
        fresh_info = fresh.from_json(saved_text)
        assert fresh_info["active"] is True and fresh_info["type"] == "SOLT"

        client.request("cal_clear")
        loaded = client.request("cal_load", {"path": saved["saved"], "adopt_sweep": False})
        assert loaded["active"] is True and loaded["params"]["method"] == "SOLR"
        sw_reloaded = client.request("sweep", {})
        assert np.max(np.abs(as_complex(sw_reloaded["s11"]) - t11)) < 1e-7
        assert np.max(np.abs(as_complex(sw_reloaded["s21"]) - t21)) < 1e-7
        assert np.max(np.abs(as_complex(sw_reloaded["s12"]) - t12)) < 1e-7
        assert np.max(np.abs(as_complex(sw_reloaded["s22"]) - t22)) < 1e-7

        # Optional delay hint + flip_phase=True flips transmission phase by 180° while leaving S11/S22 invariant
        client.request("cal_compute", {"type": "SOLR", "ports": [1, 2], "thru_delay": "280ps", "flip_phase": True})
        sw_flip = client.request("sweep", {})
        assert np.max(np.abs(as_complex(sw_flip["s11"]) - t11)) < 1e-7
        assert np.max(np.abs(as_complex(sw_flip["s22"]) - t22)) < 1e-7
        assert np.max(np.abs(as_complex(sw_flip["s21"]) + t21)) < 1e-7
        assert np.max(np.abs(as_complex(sw_flip["s12"]) + t12)) < 1e-7

        # CLI argument parser supports SOLR options cleanly
        ns = build_parser().parse_args(["cal", "compute", "SOLR", "--thru-delay", "280ps", "--flip-phase"])
        assert ns.type == "SOLR" and ns.thru_delay == "280ps" and ns.flip_phase is True
    finally:
        worker.stop()
        worker.join()
        svc.close()
