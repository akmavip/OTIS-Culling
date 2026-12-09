"""Opt-in local Qt regression automation; never drives the physical desktop."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import sys
from time import monotonic, sleep, time

# Explicit semantic vocabulary; no arbitrary code, attribute access, shell, COPY or deletion.
_FIELDS = {
    "source": ({"mode", "path"}, {"raw_path"}),
    "profile": ({"id", "mode"}, set()),
    "edit_profile": (set(), {"params", "shoot", "rules", "name", "default"}),
    "performance_auto": ({"enabled"}, set()),
    "analyze": ({"fresh"}, {"expected_count"}),
    "category": ({"category"}, set()),
    "filter": ({"key", "included"}, set()),
    "filter_view": ({"key"}, set()),
    "filter_search": ({"query"}, set()),
    "filter_reset": (set(), set()),
    "filter_regression": (set(), set()),
    "snapshot": (set(), set()),
    "reopen": (set(), set()),
    "screenshot": (set(), set()),
    "detail": ({"filename"}, set()),
}
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value, limit=256):
    return isinstance(value, str) and 0 < len(value) <= limit and "\x00" not in value


def _scalar(value):
    return (type(value) in (bool, int, float, str)
            and (type(value) is not float or math.isfinite(value))
            and (type(value) is not str or _text(value)))


def validate_scenario(value):
    require(isinstance(value, dict) and set(value) == {"run_id", "timeout_seconds", "steps"},
            "SCENARIO_FIELDS")
    require(isinstance(value["run_id"], str) and _RUN_ID.fullmatch(value["run_id"]),
            "INVALID_RUN_ID")
    require(type(value["timeout_seconds"]) is int and 1 <= value["timeout_seconds"] <= 7200,
            "INVALID_TIMEOUT")
    steps = value["steps"]
    require(isinstance(steps, list) and 0 < len(steps) <= 200, "INVALID_STEPS")
    for i, step in enumerate(steps):
        require(isinstance(step, dict) and isinstance(step.get("action"), str)
                and step["action"] in _FIELDS, f"UNKNOWN_ACTION:{i}")
        action = step["action"]
        required, optional = _FIELDS[action]
        keys = set(step) - {"action"}
        require(required <= keys <= required | optional, f"ACTION_FIELDS:{i}")
        if action == "source":
            require(step["mode"] in ("jpg", "raw", "paired"), "SOURCE_MODE")
            for key in ("path", "raw_path"):
                if key in step:
                    require(_text(step[key], 32767) and Path(step[key]).is_absolute(),
                            "ABSOLUTE_SOURCE_REQUIRED")
            require(("raw_path" in step) == (step["mode"] == "paired"), "SOURCE_PAIR")
        elif action == "profile":
            require(_text(step["id"]) and step["mode"] in
                    ("automatic", "less_review", "cautious", "standard"), "PROFILE_SELECTION")
        elif action == "edit_profile":
            require(bool(keys & {"params", "shoot", "rules"}), "NO_PROFILE_EDITS")
            for section in ("params", "shoot", "rules"):
                if section not in step:
                    continue
                row = step[section]
                require(isinstance(row, dict) and 0 < len(row) <= 100, "PROFILE_FIELDS")
                for key, item in row.items():
                    require(_text(key), "PROFILE_FIELD_NAME")
                    if section == "rules":
                        require(isinstance(item, dict) and bool(item)
                                and set(item) <= {"enabled", "action", "fallback"},
                                "PROFILE_RULE_FIELDS")
                        for field, val in item.items():
                            require(type(val) is bool if field == "enabled" else _text(val),
                                    "PROFILE_RULE_VALUE")
                    else:
                        require(_scalar(item), "PROFILE_VALUE")
            require("name" not in step or _text(step["name"], 80), "PROFILE_NAME")
            require("default" not in step or type(step["default"]) is bool, "PROFILE_DEFAULT")
        elif action in ("performance_auto", "analyze", "filter"):
            flag = {"performance_auto": "enabled", "analyze": "fresh", "filter": "included"}[action]
            require(type(step[flag]) is bool, "BOOLEAN_REQUIRED")
            if action == "analyze" and "expected_count" in step:
                require(type(step["expected_count"]) is int and step["expected_count"] > 0,
                        "EXPECTED_COUNT")
            if action == "filter":
                require(_text(step["key"]) and step["key"] != "ANY", "FILTER_KEY")
        elif action == "category":
            require(step["category"] in ("KEEP", "REVIEW", "REJECT"), "CATEGORY")
        elif action == "filter_view":
            require(_text(step["key"]), "FILTER_KEY")
        elif action == "filter_search":
            require(isinstance(step["query"], str) and len(step["query"]) <= 256
                    and "\x00" not in step["query"], "FILTER_QUERY")
        elif action == "detail":
            require(_text(step["filename"]) and Path(step["filename"]).name == step["filename"],
                    "DETAIL_FILENAME")
    return value


def _linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def checkout_root():
    if getattr(sys, "frozen", False):
        candidates = [p.parent for p in Path(sys.executable).resolve().parents
                      if p.name.casefold() == "dist"]
    else:
        candidates = [Path(__file__).resolve().parents[3]]
    for root in candidates:
        if (root / "src/otis_culling/models/installed.py").is_file() and (root / "models").is_dir():
            return root
    raise ValueError("AUTOMATION_REQUIRES_DEV_CHECKOUT")


def prepare_run(scenario, checkout):
    """Allocate once; never attach to an existing run or redirected directory."""
    validate_scenario(scenario)
    checkout = checkout.resolve(strict=True)
    build = checkout / "build"
    base = build / "v11.1-runs"
    for directory in (build, base):
        require(not _linked(directory), "AUTOMATION_OUTPUT_LINK")
        directory.mkdir(exist_ok=True)
        require(directory.resolve() == directory, "AUTOMATION_OUTPUT_REDIRECT")
    for step in scenario["steps"]:
        if step["action"] == "source":
            for key in ("path", "raw_path"):
                if key in step:
                    path = Path(step[key])
                    resolved = path.resolve(strict=True)
                    require(not _linked(path) and resolved.is_dir(), "INVALID_SOURCE")
                    require(not (resolved.is_relative_to(base) or base.is_relative_to(resolved)),
                            "SOURCE_OVERLAPS_AUTOMATION_OUTPUT")
    root = base / scenario["run_id"]
    root.mkdir(exist_ok=False)
    return root


def write_json(path, value):
    # The runner owns this new directory and all generated report names.
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    # A concurrent progress reader can briefly hold the destination open on Windows.
    # Bound retries to sharing violations; all other storage failures remain failures.
    for attempt in range(3):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 2:
                raise
            sleep(0.02)


class TelemetryPublisher:
    """Best-effort monitoring, separate from the worker and catalog transaction.

    Only the offscreen runner owns these report destinations. A locked or
    unavailable monitoring file must not cancel a live analysis.
    """
    def __init__(self, root):
        self.root = root
        self.failures = {}
        self.last_errors = {}
        self.health = dict(failures=self.failures, last_errors=self.last_errors)

    def publish(self, name, value):
        try:
            write_json(self.root / name, value)
            return True
        except (OSError, ValueError, TypeError) as exc:
            # At most three fixed destination names, with bounded diagnostics.
            self.failures[name] = self.failures.get(name, 0) + 1
            self.last_errors[name] = f"{type(exc).__name__}:{exc}"[:1024]
            return False

    def terminal(self, report):
        # Keep the compatibility report, but do not depend on its sharing lock.
        # A separate terminal receipt is authoritative when that file is locked.
        primary = self.publish("report.json", report)
        final = self.publish("report-final.json", report)
        return primary or final


def read_json(path, max_bytes=1024 * 1024):
    with path.open("rb") as stream:
        data = stream.read(max_bytes + 1)
    require(len(data) <= max_bytes, "JSON_TOO_LARGE")
    return json.loads(data)


def isolate(root):
    # Before importing any Qt, cache or inference code; child workers inherit this.
    overrides = ("OTIS_CULLING_MODELS", "OTIS_CULLING_FACE_LANDMARKER",
                 "OTIS_CULLING_BLINKCNN", "OTIS_CULLING_GROUP_MODE",
                 "OTIS_CULLING_ENABLE_FACE_RESEARCH")
    require(not any(os.environ.get(key) for key in overrides), "EXTERNAL_MODEL_OR_GROUP_OVERRIDE")
    local, roaming = root / "localappdata", root / "appdata"
    local.mkdir()
    roaming.mkdir()
    os.environ.update(LOCALAPPDATA=str(local), APPDATA=str(roaming),
                      QT_QPA_PLATFORM="offscreen",
                      OTIS_CULLING_TIMING_LOG=str(root / "gui-timing.jsonl"))
    return local / "OTIS_CULLING"


def run_scenario(scenario, root, data_dir):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QInputDialog, QMessageBox
    from .profile_editor import ProfileEditor
    from .review_filters import unified_filter_choices, indexed_photo
    from ..app import MainWindow
    from ..models.installed import model_directory
    from ..diagnostics import timing

    app = QApplication([sys.argv[0]])
    require(app.platformName() == "offscreen", "OFFSCREEN_PLATFORM_REQUIRED")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    from .brand import install_application_icon
    install_application_icon(app)
    require(model_directory().resolve() == (checkout_root() / "models").resolve(),
            "MODEL_SCOPE_MISMATCH")
    w = MainWindow(data_dir=data_dir, workflow_version=3)
    require(w.session_store.root == data_dir, "DATA_SCOPE_MISMATCH")
    w.show()  # QPA offscreen, not a physical desktop window.

    class Runner:
        def __init__(self):
            self.started = monotonic()
            self.deadline = self.started + scenario["timeout_seconds"]
            self.steps = scenario["steps"]
            self.index = 0
            self.pending = None
            self.operation_start = self.started
            self.state = "RUNNING"
            self.error = None
            self.modal = None
            self.modal_name = None
            self.modal_error = None
            self.modal_seen = False
            self.busy = False
            self.last_heartbeat = 0.0
            self.last_command = -1
            self.closing = False
            self.telemetry = TelemetryPublisher(root)
            self.report = dict(schema=1, run_id=scenario["run_id"], started_epoch=time(),
                               platform=app.platformName(), data_dir=str(data_dir),
                               model_dir=str(model_directory()), build=timing.build_identity(),
                               actions=[], analysis=[], state=self.state, telemetry=self.telemetry.health)
            self.poll = QTimer(w)
            self.poll.setInterval(200)
            self.poll.timeout.connect(self.tick)
            self.modal_poll = QTimer(w)
            self.modal_poll.setInterval(100)
            self.modal_poll.timeout.connect(self.handle_modal)
            self.poll.start()
            self.modal_poll.start()
            self.heartbeat(force=True)
            QTimer.singleShot(0, self.tick)

        def heartbeat(self, force=False, *, publish_report=True):
            now = monotonic()
            if not force and now - self.last_heartbeat < 5:
                return
            self.last_heartbeat = now
            worker = w._analysis_worker
            self.telemetry.publish("progress.json", dict(
                state=self.state, step=self.index, steps=len(self.steps),
                elapsed_s=round(now-self.started, 3), processed=w.live_analyzed_count,
                discovered=w._found_count, phase=w.phase_label.text(), status=w.status_label.text(),
                catalog_run_id=w._active_catalog_run_id,
                paused=bool(worker and worker.is_paused), error=self.error))
            if force and publish_report:
                self.telemetry.publish("report.json", self.report)

        def finish(self, state, error=None):
            if self.closing:
                return
            self.state, self.error, self.closing = state, error, True
            self.report.update(state=state, error=error, clean_close=False)
            w.close()  # Existing cooperative worker drain and catalog close.
            self.heartbeat(force=True)

        def finish_close(self):
            if not w._review_history_closed:
                return
            self.poll.stop()
            self.modal_poll.stop()
            self.report.update(ended_epoch=time(), elapsed_s=round(monotonic()-self.started, 3),
                               clean_close=True)
            durable = False
            try:
                self.heartbeat(force=True, publish_report=False)
                durable = self.telemetry.terminal(self.report)
                if not durable:
                    # A committed business run without final evidence is not
                    # a successful automation verification.
                    self.state, self.error = "FAIL", "TERMINAL_REPORT_UNAVAILABLE"
                    self.report.update(state=self.state, error=self.error)
                    try:
                        print(self.error, file=sys.stderr, flush=True)
                    except OSError:
                        pass
            finally:
                app.exit(0 if self.state == "PASS" and durable else 1)

        def handle_modal(self):
            if not self.busy:
                return
            dialog = app.activeModalWidget()
            if dialog is None:
                return
            if self.modal == "name" and isinstance(dialog, QInputDialog) and self.modal_name:
                name, self.modal_name = self.modal_name, None
                dialog.setTextValue(name)
                dialog.accept()
            elif self.modal == "detail" and dialog is w._live_detail_dialog:
                self.modal_seen = True
                dialog.reject()
            else:
                self.modal_error = "UNEXPECTED_MODAL:" + dialog.windowTitle()
                if isinstance(dialog, QMessageBox):
                    self.modal_error += ":" + dialog.text()
                if hasattr(dialog, "reject"):
                    dialog.reject()

        def command(self):
            path = root / "control.json"
            if not path.is_file():
                return
            value = read_json(path, 4096)
            require(isinstance(value, dict) and set(value) == {"seq", "action"}
                    and type(value["seq"]) is int and value["seq"] >= 0
                    and value["action"] in ("pause", "resume", "cancel"), "INVALID_CONTROL")
            if value["seq"] <= self.last_command:
                return
            self.last_command = value["seq"]
            action = value["action"]
            worker = w._analysis_worker
            if action == "cancel":
                if worker and worker.isRunning():
                    w.cancel_analysis()
                self.finish("CANCELLED", "CONTROL_CANCEL")
            elif worker and worker.isRunning() and self.pending and self.pending[0] == "analyze":
                (w.pause_analysis if action == "pause" else w.resume_analysis)()
                self.report.setdefault("controls", []).append(dict(seq=value["seq"], action=action))

        def complete(self, result):
            self.report["actions"].append(dict(step=self.index, action=self.steps[self.index]["action"],
                                               elapsed_s=round(monotonic()-self.operation_start, 6), result=result))
            self.index += 1
            self.pending = None
            self.heartbeat(force=True)
            QTimer.singleShot(0, self.tick)

        @staticmethod
        def choose(widget, value):
            index = widget.findData(value)
            require(index >= 0 and widget.isEnabled(), "COMBO_VALUE_UNAVAILABLE")
            widget.setCurrentIndex(index)
            require(widget.currentData() == value, "COMBO_ASSIGNMENT_FAILED")

        def set_widget(self, widget, value):
            require(widget.isEnabled(), "PROFILE_CONTROL_DISABLED")
            if isinstance(widget, QCheckBox):
                require(type(value) is bool, "CHECKBOX_TYPE")
                if widget.isChecked() != value:
                    widget.click()
                require(widget.isChecked() == value, "CHECKBOX_ASSIGNMENT_FAILED")
            elif isinstance(widget, QComboBox):
                self.choose(widget, value)
            else:
                require(type(value) in (int, float) and widget.minimum() <= value <= widget.maximum(),
                        "SPINBOX_RANGE")
                if type(widget.value()) is int:
                    require(type(value) is int, "INTEGER_REQUIRED")
                widget.setValue(value)
                require(abs(widget.value() - value) <= 1e-8, "SPINBOX_ROUNDING")

        def edit_profile(self, step):
            editor = ProfileEditor(w.profiles, 0)
            try:
                editor.show()
                for key, val in step.get("params", {}).items():
                    require(key in editor.inputs and key in editor.original["params"], "UNKNOWN_PARAM:" + key)
                    self.set_widget(editor.inputs[key], val)
                for key, val in step.get("shoot", {}).items():
                    require(key == "enabled" or key in editor.shoot_inputs, "UNKNOWN_SHOOT_OPTION:" + key)
                    self.set_widget(editor.delivery_enabled if key == "enabled" else editor.shoot_inputs[key], val)
                for key, fields in step.get("rules", {}).items():
                    require(key in editor.rule_inputs and key in editor.original["rules"], "UNKNOWN_RULE:" + key)
                    for field, val in fields.items():
                        self.set_widget(editor.rule_inputs[key][("enabled", "action", "fallback").index(field)], val)
                draft = editor.draft()
                self.modal, self.modal_name = "name", step.get("name")
                editor.save(default=step.get("default", False))
                require(self.modal_error is None, self.modal_error or "PROFILE_SAVE_FAILED")
                saved = w.profiles.snapshot()
                for key in ("params", "rules"):
                    require(saved.get(key) == draft[key], "PROFILE_SAVE_MISMATCH:" + key)
                # Factory delivery belongs to the protected factory profile.
                # The existing GUI creates custom profiles without that policy;
                # never pretend a requested shoot edit survived such a conversion.
                custom_from_factory = draft["id"] == "otis" and saved["id"] != "otis"
                if custom_from_factory:
                    require(not step.get("shoot"), "FACTORY_SHOOT_NOT_IN_CUSTOM_PROFILE")
                    require(saved["name"] == step.get("name"), "PROFILE_NAME_MISMATCH")
                    self.report.setdefault("notes", []).append(
                        "CUSTOM_PROFILE_DOES_NOT_INHERIT_FACTORY_DELIVERY")
                else:
                    for key in ("shoot_options", "delivery_options"):
                        if key in draft:
                            require(saved.get(key) == draft[key], "PROFILE_SAVE_MISMATCH:" + key)
                if step.get("default", False):
                    require(w.profiles.store.default() == (saved["id"], saved["mode"]),
                            "PROFILE_DEFAULT_NOT_PERSISTED")
                return saved
            finally:
                self.modal = self.modal_name = None
                editor.reject()
                editor.deleteLater()

        def snapshot(self):
            model = w.model
            visible = [model.get(model.index(i, 0)).asset.asset_id for i in range(model.rowCount())]
            return dict(total=len(model.analyses),
                        counts={k: model.filter_index.counts[k]["ANY"] for k in ("KEEP", "REVIEW", "REJECT")},
                        visible_count=len(visible), visible_ids=visible, category=model.active_filter,
                        issue=model.issue_filter, excluded=sorted(model.excluded_keep_keys),
                        all_label=w.filter_controls.any_button.text(), keep_label=w.keep_btn.text(),
                        export_label=w.transfer_button.text(), export_keep_count=w.otis_actions.counts[0],
                        active_run_id=w._active_catalog_run_id, profile=w.profiles.snapshot())

        def choices(self):
            model = w.model
            return unified_filter_choices(model.filter_index, model.active_filter,
                                          model.excluded_keep_keys, model.issue_filter)

        def row(self, key):
            controls = w.filter_controls
            controls.search.clear()
            if not controls.popup.isVisible():
                controls.picker.click()
            controls._render_popup()
            require(key in {c.key for c in self.choices()} and key in controls._rows,
                    "FILTER_NOT_AVAILABLE:" + key)
            return controls._rows[key]

        def click_filter(self, key, included):
            check = self.row(key)[4]
            require(check.isEnabled(), "FILTER_CHECKBOX_DISABLED")
            if check.isChecked() != included:
                check.click()  # Production clicked signal, NOT a direct mask change.
            require((key not in w.model.excluded_keep_keys) == included, "FILTER_MASK_ASSIGNMENT_FAILED")

        def assert_keep(self, originals):
            state = self.snapshot()
            mask = set(state["excluded"])
            expected = {aid for aid, keys in originals.items() if keys.isdisjoint(mask)}
            n = len(expected)
            require(state["category"] == "KEEP" and state["issue"] == "ANY", "KEEP_ANY_REQUIRED")
            require(set(state["visible_ids"]) == expected and state["visible_count"] == n,
                    "FILTER_VISIBLE_IDS_MISMATCH")
            require(state["counts"]["KEEP"] == len(originals), "KEEP_TAB_CHANGED")
            require(state["all_label"].rsplit(" ", 1)[-1] == str(n), "ALL_COUNTER_MISMATCH")
            require(state["keep_label"].rsplit(" ", 1)[-1] == str(len(originals)), "KEEP_LABEL_MISMATCH")
            require(state["export_keep_count"] == n and state["export_label"].rsplit(" ", 1)[-1] == str(n),
                    "EXPORT_COUNTER_MISMATCH")
            return dict(visible=n, excluded=state["excluded"], keep_tab=len(originals),
                        export=n, all_label=state["all_label"], export_label=state["export_label"])

        def filter_regression(self):
            w.keep_btn.click()
            w.filter_controls.reset_button.click()
            originals = {}
            for record in w.model.analyses:
                indexed = indexed_photo(record)
                if indexed.category == "KEEP":
                    originals[record.asset.asset_id] = indexed.keys
            baseline = self.assert_keep(originals)
            choices = [c.key for c in self.choices() if c.key != "ANY"]
            choice_set = set(choices)
            pair = next((sorted(keys & choice_set)[:2] for keys in originals.values()
                         if len(keys & choice_set) >= 2), None)
            chosen = pair if pair else choices[:2]
            observations = []
            for key in chosen:
                self.click_filter(key, False)
                observations.append(self.assert_keep(originals))
            for key in reversed(chosen):
                self.click_filter(key, True)
                observations.append(self.assert_keep(originals))
            if chosen:
                self.click_filter(chosen[0], False)
                observations.append(self.assert_keep(originals))
                w.filter_controls.reset_button.click()
                observations.append(self.assert_keep(originals))
            w.filter_controls.popup.hide()
            return dict(baseline=baseline, tested_keys=chosen, overlap_tested=pair is not None,
                        observations=observations, status="PASS" if chosen else "NOT_APPLICABLE_NO_FILTERS")

        def begin(self, step):
            action = step["action"]
            if action == "source":
                mode = step["mode"]
                w.mode.setCurrentIndex({"jpg": 0, "raw": 1, "paired": 2}[mode])
                if mode == "raw":
                    w.set_raw_folder(Path(step["path"]))
                else:
                    w.set_source_folder(Path(step["path"]))
                    if mode == "paired":
                        w.set_raw_folder(Path(step["raw_path"]))
                require(w._has_selected_sources(), "SOURCE_SELECTION_FAILED")
                return dict(mode=mode)
            if action == "profile":
                self.choose(w.profiles.profile_box, step["id"])
                self.choose(w.profiles.mode_box, step["mode"])
                selected = w.profiles.snapshot()
                require((selected["id"], selected["mode"]) == (step["id"], step["mode"]),
                        "PROFILE_SELECTION_MISMATCH")
                return selected
            if action == "edit_profile":
                return self.edit_profile(step)
            if action == "performance_auto":
                dialog = w.general_settings_dialog
                dialog.show_settings()
                try:
                    self.set_widget(dialog.auto_performance, step["enabled"])
                    dialog.save_destination()
                    require(dialog.performance_auto() == step["enabled"] and not dialog.isVisible(),
                            "PERFORMANCE_SETTING_NOT_SAVED")
                finally:
                    dialog.reject()
                return dict(enabled=dialog.performance_auto())
            if action == "analyze":
                before = w._live_generation
                if step["fresh"]:
                    w.otis_actions.analyze_fresh()
                else:
                    # Explicit new analysis, same normal/cache path as the GUI.
                    # A same-session GUI "analyze" can instead reclassify saved evidence.
                    w.start_analysis()
                require(w._live_generation != before and w._analysis_worker is not None,
                        "ANALYSIS_NOT_STARTED")
                self.pending = ("analyze", step.get("expected_count"))
                return None
            if action == "category":
                {"KEEP": w.keep_btn, "REVIEW": w.review_btn, "REJECT": w.rej_btn}[step["category"]].click()
                require(w.model.active_filter == step["category"], "CATEGORY_NOT_SELECTED")
                return self.snapshot()
            if action == "filter":
                self.click_filter(step["key"], step["included"])
                return self.snapshot()
            if action == "filter_view":
                if step["key"] == "ANY":
                    w.filter_controls.any_button.click()
                else:
                    self.row(step["key"])[3].click()
                require(w.model.issue_filter == step["key"], "FILTER_VIEW_FAILED")
                return self.snapshot()
            if action == "filter_search":
                controls = w.filter_controls
                if not controls.popup.isVisible():
                    controls.picker.click()
                controls.search.setText(step["query"])
                controls._render_popup()
                return dict(query=controls.search.text(), rows=[
                    dict(key=key, label=controls._rows[key][1].text()) for _, key in controls._visible_order])
            if action == "filter_reset":
                w.filter_controls.reset_button.click()
                require(not w.model.excluded_keep_keys and w.model.issue_filter == "ANY", "FILTER_RESET_FAILED")
                return self.snapshot()
            if action == "filter_regression":
                return self.filter_regression()
            if action == "snapshot":
                return self.snapshot()
            if action == "reopen":
                rid = w._active_catalog_run_id
                require(bool(rid), "NO_SAVED_RUN")
                w.reopen_history_entry(w.session_catalog._entry(rid))
                require(w._history_loading, "HISTORY_NOT_STARTED")
                self.pending = ("reopen", rid)
                return None
            if action == "screenshot":
                name = f"ui-{self.index:03d}.png"
                require(w.grab().save(str(root / name)), "SCREENSHOT_FAILED")
                return dict(file=name)
            if action == "detail":
                matches = [r for r in w.model.analyses if r.asset.path.name == step["filename"]]
                require(len(matches) == 1, "DETAIL_NOT_UNIQUE")
                record = matches[0]
                self.modal = "detail"
                self.modal_seen = False
                try:
                    w.open_photo(record.asset.asset_id, show_details=True)
                    require(self.modal_error is None and self.modal_seen,
                            self.modal_error or "DETAIL_NOT_OPENED")
                finally:
                    self.modal = None
                return dict(asset_id=record.asset.asset_id, issues=sorted(record.decision.issues),
                            status=record.status)
            raise ValueError("UNSUPPORTED_ACTION")

        def wait_pending(self):
            kind, expected = self.pending
            if w.last_error:
                raise ValueError(w.last_error)
            if kind == "analyze":
                worker = w._analysis_worker
                if w.analysis_finished and w._active_catalog_run_id:
                    rid = w._active_catalog_run_id
                    entry = w.session_catalog._entry(rid)
                    db = w.session_catalog.connection
                    count = db.execute("SELECT count(*) FROM run_photo_snapshots WHERE run_id=?", (rid,)).fetchone()[0]
                    require(count == entry.total == len(w.model.analyses), "SAVED_ASSET_COUNT_MISMATCH")
                    require(expected is None or entry.total == expected, "EXPECTED_ALBUM_COUNT_MISMATCH")
                    trace = getattr(worker, "trace_path", None)
                    info = dict(catalog_run_id=rid, total=entry.total, kept=entry.kept,
                                rejected=entry.rejected, review=entry.review_count, snapshots=count,
                                elapsed_s=round(monotonic()-self.operation_start, 3),
                                generation=w._live_generation, trace_id=getattr(worker, "trace_id", None),
                                trace=str(trace) if trace else None, checkpoint=str(worker.checkpoint_path),
                                fresh=bool(worker.fresh_cache_token), profile=worker.settings.decision_policy,
                                performance_auto=bool(worker.strategy and worker.strategy.auto))
                    self.report["analysis"].append(info)
                    self.complete(info)
                elif not worker.isRunning() and not w.cancel_button.isEnabled():
                    raise ValueError("ANALYSIS_FINISHED_WITHOUT_COMMIT:" + w.status_label.text())
            elif not w._history_loading:
                require(w._active_catalog_run_id == expected and w.analysis_finished
                        and w._history_active, "HISTORY_NOT_REOPENED")
                self.complete(self.snapshot())

        def tick(self):
            if self.busy:
                return
            self.busy = True
            try:
                if self.closing:
                    self.finish_close()
                    return
                self.command()
                if self.closing:
                    return
                if monotonic() >= self.deadline:
                    self.finish("FAIL", "SCENARIO_DEADLINE")
                    return
                if self.pending:
                    self.wait_pending()
                    self.heartbeat()
                    return
                if self.index == len(self.steps):
                    self.finish("PASS")
                    return
                self.operation_start = monotonic()
                self.modal_error = None
                result = self.begin(self.steps[self.index])
                if self.pending is None:
                    self.complete(result)
            except Exception as exc:
                self.finish("FAIL", f"{type(exc).__name__}:{exc}")
            finally:
                self.busy = False

    runner = Runner()
    result = app.exec()
    return result if runner.closing and w._review_history_closed else 1


def main(argv):
    if len(argv) != 1:
        return 2
    root = None
    try:
        scenario = validate_scenario(read_json(Path(argv[0]).resolve(strict=True)))
        root = prepare_run(scenario, checkout_root())
        write_json(root / "scenario.json", scenario)
        data_dir = isolate(root)
        write_json(root / "progress.json", dict(state="STARTING", run_id=scenario["run_id"]))
        # A windowed frozen app may have no stdio; only redirect this process.
        with (root / "stdout.log").open("w", encoding="utf-8", buffering=1) as out, \
             (root / "stderr.log").open("w", encoding="utf-8", buffering=1) as err:
            previous = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out, err
            try:
                return run_scenario(scenario, root, data_dir)
            finally:
                sys.stdout, sys.stderr = previous
    except Exception as exc:
        if root is not None:
            write_json(root / "failure.json", dict(state="FAIL", error=f"{type(exc).__name__}:{exc}"))
        return 1
