"""Pure-pytest regression tests for the floating virtual profile keypad."""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import types
from types import SimpleNamespace
from unittest import mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]

try:
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    HAS_PYSIDE6 = True
except ImportError:  # pragma: no cover - Linux CI/devbox without PySide6
    HAS_PYSIDE6 = False


def _load_source_module(fullname: str, rel_path: str, monkeypatch=None):
    """Load a module directly from source without triggering heavy package __init__."""
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(fullname, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    if monkeypatch is not None:
        monkeypatch.setitem(sys.modules, fullname, module)
    spec.loader.exec_module(module)
    return module


def _load_keypad_modules(monkeypatch):
    """Load pure-Python virtual_keypad and controller cleanly with or without PySide6."""
    if HAS_PYSIDE6:
        from fukua_rpa import virtual_keypad
        from fukua_rpa.ui.controllers import virtual_keypad_controller

        return virtual_keypad, virtual_keypad_controller

    # Minimal package skeleton so relative imports work without importing PySide6.
    fukua_pkg = types.ModuleType("fukua_rpa")
    fukua_pkg.__path__ = [str(REPO_ROOT / "fukua_rpa")]
    monkeypatch.setitem(sys.modules, "fukua_rpa", fukua_pkg)

    json_safety = _load_source_module(
        "fukua_rpa.json_safety", "fukua_rpa/json_safety.py", monkeypatch
    )
    fukua_pkg.json_safety = json_safety

    task_model_stub = types.ModuleType("fukua_rpa.task_model")

    def _config_bool(value, default=False):
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off", ""}:
            return False
        return default

    task_model_stub.config_bool = _config_bool
    monkeypatch.setitem(sys.modules, "fukua_rpa.task_model", task_model_stub)

    virtual_keypad = _load_source_module(
        "fukua_rpa.virtual_keypad", "fukua_rpa/virtual_keypad.py", monkeypatch
    )

    ui_pkg = types.ModuleType("fukua_rpa.ui")
    ui_pkg.__path__ = [str(REPO_ROOT / "fukua_rpa/ui")]
    controllers_pkg = types.ModuleType("fukua_rpa.ui.controllers")
    controllers_pkg.__path__ = [str(REPO_ROOT / "fukua_rpa/ui/controllers")]
    monkeypatch.setitem(sys.modules, "fukua_rpa.ui", ui_pkg)
    monkeypatch.setitem(sys.modules, "fukua_rpa.ui.controllers", controllers_pkg)

    controller_mod = _load_source_module(
        "fukua_rpa.ui.controllers.virtual_keypad_controller",
        "fukua_rpa/ui/controllers/virtual_keypad_controller.py",
        monkeypatch,
    )
    return virtual_keypad, controller_mod


class _MemorySettings:
    def __init__(self, initial=None):
        self.data = dict(initial or {})
        self.sync_calls = 0

    def value(self, key, default=None, type=None):  # noqa: A002
        val = self.data.get(key, default)
        if type is not None and val is not None:
            return type(val)
        return val

    def setValue(self, key, value):
        self.data[key] = value

    def sync(self):
        self.sync_calls += 1


class _FakeProfileModel:
    def __init__(self, entries: list[tuple[str, str, dict | None]]):
        self.profiles: dict[str, dict] = {}
        for name, pid, cfg in entries:
            payload = dict(cfg or {"tasks": [{"type": "wait", "time": "0.1"}]})
            payload["profile_id"] = pid
            self.profiles[name] = payload

    def find_by_id(self, profile_id: str) -> str | None:
        for name, cfg in self.profiles.items():
            if str(cfg.get("profile_id", "")) == str(profile_id):
                return name
        return None

    def get_config_by_id(self, profile_id: str) -> dict | None:
        name = self.find_by_id(profile_id)
        if not name:
            return None
        return dict(self.profiles[name])


class _FakeKeypadWindow:
    def __init__(self, controller):
        self.controller = controller
        self.visible = False
        self.states: list[dict] = []
        self.toasts: list[str] = []
        self.closed = False
        self.geom = (100, 120, 520, 240)

    def isVisible(self) -> bool:
        return self.visible

    def show(self) -> None:
        self.visible = True

    def hide(self) -> None:
        self.visible = False

    def close_for_host(self) -> None:
        self.visible = False
        self.closed = True

    def setGeometry(self, x, y, w, h) -> None:
        self.geom = (x, y, w, h)

    def geometry(self):
        x, y, w, h = self.geom
        return SimpleNamespace(x=lambda: x, y=lambda: y, width=lambda: w, height=lambda: h)

    def apply_state(self, config, profile_names, *, running, active_profile_id, runtime_locked):
        self.states.append(
            {
                "config": config,
                "profile_names": profile_names,
                "running": running,
                "active_profile_id": active_profile_id,
                "runtime_locked": runtime_locked,
            }
        )

    def show_toast(self, message: str) -> None:
        self.toasts.append(message)


class _StubHost:
    def __init__(self, entries=None, settings=None):
        self.settings = settings or _MemorySettings()
        self.profile_model = _FakeProfileModel(entries or [])
        self.runtime_ready = True
        self.is_switching_profile = False
        self.ui_scale = 1.0
        self.visible = True
        self.minimized = False
        self.calls: list[tuple] = []
        self.run_controller = SimpleNamespace(is_active=False)
        self._clicker_running = False
        self._launch_blocked = False
        self._launch_result = True
        self._validate_error = None
        self._confirm_loop = True
        self.workflow_review_controller = SimpleNamespace(
            validate_tasks=self._validate_tasks,
            confirm_loop_risks=self._confirm_loop_risks,
        )
        self.execution_controller = SimpleNamespace(
            is_launch_blocked=lambda: self._launch_blocked,
            prepare_and_launch_profile=self._prepare_and_launch,
        )

    def _validate_tasks(self, tasks, cfg):
        self.calls.append(("validate_tasks", tasks, cfg))
        return self._validate_error

    def _confirm_loop_risks(self, tasks, cfg, *, profile_id=None):
        self.calls.append(("confirm_loop_risks", profile_id))
        return self._confirm_loop

    def _prepare_and_launch(self, profile_id, source, source_id, run_id, due_utc):
        self.calls.append(("launch", profile_id, source, source_id))
        return self._launch_result

    def tasks_for_current_settings_mode(self, tasks):
        return list(tasks)

    def auto_clicker_is_running(self):
        return self._clicker_running

    def stop_task(self):
        self.calls.append(("stop_task",))
        self.run_controller.is_active = False

    def stop_auto_clicker(self):
        self.calls.append(("stop_auto_clicker",))
        self._clicker_running = False

    def show_warning_message(self, title, text):
        self.calls.append(("warning", title, text))

    def persist_profiles_state(self, force=False):
        self.calls.append(("persist_profiles_state", force))
        return True

    def apply_ui_scale_to_widget(self, widget):
        self.calls.append(("apply_ui_scale_to_widget", widget))

    def hide(self):
        self.visible = False
        self.calls.append(("hide",))

    def show(self):
        self.visible = True
        self.calls.append(("show",))

    def showNormal(self):
        self.visible = True
        self.minimized = False
        self.calls.append(("showNormal",))

    def isMinimized(self):
        return self.minimized

    def raise_(self):
        self.calls.append(("raise_",))

    def activateWindow(self):
        self.calls.append(("activateWindow",))


def test_default_config_prefills_first_eight_unique_profiles(monkeypatch):
    vk, _ctrl = _load_keypad_modules(monkeypatch)
    ids = ["p1", "", "p2", "p1", "p3", "p4", "p5", "p6", "p7", "p8", "p9"]
    cfg = vk.default_virtual_keypad_config(ids)

    assert cfg["rows"] == 2
    assert cfg["cols"] == 4
    assert len(cfg["pages"]) == 1
    slot_ids = [slot["profile_id"] for slot in cfg["pages"][0]["slots"]]
    assert slot_ids == ["p1", "p2", "p3", "p4", "p5", "p6", "p7", "p8"]


def test_normalize_bounds_and_rejects_corrupt_or_oversized_json(monkeypatch):
    vk, _ctrl = _load_keypad_modules(monkeypatch)
    corrupt = vk.normalize_virtual_keypad_config("{not valid json")
    assert (corrupt["rows"], corrupt["cols"]) == (2, 4)

    oversized = "x" * (vk.MAX_VIRTUAL_KEYPAD_JSON_BYTES + 10)
    assert len(vk.normalize_virtual_keypad_config(oversized)["pages"]) == 1

    raw = {
        "rows": 99,
        "cols": 0,
        "opacity_percent": 12,
        "active_page_index": 999,
        "auto_hide_on_run": "true",
        "locked": "1",
        "geometry": {"x": -100, "y": 50, "width": 10, "height": 200},
        "pages": [
            {
                "page_id": "dup",
                "name": "A" * 80,
                "slots": [{"profile_id": "p1", "label": "B" * 80, "accent": "neon"}],
            }
            for _ in range(20)
        ],
    }
    normalized = vk.normalize_virtual_keypad_config(json.dumps(raw))
    assert normalized["rows"] == vk.MAX_KEYPAD_ROWS
    assert normalized["cols"] == vk.MIN_KEYPAD_COLS
    assert normalized["opacity_percent"] == vk.MIN_KEYPAD_OPACITY
    assert len(normalized["pages"]) == vk.MAX_KEYPAD_PAGES
    assert normalized["active_page_index"] == vk.MAX_KEYPAD_PAGES - 1
    assert normalized["auto_hide_on_run"] is True
    assert normalized["locked"] is True
    assert normalized["geometry"] is None
    first_page = normalized["pages"][0]
    assert len(first_page["name"]) == vk.MAX_KEYPAD_PAGE_NAME_LEN
    assert len(first_page["slots"]) == vk.MAX_KEYPAD_ROWS * vk.MIN_KEYPAD_COLS
    assert first_page["slots"][0]["accent"] == "default"
    assert len(first_page["slots"][0]["label"]) == vk.MAX_KEYPAD_LABEL_LEN
    page_ids = [page["page_id"] for page in normalized["pages"]]
    assert len(set(page_ids)) == len(page_ids)


def test_grid_presets_resize_swap_and_page_operations(monkeypatch):
    vk, _ctrl = _load_keypad_modules(monkeypatch)
    cfg = vk.default_virtual_keypad_config(["p1", "p2", "p3", "p4", "p5", "p6"])

    for _label, rows, cols in vk.KEYPAD_GRID_PRESETS:
        resized = vk.resize_virtual_keypad_grid(cfg, rows, cols)
        assert resized["rows"] == rows
        assert resized["cols"] == cols
        assert len(resized["pages"][0]["slots"]) == rows * cols
        assert resized["pages"][0]["slots"][0]["profile_id"] == "p1"
        assert resized["pages"][0]["slots"][5]["profile_id"] == "p6"

    swapped = vk.swap_page_slots(cfg, 0, 0, 3)
    assert swapped["pages"][0]["slots"][0]["profile_id"] == "p4"
    assert swapped["pages"][0]["slots"][3]["profile_id"] == "p1"

    cfg, idx2 = vk.add_keypad_page(cfg, "日常")
    assert idx2 == 1
    assert cfg["pages"][1]["name"] == "日常"
    cfg = vk.rename_keypad_page(cfg, 1, "副本")
    assert cfg["pages"][1]["name"] == "副本"
    cfg, moved_idx = vk.move_keypad_page(cfg, 1, -1)
    assert moved_idx == 0
    assert cfg["pages"][0]["name"] == "副本"
    assert cfg["active_page_index"] == 0
    cfg = vk.delete_keypad_page(cfg, 0)
    assert len(cfg["pages"]) == 1
    # Last remaining page cannot be deleted.
    cfg_after = vk.delete_keypad_page(cfg, 0)
    assert len(cfg_after["pages"]) == 1


def test_resolve_slot_display_states(monkeypatch):
    vk, _ctrl = _load_keypad_modules(monkeypatch)
    names = {"p1": "重命名后的方案"}

    empty = vk.resolve_slot_display({"profile_id": "", "label": "", "accent": "default"}, names)
    assert empty["state"] == "empty"
    assert empty["display_text"] == "空位"

    live = vk.resolve_slot_display({"profile_id": "p1", "label": "", "accent": "blue"}, names)
    assert live["state"] == "ready"
    assert live["display_text"] == "重命名后的方案"

    aliased = vk.resolve_slot_display({"profile_id": "p1", "label": "日常", "accent": "green"}, names)
    assert aliased["display_text"] == "日常"
    assert "重命名后的方案" in aliased["tooltip"]

    missing = vk.resolve_slot_display({"profile_id": "gone", "label": "", "accent": "red"}, names)
    assert missing["state"] == "missing"
    assert "已删除" in missing["display_text"]


def test_controller_lifecycle_mutex_auto_hide_and_lock(monkeypatch):
    _vk, ctrl_mod = _load_keypad_modules(monkeypatch)
    fake_win_mod = types.ModuleType("fukua_rpa.ui.virtual_keypad_window")
    fake_win_mod.VirtualKeypadWindow = _FakeKeypadWindow
    fake_win_mod.default_keypad_size = lambda r, c, s=1.0: (c * 120, r * 80)
    monkeypatch.setitem(sys.modules, "fukua_rpa.ui.virtual_keypad_window", fake_win_mod)

    host = _StubHost(
        entries=[
            ("方案一", "id-1", {"tasks": [{"type": "wait"}]}),
            ("空方案", "id-empty", {"tasks": []}),
        ]
    )
    ctrl = ctrl_mod.VirtualKeypadController(host)

    assert ctrl.open_keypad() is True
    assert host.visible is False
    assert ctrl.is_open() is True
    window = ctrl._window
    assert window.visible is True
    assert ctrl.config()["pages"][0]["slots"][0]["profile_id"] == "id-1"
    assert ("persist_profiles_state", True) in host.calls

    # Empty slot click is a silent no-op.
    assert ctrl.trigger_slot(0, 7) is False

    # Empty profile shows toast and refuses launch.
    assert ctrl.trigger_slot(0, 1) is False
    assert any("暂无步骤" in msg for msg in window.toasts)

    # Normal slot launch validates, confirms with target profile_id, and launches.
    assert ctrl.trigger_slot(0, 0) is True
    assert ("confirm_loop_risks", "id-1") in host.calls
    assert ("launch", "id-1", "virtual_keypad", "page:0:slot:0") in host.calls
    assert ctrl.active_profile_id == "id-1"

    # Running mutex blocks new slot launches when script or clicker is active.
    host.run_controller.is_active = True
    window.toasts.clear()
    assert ctrl.trigger_slot(0, 0) is False
    assert any("正在运行" in msg for msg in window.toasts)
    assert ctrl.stop_running() is True
    assert ("stop_task",) in host.calls

    host._clicker_running = True
    window.toasts.clear()
    assert ctrl.trigger_slot(0, 0) is False
    assert ctrl.stop_running() is True
    assert ("stop_auto_clicker",) in host.calls

    # Auto-hide hides during run and restores when finished.
    ctrl.set_auto_hide_on_run(True)
    ctrl.on_run_started("virtual_keypad")
    assert window.visible is False
    assert ctrl.is_open() is True
    ctrl.on_run_finished()
    assert window.visible is True

    # Runtime lock blocks edits and drag-swaps.
    ctrl.set_runtime_locked(True)
    assert ctrl.bind_slot(0, 2, "id-1") is False
    assert ctrl.swap_slots(0, 0, 1) is False
    assert ctrl.clear_slot(0, 0) is False
    ctrl.set_runtime_locked(False)
    assert ctrl.swap_slots(0, 0, 1) is True
    assert ctrl.config()["pages"][0]["slots"][1]["profile_id"] == "id-1"

    # Window lock blocks drag-swaps.
    ctrl.set_locked(True)
    assert ctrl.swap_slots(0, 0, 1) is False
    ctrl.set_locked(False)

    # Returning to main closes keypad and restores main window.
    ctrl.return_to_main()
    assert ctrl.is_open() is False
    assert host.visible is True
    assert window.closed is True

    # Shutdown does NOT re-show main window.
    assert ctrl.open_keypad() is True
    assert host.visible is False
    ctrl.shutdown()
    assert ctrl.is_open() is False
    assert host.visible is False


@pytest.mark.skipif(not HAS_PYSIDE6, reason="PySide6 not installed")
def test_virtual_keypad_real_qt_window_and_editor_round_trip():
    app = QApplication.instance() or QApplication([])
    from fukua_rpa.ui.main_window import RPAWindow

    with tempfile.TemporaryDirectory() as temp_dir:
        with mock.patch("fukua_rpa.ui.main_window.get_base_dir", return_value=temp_dir):
            window = RPAWindow(defer_runtime=True)
        try:
            window.show()
            app.processEvents()
            assert hasattr(window, "virtual_keypad_btn")

            # Enter keypad mode: hides main window, opens floating always-on-top pad.
            window.virtual_keypad_btn.click()
            app.processEvents()
            assert window.isVisible() is False
            keypad = window.virtual_keypad_controller._window
            assert keypad is not None
            assert keypad.isVisible() is True
            flags = keypad.windowFlags()
            assert bool(flags & Qt.FramelessWindowHint)
            assert bool(flags & Qt.WindowStaysOnTopHint)
            assert bool(flags & Qt.Tool)
            assert bool(flags & Qt.WindowDoesNotAcceptFocus)
            assert len(keypad.slot_buttons) == 8
            assert keypad.page_tabs_host.isHidden() is True

            # Open editor dialog, add a page, switch to 2x3, save -> updates keypad.
            window.virtual_keypad_controller.open_editor_dialog()
            app.processEvents()
            editor = window.virtual_keypad_controller._editor_dialog
            assert editor is not None
            assert editor.isEnabled() is True

            # Runtime editing lock disables editor dialog and keypad edit button.
            window.execution_controller.set_runtime_editing_locked(True)
            app.processEvents()
            assert editor.isEnabled() is False
            assert keypad.edit_btn.isEnabled() is False
            window.execution_controller.set_runtime_editing_locked(False)
            app.processEvents()
            assert editor.isEnabled() is True
            assert keypad.edit_btn.isEnabled() is True

            editor._add_page()
            editor._apply_grid_size(2, 3)
            editor._save()
            app.processEvents()

            assert len(keypad.slot_buttons) == 6
            assert keypad.page_tabs_host.isHidden() is False
            assert window.virtual_keypad_controller.config()["active_page_index"] == 1

            # Mouse wheel switches back to page 0.
            wheel = QWheelEvent(
                QPointF(16, 16),
                QPointF(16, 16),
                QPoint(0, 0),
                QPoint(0, 120),
                Qt.NoButton,
                Qt.NoModifier,
                Qt.NoScrollPhase,
                False,
            )
            keypad.wheelEvent(wheel)
            app.processEvents()
            assert window.virtual_keypad_controller.config()["active_page_index"] == 0

            # Closing the keypad returns to the main window without quitting.
            keypad.close()
            app.processEvents()
            assert window.virtual_keypad_controller.is_open() is False
            assert window.isVisible() is True
        finally:
            window.virtual_keypad_controller.shutdown()
            window.close()
            app.processEvents()
            QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            app.processEvents()
