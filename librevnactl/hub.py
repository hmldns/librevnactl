"""Single entry point for CLI, TUI and Web clients: locks, attribution, shared state."""
from __future__ import annotations

from concurrent.futures import Future
import os
from pathlib import Path

import numpy as np

from . import mathlib
from .control import MAX_MEMORIES, OPERATIONS, describe_change, sweep_snapshot, validate_request
from .errors import ControlError, control_error
from .librecal import LibreCAL, list_librecal_devices, probe_librecal_status
from .library import default_cal_filename
from .protocol import utc_now

QUIET = frozenset({"lock", "unlock", "take"})


class Hub:
    def __init__(
        self,
        store,
        library,
        device_submit,
        *,
        pipeline=None,
        session=None,
        extra: dict | None = None,
        librecal_factory=LibreCAL,
        librecal_list_fn=list_librecal_devices,
    ):
        self.store = store
        self.library = library
        self.device_submit = device_submit
        self.pipeline = pipeline
        self.session = session
        self.extra = extra or {}
        self.librecal_factory = librecal_factory
        self.librecal_list_fn = librecal_list_fn

    def submit(
        self,
        operation: str,
        params: dict | None = None,
        *,
        actor: str = "unknown",
        lock: str | None = None,
        timeout: float = 30.0,
    ) -> Future:
        params = params or {}
        future: Future = Future()
        try:
            validate_request(operation, params)
            spec = OPERATIONS[operation]
            if spec.control and operation not in ("lock", "unlock", "take"):
                self.store.check_control(lock)
            if spec.local or (operation == "configure" and set(params.keys()) == {"dut_name"}):
                future.set_running_or_notify_cancel()
                future.set_result(self._local(operation, params, actor, lock))
                if spec.control and operation not in QUIET:
                    self.store.record(actor, operation, describe_change(operation, params))
                return future
        except Exception as exc:
            if not future.done():
                if future.running() or future.set_running_or_notify_cancel():
                    future.set_exception(control_error(exc))
            return future

        queued = self.device_submit(operation, params, timeout)
        if spec.control:
            def _attribute(done: Future) -> None:
                if not done.cancelled() and done.exception() is None:
                    self.store.record(actor, operation, describe_change(operation, params))
            queued.add_done_callback(_attribute)
        return queued

    def request(self, operation: str, params: dict | None = None, **kwargs) -> dict:
        timeout = kwargs.get("timeout", 30.0)
        return self.submit(operation, params, **kwargs).result(timeout=timeout + 5.0)

    def _local(self, operation: str, params: dict, actor: str, lock: str | None) -> dict:
        store = self.store
        if operation == "configure" and set(params.keys()) == {"dut_name"}:
            store.update_settings({"dut_name": params["dut_name"].strip()})
            if self.session is not None and self.session.enabled:
                self.session.save_sections(sweep=sweep_snapshot(store.settings))
            return store.report()

        if operation == "describe":
            return {**store.report(), "service": {"pid": os.getpid(), **self.extra}}

        if operation == "latest":
            data = store.raw_sweep if params.get("raw") else store.sweep
            if data is None:
                raise ControlError("no_data", "no sweep yet; start acquisition or run `sweep`")
            return data

        if operation == "acquire":
            store.set_acquiring(params["running"])
            if self.session is not None and self.session.enabled:
                self.session.save_sections(acquiring=bool(params["running"]))
            return store.report()["acquisition"]

        if operation == "cal_info":
            return store.report()["calibration"]

        if operation == "cal_setup":
            setup = params["setup"].strip()
            save_file = bool(params.get("save_file", True))
            saved_path: str | None = None
            if self.pipeline is not None:
                prev_setup = self.pipeline.cal_setup
                self.pipeline.rename_cal_setup(setup)
                cal_info = self.pipeline.cal.info()
                if save_file and cal_info.get("active"):
                    cal_json = self.pipeline.export_cal_json(indent=1, prev_setup=prev_setup)
                    src = self.pipeline.cal_source
                    if src and Path(src).is_file():
                        dest = self.library.save_cal_json(src, cal_json, replace=True)
                        saved_path = str(dest)
                    elif setup:
                        s = store.settings
                        fname = default_cal_filename(
                            cal_info.get("type") or "SOLT",
                            cal_info.get("ports") or s.get("excited_ports") or [1, 2],
                            cal_info.get("start_hz") if cal_info.get("start_hz") is not None else s.get("start_hz", 0),
                            cal_info.get("stop_hz") if cal_info.get("stop_hz") is not None else s.get("stop_hz", 0),
                            cal_info.get("points") or s.get("points", 501),
                            setup_name=setup,
                        )
                        dest = self.library.save_cal_json(fname, cal_json, replace=True)
                        self.pipeline.cal_source = str(dest)
                        saved_path = str(dest)
                store.update_calibration(self.pipeline.cal_state())
                if self.session is not None and self.session.enabled:
                    cal_file = self.pipeline.cal_source
                    if cal_info.get("active") and not (cal_file and Path(cal_file).is_file()):
                        auto = self.session.save_auto_cal(self.pipeline.export_cal_json(indent=1, prev_setup=prev_setup))
                        if auto is not None:
                            cal_file = str(auto)
                    cal_snap = {
                        "enabled": bool(self.pipeline.cal_enabled),
                        "file": cal_file,
                        "calkit": self.pipeline.calkit_source,
                        "setup": self.pipeline.cal_setup,
                        "params": self.pipeline.cal_params,
                    }
                    self.session.save_sections(calibration=cal_snap)
            else:
                store.update_calibration({"setup": setup})
            res = dict(store.report()["calibration"])
            if saved_path:
                res["saved"] = saved_path
            return res

        if operation == "cal_list":
            return {"calibrations": self.library.calibrations()}

        if operation == "cal_delete":
            self.library.delete_calibration(params["name"])
            return {"deleted": params["name"]}

        if operation == "cal_export_json":
            if self.pipeline is None:
                raise ControlError("no_data", "no calibration pipeline available")
            return {"json": self.pipeline.export_cal_json(indent=1)}

        if operation == "cal_error_terms":
            if self.pipeline is None:
                raise ControlError("no_data", "no calibration pipeline available")
            return self.pipeline.cal.error_terms()

        if operation == "calkit_list":
            return {"calkits": self.library.calkits()}

        if operation == "librecal_list":
            return {"devices": self.librecal_list_fn()}

        if operation == "librecal_status":
            return probe_librecal_status(
                serial=params.get("serial"),
                factory=self.librecal_factory,
                list_devices_fn=self.librecal_list_fn,
            )

        if operation == "presets":
            return {"presets": self.library.presets()}

        if operation == "preset_save":
            return self._preset_save(params, actor)

        if operation == "preset_delete":
            self.library.delete_preset(params["name"])
            return {"deleted": params["name"]}

        if operation == "memories":
            return {"memories": store.report()["memories"]}

        if operation == "memory_store":
            return self._memory_store(params["name"], actor)

        if operation == "memory_get":
            return self._memory(params["name"])

        if operation == "memory_delete":
            with store.lock:
                if store.memories.pop(params["name"], None) is None:
                    raise ControlError("not_found", f"no stored trace named {params['name']!r}")
            store.publish()
            return {"deleted": params["name"]}

        if operation == "markers":
            with store.lock:
                store.markers = sorted(
                    ({"id": m["id"], "frequency_hz": float(m["frequency_hz"]), "label": m.get("label")}
                     for m in params["markers"]),
                    key=lambda m: m["id"],
                )
            store.publish()
            if self.session is not None and self.session.enabled:
                self.session.save_sections(markers=list(store.markers))
            return {"markers": store.markers}

        if operation == "summary":
            return self._summary(params)

        if operation == "tdr":
            data = self._source(params.get("source"))
            param = params.get("param") or "s11"
            view_tdr = (store.settings.get("view") or {}).get("tdr") or {}
            return mathlib.tdr(
                np.asarray(data["frequencies_hz"], dtype=float),
                mathlib.as_complex(data[param]),
                mode=params.get("mode") or view_tdr.get("mode", "auto"),
                window=params.get("window") or view_tdr.get("window", "hann"),
                velocity_factor=params.get("velocity_factor") or view_tdr.get("velocity_factor", 0.66),
                max_distance_m=params.get("max_distance_m"),
                z0=float(data.get("z0_ohm", 50.0)),
            )

        if operation == "lock":
            token = store.take_lock(actor, params["purpose"], lock)
            store.record(actor, "lock", f"locked control: {params['purpose']}")
            return {"token": token, "control": store.report()["control"]}

        if operation == "unlock":
            held = store.release_lock(lock)
            if held:
                store.record(actor, "unlock", "released control")
            return {"control": None}

        if operation == "take":
            held = store.release_lock(None, force=True)
            if held:
                store.record(actor, "take", f"took control from {held['holder']} ({held['purpose']})")
            result: dict = {"previous": None if held is None else {k: v for k, v in held.items() if k != "token"}}
            if params.get("purpose"):
                result["token"] = store.take_lock(actor, params["purpose"])
                store.record(actor, "lock", f"locked control: {params['purpose']}")
            return result

        raise ControlError("invalid_argument", f"{operation} is not a shared-state operation")

    def _source(self, source: str | None) -> dict:
        if source in (None, "live"):
            if self.store.sweep is None:
                raise ControlError("no_data", "no sweep yet; start acquisition or run `sweep`")
            return self.store.sweep
        return self._memory(source)

    def _memory(self, name: str) -> dict:
        with self.store.lock:
            item = self.store.memories.get(name)
        if item is None:
            raise ControlError("not_found", f"no stored trace named {name!r}")
        return item

    def _memory_store(self, name: str, actor: str) -> dict:
        store = self.store
        with store.lock:
            sweep = store.sweep
            if sweep is None:
                raise ControlError("no_data", "no sweep to store yet")
            if name not in store.memories and len(store.memories) >= MAX_MEMORIES:
                raise ControlError("full", f"at most {MAX_MEMORIES} stored traces; delete one first")
            store.memories[name] = {
                "name": name,
                "by": actor,
                "timestamp_utc": utc_now(),
                "sweep_timestamp_utc": sweep["timestamp_utc"],
                "start_hz": sweep["start_hz"],
                "stop_hz": sweep["stop_hz"],
                "points": sweep["points"],
                "frequencies_hz": sweep["frequencies_hz"],
                "s11": sweep["s11"],
                "s21": sweep["s21"],
                "s12": sweep["s12"],
                "s22": sweep["s22"],
                "cal_interpolation": sweep.get("cal_interpolation"),
                "z0_ohm": sweep.get("z0_ohm", 50.0),
            }
        store.publish()
        return {"stored": name}

    def _summary(self, params: dict) -> dict:
        data = self._source(params.get("source"))
        f = np.asarray(data["frequencies_hz"], dtype=float)
        s11 = mathlib.as_complex(data["s11"])
        s21 = mathlib.as_complex(data["s21"])
        s12 = mathlib.as_complex(data["s12"])
        s22 = mathlib.as_complex(data["s22"])
        threshold = params.get("threshold_db")
        if threshold is None:
            threshold = (self.store.settings.get("view") or {}).get("threshold_db", -10.0)
        z0 = float(data.get("z0_ohm", 50.0))
        result = mathlib.summary(f, s11, s21, s12, s22, threshold_db=threshold, z0=z0)
        markers = []
        for m in self.store.markers:
            if f[0] <= m["frequency_hz"] <= f[-1]:
                a11 = complex(mathlib.interpolate_complex(f, s11, [m["frequency_hz"]])[0])
                a21 = complex(mathlib.interpolate_complex(f, s21, [m["frequency_hz"]])[0])
                a12 = complex(mathlib.interpolate_complex(f, s12, [m["frequency_hz"]])[0])
                a22 = complex(mathlib.interpolate_complex(f, s22, [m["frequency_hz"]])[0])
                markers.append({
                    "id": m["id"],
                    "label": m.get("label"),
                    **mathlib.point_values(m["frequency_hz"], a11, a21, a12, a22, z0=z0),
                })
        result["markers"] = markers
        result["source"] = params.get("source") or "live"
        result["timestamp_utc"] = data.get("timestamp_utc")
        result["cal_interpolation"] = data.get("cal_interpolation")
        return result

    def _preset_save(self, params: dict, actor: str) -> dict:
        s = self.store.settings
        view = dict(s.get("view") or {})
        if isinstance(params.get("view"), dict):
            view.update(params["view"])
        preset: dict = {
            "description": params.get("description") or f"saved by {actor}",
            "sweep": {
                "start_hz": s["start_hz"],
                "stop_hz": s["stop_hz"],
                "points": s["points"],
                "ifbw_hz": s["ifbw_hz"],
                "power_dbm": s["power_dbm"],
                "dwell_us": s["dwell_us"],
                "excited_ports": s["excited_ports"],
                "log_sweep": s["log_sweep"],
                "suppress_peaks": s.get("suppress_peaks", True),
                "fixed_power": s.get("fixed_power", True),
                "harmonic": s.get("harmonic", False),
                "ref_in": s.get("ref_in", "internal"),
                "ref_out_hz": s.get("ref_out_hz", 0),
            },
            "averaging": s.get("averaging", 1),
            "view": view,
            "deembedding": self.store.deembedding,
            "by": actor,
        }
        cal = self.store.calibration
        if cal.get("active") and cal.get("source") and Path(str(cal["source"])).is_file():
            preset["calibration"] = {
                "file": str(Path(str(cal["source"])).resolve()),
                "enabled": bool(cal.get("enabled", True)),
            }
        saved = self.library.save_preset(params["name"], preset, replace=bool(params.get("replace")))
        self.store.update_settings({"preset": params["name"], "view": view})
        return saved
