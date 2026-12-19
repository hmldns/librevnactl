"""Headless Textual Pilot tests for TUI keys, tinysactl UnitInput tiles, and Calibration Wizard."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time

from librevnactl import render
from librevnactl.config import AppConfig, SweepConfig, load_config
from librevnactl.control import WRITES
from librevnactl.demo import DemoLibreVNA, make_demo_pair
from librevnactl.hub import Hub
from librevnactl.identity import Identity
from librevnactl.ipc import Client, Endpoint, Service
from librevnactl.library import Library, embed_cal_metadata, extract_cal_metadata
from librevnactl.session import SessionStore
from librevnactl.tui import CalibrationScreen, HelpScreen, LibreVNAApp, MarkerScreen, PresetScreen, ValueScreen, parse_points
from librevnactl.worker import DeviceWorker

SAMPLE_CAL = Path(__file__).resolve().parent / "fixtures" / "sample_solt_5_60G-6_00G_501pt.cal"


def test_tui_pilot_keys_unit_tiles_and_cal_wizard(tmp_path: Path):
    ident = Identity(location="demo", serial="DEMO-TUI")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")
    lib.calibrations_dir.mkdir(parents=True, exist_ok=True)
    (lib.calibrations_dir / SAMPLE_CAL.name).write_text(SAMPLE_CAL.read_text(encoding="utf-8"), encoding="utf-8")
    cfg = AppConfig(sweep=SweepConfig(start_hz=5_600_000_000, stop_hz=6_000_000_000, points=51))
    worker = DeviceWorker(ident, app_config=cfg, factory=DemoLibreVNA, library=lib)
    hub = Hub(worker.store, lib, worker.submit, pipeline=worker.pipeline)
    svc = Service(ep, hub, worker.store).start()
    worker.start()

    client = Client(ep, actor="tui-test", writes=WRITES)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if client.request("describe")["connection"]["state"] == "connected":
            break
        time.sleep(0.05)

    async def _run():
        app = LibreVNAApp(client, app_config=cfg, demo=True, owns_service=False, save_dir=tmp_path / "caps")
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.4)
            assert app.sweep is not None
            assert app.scan_hz is not None

            # Chart toggles (1=Smith, 0=default)
            await pilot.press("1")
            assert "smith" in app.charts
            await pilot.press("0")
            assert tuple(app.charts) == ("s11_db", "s21_db")

            # tinysactl UnitInput keypad: press 'f' (center), type '5.8', press 'G' -> submits immediately!
            await pilot.press("f")
            assert isinstance(app.screen, ValueScreen)
            inp = app.screen.query_one("#value")
            inp.value = "5.8"
            await pilot.press("G")
            await pilot.pause(0.25)
            assert not isinstance(app.screen, ValueScreen)
            desc = client.request("describe")
            assert (desc["settings"]["start_hz"] + desc["settings"]["stop_hz"]) // 2 == 5_800_000_000

            # Per-chart Auto-Fit ('F'), Fit & Lock ('A'), Reset ('V'), Ref ('[', ']')
            assert app.auto_fit is True
            await pilot.press("A")
            assert app.auto_fit is False
            assert "s11_db" in app.chart_ranges and "s21_db" in app.chart_ranges
            await pilot.press("F")
            assert app.auto_fit is True
            await pilot.press("V")
            assert app.auto_fit is False and not app.chart_ranges

            old_ref = app.ref_db
            await pilot.press("]")
            assert app.ref_db == old_ref + 10.0

            # Help modal
            await pilot.press("?")
            assert isinstance(app.screen, HelpScreen)
            await pilot.press("escape")

            # Tabbed Keyboard-Only Calibration Manager ('K'): defaults to '1 Load' tab!
            await pilot.press("K")
            await pilot.pause(0.25)
            assert isinstance(app.screen, CalibrationScreen)
            assert app.screen.active_tab == "load"
            assert len(app.screen.cal_files) >= 1
            box = app.screen.query_one("#cal-box")
            for btn in app.screen.query("#cal-tabs Button, #cal-global-row Button, #pane-load Button"):
                assert btn.region.right <= box.content_region.right, f"{btn.id} overflows #cal-box"

            # Toggle adopt ('a'), then load highlighted .cal via keyboard ('l')
            await pilot.press("a")
            assert app.screen.adopt_sweep is False
            await pilot.press("a")
            assert app.screen.adopt_sweep is True
            await pilot.press("l")
            await pilot.pause(0.35)
            cal_info = client.request("cal_info")
            assert cal_info["active"] is True and cal_info["enabled"] is True

            # Global hotkey 't' toggles calibration OFF then ON
            await pilot.press("t")
            await pilot.pause(0.2)
            assert client.request("cal_info")["enabled"] is False
            await pilot.press("t")
            await pilot.pause(0.2)
            assert client.request("cal_info")["enabled"] is True

            # Switch to '2 LibreCAL' tab via '2', verify button fit
            await pilot.press("2")
            assert app.screen.active_tab == "librecal"
            for btn in app.screen.query("#pane-librecal Button"):
                assert btn.region.right <= box.content_region.right, f"{btn.id} overflows #cal-box"

            # Switch to '3 Manual' tab via '3', clear ('x'), measure Open P1 via 'm' (auto-advances!)
            await pilot.press("3")
            assert app.screen.active_tab == "calibrate"
            await pilot.press("x")
            await pilot.pause(0.2)
            await pilot.press("m")
            await pilot.pause(0.45)
            cal_info = client.request("cal_info")
            assert len(cal_info["info"]["measurements"]) == 1
            assert cal_info["info"]["measurements"][0]["type"] == "Open"

            # Measure clean OSL + Through standards and compute SOLR (Unknown Through) via 'U' hotkey!
            for fix, mtype, extra in [
                ("open", "Open", {"port": 1}),
                ("short", "Short", {"port": 1}),
                ("load", "Load", {"port": 1}),
                ("open", "Open", {"port": 2}),
                ("short", "Short", {"port": 2}),
                ("load", "Load", {"port": 2}),
                ("thru", "Through", {"port1": 1, "port2": 2}),
            ]:
                client.request("demo_fixture", {"fixture": fix})
                client.request("cal_measure", {"type": mtype, "sweeps": 1, **extra})
            client.request("demo_fixture", {"fixture": "dut"})
            await pilot.press("U")
            await pilot.pause(0.45)
            cal_info = client.request("cal_info")
            assert cal_info["active"] is True and cal_info["type"] == "SOLR"
            assert "SOLR active" in str(app.screen.query_one("#cal-msg").render())

            # Switch to '4 Save & Kit' tab via '4', verify button fit, then Tab wraps back to 'load'
            await pilot.press("4")
            assert app.screen.active_tab == "save"
            for btn in app.screen.query("#pane-save Button"):
                assert btn.region.right <= box.content_region.right, f"{btn.id} overflows #cal-box"
            await pilot.press("tab")
            assert app.screen.active_tab == "load"
            await pilot.press("escape")

            # Export .s2p without DUT name ('e') -> vna_<datetime>_<f0>-<f1>_<pts>pt.s2p
            await pilot.press("e")
            unnamed = list((tmp_path / "caps").glob("vna_*_5.6G-6G_501pt.s2p"))
            assert len(unnamed) == 1

            # Set DUT name via 'N', then export .s2p ('e') -> <dut>_<datetime>_5.6G-6G_501pt.s2p
            await pilot.press("N")
            assert isinstance(app.screen, ValueScreen)
            app.screen.query_one("#value").value = "Patch 5.8G #1"
            await pilot.press("enter")
            await pilot.pause(0.25)
            assert not isinstance(app.screen, ValueScreen)
            assert client.request("describe")["settings"]["dut_name"] == "Patch 5.8G #1"
            await pilot.press("e")
            named = list((tmp_path / "caps").glob("Patch-5.8G-1_*_5.6G-6G_501pt.s2p"))
            assert len(named) == 1
            assert "! DUT: Patch 5.8G #1" in named[0].read_text(encoding="utf-8")

    try:
        asyncio.run(_run())
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_tui_session_persistence_restores_all_display_settings(tmp_path: Path):
    ident = Identity(location="demo", serial="DEMO-TUI-PERSIST")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")
    session = SessionStore(tmp_path / "session.json", enabled=True)
    cfg = AppConfig(sweep=SweepConfig(start_hz=5_600_000_000, stop_hz=6_000_000_000, points=51))
    worker = DeviceWorker(ident, app_config=cfg, factory=DemoLibreVNA, library=lib, session=session)
    hub = Hub(worker.store, lib, worker.submit, pipeline=worker.pipeline, session=session)
    svc = Service(ep, hub, worker.store).start()
    worker.start()

    client = Client(ep, actor="tui-persist", writes=WRITES)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if client.request("describe")["connection"]["state"] == "connected":
            break
        time.sleep(0.05)

    async def _run():
        # Run 1: customize charts, fit & lock per-chart ranges, shift ref, enable peak-hold, place marker
        app1 = LibreVNAApp(client, app_config=cfg, session=session, demo=True, save_dir=tmp_path / "caps")
        async with app1.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.35)
            await pilot.press("1")  # add Smith
            await pilot.press("3")  # add SWR
            await pilot.press("A")  # fit & lock per-chart ranges
            await pilot.press("]")  # shift ref +10 dB
            await pilot.press("H")  # enable peak-hold
            await pilot.press("m")  # jump marker to best S11
            saved_charts = list(app1.charts)
            saved_ranges = dict(app1.chart_ranges)
            saved_ref = app1.ref_db
            saved_marker_idx = app1.marker_index
            assert saved_charts == ["s11_db", "s21_db", "smith", "swr"]
            assert app1.auto_fit is False
            assert app1.hold_enabled is True
            assert saved_marker_idx is not None

        # Run 2: plain restart restores ALL display settings identically
        app2 = LibreVNAApp(client, app_config=cfg, session=session, demo=True, save_dir=tmp_path / "caps")
        async with app2.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.35)
            assert app2.charts == saved_charts
            assert app2.auto_fit is False
            assert app2.chart_ranges == saved_ranges
            assert app2.ref_db == saved_ref
            assert app2.hold_enabled is True
            assert app2.marker_index == saved_marker_idx

        # Run 3: --fresh (restore_state=False) starts from config defaults
        fresh_cfg = AppConfig(
            restore_state=False,
            sweep=SweepConfig(start_hz=5_600_000_000, stop_hz=6_000_000_000, points=51),
        )
        app3 = LibreVNAApp(client, app_config=fresh_cfg, session=session, demo=True, save_dir=tmp_path / "caps")
        async with app3.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.2)
            assert app3.charts == ["s11_db", "s21_db"]
            assert app3.auto_fit is True
            assert app3.hold_enabled is False

    try:
        asyncio.run(_run())
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_render_xy_chart_bottom_caret_cursor():
    import numpy as np

    f = np.linspace(5.6e9, 6.0e9, 101)
    y = -15.0 + 5.0 * np.sin(np.linspace(0, 4, 101))
    rows = render.render_xy_chart(
        80, 12, "S11", [(f, y, "live")], (5.6e9, 6.0e9), (-30.0, 0.0),
        marker_x=5.7e9, scan_x=5.9e9,
    )
    # Penultimate row is the bottom axis baseline with ▲ carets; last row has clean frequency labels
    axis_text = "".join(seg.text for seg in rows[-2])
    label_text = "".join(seg.text for seg in rows[-1])
    assert axis_text.count("▲") == 2
    assert "5.6" in label_text and "6.0" in label_text and "▲" not in label_text
    # Vertical scan line is disabled by default (caret slides on axis only)
    rows_no_line = render.render_xy_chart(
        80, 12, "S11", [(f, y, "live")], (5.6e9, 6.0e9), (-30.0, 0.0), scan_x=5.9e9,
    )
    rows_with_line = render.render_xy_chart(
        80, 12, "S11", [(f, y, "live")], (5.6e9, 6.0e9), (-30.0, 0.0), scan_x=5.9e9, show_scan_line=True,
    )
    assert rows_no_line[-2] == rows_with_line[-2]  # axis caret identical
    assert rows_no_line[1:-2] != rows_with_line[1:-2]  # plot omits vertical scan line unless enabled


def test_tui_preset_save_to_global_config_and_restore(tmp_path: Path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("# user comment stays intact\npersist_state = true\n\n[web]\nport = 8794\n", encoding="utf-8")

    ident = Identity(location="demo", serial="DEMO-PRESET")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits", config_file=cfg_file)
    cfg = AppConfig(sweep=SweepConfig(start_hz=5_600_000_000, stop_hz=6_000_000_000, points=101, ifbw_hz=2000))
    worker = DeviceWorker(ident, app_config=cfg, factory=DemoLibreVNA, library=lib)
    hub = Hub(worker.store, lib, worker.submit, pipeline=worker.pipeline)
    svc = Service(ep, hub, worker.store).start()
    worker.start()

    client = Client(ep, actor="tui-preset", writes=WRITES)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if client.request("describe")["connection"]["state"] == "connected":
            break
        time.sleep(0.05)

    async def _run():
        app = LibreVNAApp(client, app_config=cfg, demo=True, save_dir=tmp_path / "caps")
        async with app.run_test(size=(100, 34)) as pilot:
            await pilot.pause(0.35)
            # Customize charts (add Smith) and load sample cal
            await pilot.press("1")
            assert "smith" in app.charts
            client.request("cal_load", {"path": str(SAMPLE_CAL), "adopt_sweep": False})
            client.request("deembed_set", {"z0_ohm": 75.0})
            await pilot.pause(0.2)

            # Open PresetScreen ('P'), check button bounds, save current as 'bench-5g8' ('s')
            await pilot.press("P")
            await pilot.pause(0.25)
            assert isinstance(app.screen, PresetScreen)
            pbox = app.screen.query_one("#preset-box")
            for btn in app.screen.query("#preset-btns Button"):
                assert btn.region.right <= pbox.content_region.right, f"{btn.id} overflows #preset-box"

            await pilot.press("s")
            assert isinstance(app.screen, ValueScreen)
            app.screen.query_one("#value").value = "bench-5g8"
            await pilot.press("enter")
            await pilot.pause(0.3)
            assert isinstance(app.screen, PresetScreen)
            await pilot.press("escape")

            # Verify saved into config.toml with user comment intact & load_config parses cleanly!
            text = cfg_file.read_text(encoding="utf-8")
            assert "# user comment stays intact" in text
            assert "[presets.bench-5g8]" in text
            parsed_cfg = load_config(cfg_file)
            assert parsed_cfg.web_port == 8794

            # Change sweep, charts, and deembed, then re-apply 'bench-5g8' from PresetScreen!
            client.request("configure", {"start": "1G", "stop": "2G", "points": 51})
            client.request("deembed_set", {"z0_ohm": 50.0})
            await pilot.press("0")
            assert "smith" not in app.charts

            await pilot.press("P")
            await pilot.pause(0.25)
            assert isinstance(app.screen, PresetScreen)
            assert app.screen.presets[0]["name"] == "bench-5g8"
            await pilot.press("enter")
            await pilot.pause(0.3)

            desc = client.request("describe")
            assert desc["settings"]["start_hz"] == 5_600_000_000
            assert desc["settings"]["stop_hz"] == 6_000_000_000
            assert desc["settings"]["points"] == 101
            assert desc["settings"]["ifbw_hz"] == 2000
            assert desc["deembedding"]["z0_ohm"] == 75.0
            assert desc["calibration"]["active"] is True
            assert "smith" in app.charts

            # Delete user preset via 'd' inside PresetScreen
            await pilot.press("P")
            await pilot.pause(0.25)
            await pilot.press("d")
            await pilot.pause(0.25)
            await pilot.press("escape")
            assert "[presets.bench-5g8]" not in cfg_file.read_text(encoding="utf-8")
            assert "# user comment stays intact" in cfg_file.read_text(encoding="utf-8")

    try:
        asyncio.run(_run())
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_render_multi_marker_values_on_xy_and_smith():
    import numpy as np

    f = np.linspace(5.6e9, 6.0e9, 101)
    y = -15.0 + 5.0 * np.sin(np.linspace(0, 4, 101))
    rows = render.render_xy_chart(
        80, 12, "S11", [(f, y, "live")], (5.6e9, 6.0e9), (-30.0, 0.0),
        markers=[
            {"id": 1, "x": 5.7e9, "label": "M1", "value": "-18.4dB"},
            {"id": 2, "x": 5.9e9, "label": "M2", "value": "-9.1dB"},
        ],
    )
    plot_rows = ["".join(seg.text for seg in r) for r in rows[1:-2]]
    plot_text = "\n".join(plot_rows)
    axis_text = "".join(seg.text for seg in rows[-2])
    assert "M1 -18.4dB" in plot_text
    assert "M2 -9.1dB" in plot_text
    assert axis_text.count("▲") == 2
    caret_cols = [i for i, ch in enumerate(axis_text) if ch == "▲"]
    for c in caret_cols:
        assert any(row[c] == "┆" for row in plot_rows), f"expected centered ┆ aligned with ▲ at col {c}"

    gamma = 0.4 * np.exp(1j * np.linspace(-2, 2, 101))
    smith_rows = render.render_smith_chart(
        40, 16, gamma,
        markers=[{"id": 1, "idx": 20, "label": "M1"}, {"id": 2, "idx": 80, "label": "M2"}],
    )
    smith_text = "\n".join("".join(seg.text for seg in r) for r in smith_rows)
    assert smith_text.count("●") == 2 and "M1" not in smith_text and "M2" not in smith_text


def test_tui_synced_markers_setup_shift_hotkeys_and_smith_panel(tmp_path: Path):
    ident = Identity(location="demo", serial="DEMO-MKR")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")
    cfg = AppConfig(sweep=SweepConfig(start_hz=5_600_000_000, stop_hz=6_000_000_000, points=101))
    worker = DeviceWorker(ident, app_config=cfg, factory=DemoLibreVNA, library=lib)
    hub = Hub(worker.store, lib, worker.submit, pipeline=worker.pipeline)
    svc = Service(ep, hub, worker.store).start()
    worker.start()

    client = Client(ep, actor="tui-mkr", writes=WRITES)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if client.request("describe")["connection"]["state"] == "connected":
            break
        time.sleep(0.05)

    async def _run():
        app = LibreVNAApp(client, app_config=cfg, demo=True, save_dir=tmp_path / "caps")
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.35)
            assert app.sweep is not None

            # External client (Web UI / CLI) places M1 -> TUI syncs automatically
            # Even if a frequency sits between discrete sweep points (5.752G on a 4MHz step grid),
            # exact interpolation reports 5.7520 GHz instead of snapping to the nearest grid point!
            client.request("markers", {"markers": [{"id": 1, "frequency_hz": 5_752_000_000.0, "label": "M1"}]})
            await pilot.pause(0.25)
            assert [m["id"] for m in app.markers] == [1]
            ev = app._evaluated_markers()
            assert len(ev) == 1 and ev[0][1]["frequency_hz"] == 5_752_000_000.0

            # Turn Smith ON ('1') -> markers panel appears under Smith diagram
            await pilot.press("1")
            await pilot.pause(0.15)
            assert str(app.query_one("#markers-panel").styles.display) == "block"
            assert str(app.query_one("#markers-strip").styles.display) == "none"

            # Turn Smith OFF ('1') -> markers panel hides (no empty Smith column)
            await pilot.press("1")
            await pilot.pause(0.15)
            assert str(app.query_one("#markers-panel").styles.display) == "none"
            assert str(app.query_one("#smith-col").styles.display) == "none"

            # Universal Shift+2 ('@') hotkey sets M2 frequency directly via UnitInput ('5.9' + 'G')
            await pilot.press("@")
            assert isinstance(app.screen, ValueScreen)
            app.screen.query_one("#value").value = "5.9"
            await pilot.press("G")
            await pilot.pause(0.3)
            assert not isinstance(app.screen, ValueScreen)
            remote = client.request("describe")["markers"]
            assert [m["id"] for m in remote] == [1, 2]
            assert remote[1]["frequency_hz"] == 5_900_000_000.0
            # With Smith OFF and 2 markers, compact multi-marker strip shows
            assert str(app.query_one("#markers-strip").styles.display) == "block"

            # Open Marker Setup ('M'), verify button fit, jump M3 to best S11 ('3', 'm'), delete M3 ('d'), clear all ('X')
            await pilot.press("M")
            await pilot.pause(0.2)
            assert isinstance(app.screen, MarkerScreen)
            mbox = app.screen.query_one("#mkr-box")
            for btn in app.screen.query("#mkr-btns Button, #mkr-global-row Button"):
                assert btn.region.right <= mbox.content_region.right, f"{btn.id} overflows #mkr-box"

            await pilot.press("3")
            await pilot.press("m")
            await pilot.pause(0.25)
            assert [m["id"] for m in client.request("describe")["markers"]] == [1, 2, 3]

            await pilot.press("d")
            await pilot.pause(0.25)
            assert [m["id"] for m in client.request("describe")["markers"]] == [1, 2]

            await pilot.press("X")
            await pilot.pause(0.25)
            assert client.request("describe")["markers"] == []
            await pilot.press("escape")
            await pilot.pause(0.15)

            # With Smith ON and no markers, markers panel stays hidden
            await pilot.press("1")
            await pilot.pause(0.15)
            assert str(app.query_one("#markers-panel").styles.display) == "none"

    try:
        asyncio.run(_run())
    finally:
        worker.stop()
        worker.join()
        svc.close()


def test_tui_pilot_librecal_auto_calibration_and_setup_name(tmp_path: Path):
    vna_factory, cal_factory, cal_list_fn, _ = make_demo_pair(port_wiring={1: 1, 2: 2}, noise_std=0.0)
    ident = Identity(location="demo", serial="DEMO-TUI-LC")
    ep = Endpoint(ident, tmp_path)
    lib = Library(tmp_path / "presets", tmp_path / "cals", tmp_path / "calkits")
    cfg = AppConfig(sweep=SweepConfig(start_hz=1_000_000_000, stop_hz=6_000_000_000, points=31))
    worker = DeviceWorker(
        ident, app_config=cfg, factory=vna_factory,
        librecal_factory=cal_factory, library=lib,
    )
    hub = Hub(
        worker.store, lib, worker.submit,
        pipeline=worker.pipeline,
        librecal_factory=cal_factory, librecal_list_fn=cal_list_fn,
    )
    svc = Service(ep, hub, worker.store).start()
    worker.start()

    client = Client(ep, actor="tui-lc", writes=WRITES)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if client.request("describe")["connection"]["state"] == "connected":
            break
        time.sleep(0.05)

    # Pre-load a prior bare-ports calibration so we verify Tab 2 (New Cal) never mutates the loaded cal!
    lib.calibrations_dir.mkdir(parents=True, exist_ok=True)
    prior_cal = lib.calibrations_dir / "prior_bare_5_6G-6G.cal"
    prior_cal.write_text(embed_cal_metadata(SAMPLE_CAL.read_text(encoding="utf-8"), setup="bare ports"), encoding="utf-8")
    client.request("cal_load", {"path": str(prior_cal), "adopt_sweep": False})
    assert client.request("cal_info")["setup"] == "bare ports"
    assert parse_points("501") == 501
    assert parse_points("2k") == 2000

    async def _run():
        app = LibreVNAApp(client, app_config=cfg, demo=True, save_dir=tmp_path / "caps")
        async with app.run_test(size=(96, 30)) as pilot:
            await pilot.pause(0.35)
            await pilot.press("K")
            await pilot.pause(0.25)
            assert isinstance(app.screen, CalibrationScreen)

            # Verify FIXED modal geometry plus horizontal & vertical fit across all 4 tabs on a compact 96x30 terminal
            box = app.screen.query_one("#cal-box")
            box_regions = set()
            for tab_key, pane_sel, list_id in (
                ("1", "#pane-load Button", "#cal-load-list"),
                ("2", "#pane-librecal Button", "#cal-lc-opts"),
                ("3", "#pane-calibrate Button", "#cal-steps"),
                ("4", "#pane-save Button", "#cal-kit-list"),
            ):
                await pilot.press(tab_key)
                await pilot.pause(0.1)
                box_regions.add(box.region)
                ol = app.screen.query_one(list_id)
                assert ol.region.height >= 4, f"{list_id} too short on tab {tab_key}"
                assert ol.region.bottom <= box.content_region.bottom, f"{list_id} clipped bottom on tab {tab_key}"
                for btn in app.screen.query(f"#cal-tabs Button, #cal-global-row Button, {pane_sel}"):
                    assert btn.region.right <= box.content_region.right, f"{btn.id} overflows right on tab {tab_key}"
                    assert btn.region.bottom <= box.content_region.bottom, f"{btn.id} clipped bottom on tab {tab_key}"
                for w_id in ("#cal-keys", "#cal-msg"):
                    w = app.screen.query_one(w_id)
                    assert w.region.bottom <= box.content_region.bottom, f"{w_id} clipped bottom on tab {tab_key}"
            assert len(box_regions) == 1, f"#cal-box geometry jumped across tabs: {box_regions}"

            # Verify literal hotkey brackets are NOT eaten by Rich markup & progress widget exists
            assert app.screen.query_one("#btn-lc-run").label.plain == "[g] Auto-Cal"
            assert app.screen.query_one("#btn-solr").label.plain == "[U] SOLR"
            assert app.screen.query_one("#btn-close").label.plain == "[q] Close"
            assert app.screen.query_one("#cal-lc-progress") is not None

            # Verify settings table & run button lock while busy
            app.screen.busy = True
            app.screen._sync_busy_ui()
            assert app.screen.query_one("#cal-lc-opts").disabled is True
            assert app.screen.query_one("#btn-lc-run").disabled is True
            app.screen.busy = False
            app.screen._sync_busy_ui()
            assert app.screen.query_one("#cal-lc-opts").disabled is False
            assert app.screen.query_one("#btn-lc-run").disabled is False

            # Switch to Tab 2: LibreCAL
            await pilot.press("2")
            await pilot.pause(0.15)
            assert app.screen.active_tab == "librecal"
            assert app.screen.lc_status.get("connected") is True
            assert "[e]" in app.screen.query_one("#cal-lc-opts").get_option_at_index(0).prompt.plain
            # New cal grid initializes from main UI sweep (1G-6G, 31 pts), NOT the loaded 501-pt cal
            assert app.screen.lc_start_hz == 1_000_000_000
            assert app.screen.lc_stop_hz == 6_000_000_000
            assert app.screen.lc_points == 31

            # Set NEW calibration setup name via 'e' on Tab 2 -> must NOT change loaded bare-ports cal!
            await pilot.press("e")
            assert isinstance(app.screen, ValueScreen)
            app.screen.query_one("#value").value = "bench blue coax"
            await pilot.press("enter")
            await pilot.pause(0.2)
            assert isinstance(app.screen, CalibrationScreen)
            assert app.screen.lc_setup == "bench blue coax"
            assert client.request("cal_info")["setup"] == "bare ports"

            # Edit new cal points right inside Tab 2 -> 41 pts
            app.screen.lc_points = 41
            app.screen._refresh_view()

            # Auto-detect ports via 'D'
            await pilot.press("D")
            await pilot.pause(0.5)
            assert app.screen.lc_port1 == 1 and app.screen.lc_port2 == 2

            # Run full automated LibreCAL calibration via 'g' (with 1x sweeps for test speed)
            app.screen.lc_sweeps = 1
            await pilot.press("g")
            for _ in range(30):
                await pilot.pause(0.2)
                if not app.screen.busy:
                    break
            assert not app.screen.busy
            cinfo = client.request("cal_info")
            assert cinfo["active"] is True and cinfo["enabled"] is True
            assert cinfo["type"] == "SOLT"
            assert cinfo["setup"] == "bench blue coax"
            assert cinfo["info"]["points"] == 41
            assert cinfo["source"] is not None
            saved_path = Path(cinfo["source"])
            assert saved_path.name.startswith("bench_blue_coax_SOLT_12_")
            assert any(c["setup"] == "bench blue coax" for c in app.screen.cal_files)

            # Switch to Tab 4 (Save & Kit) and rename current loaded calibration setup via 'e' -> saves metadata at once!
            await pilot.press("4")
            await pilot.pause(0.15)
            assert app.screen.active_tab == "save"
            await pilot.press("e")
            assert isinstance(app.screen, ValueScreen)
            app.screen.query_one("#value").value = "bench coax v2"
            await pilot.press("enter")
            await pilot.pause(0.3)
            assert isinstance(app.screen, CalibrationScreen)
            assert client.request("cal_info")["setup"] == "bench coax v2"
            raw_saved = json.loads(saved_path.read_text(encoding="utf-8"))
            assert extract_cal_metadata(raw_saved)[0] == "bench coax v2"
            assert "bench blue coax" not in raw_saved["calkit"]["Description"]

            await pilot.press("escape")

    try:
        asyncio.run(_run())
    finally:
        worker.stop()
        worker.join()
        svc.close()
