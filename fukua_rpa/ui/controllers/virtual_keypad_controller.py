# pyright: reportAttributeAccessIssue=false
"""Floating virtual profile keypad controller backed by the single main runner."""

from __future__ import annotations

import contextlib
import copy
import uuid
import weakref
from typing import TYPE_CHECKING, Any

from ...virtual_keypad import (
    MAX_KEYPAD_LABEL_LEN,
    default_virtual_keypad_config,
    empty_slot,
    normalize_accent,
    normalize_geometry,
    normalize_virtual_keypad_config,
    serialize_virtual_keypad_config,
    swap_page_slots,
)

if TYPE_CHECKING:
    from .host_view import HostView

_CONFIG_KEY = "virtual_keypad/config_json"


class VirtualKeypadController:
    """Coordinate the floating virtual macro-pad without spawning another process."""

    def __init__(self, host: HostView):
        self._host_ref = weakref.ref(host)
        self._window: Any = None
        self._editor_dialog: Any = None
        self._is_open = False
        self._hidden_for_run = False
        self._shutting_down = False
        self._runtime_locked = False
        self._pending_profile_id = ""
        self.active_profile_id = ""

        raw_value = host.settings.value(_CONFIG_KEY, "")
        self._has_saved_config = bool(str(raw_value or "").strip())
        self._config = normalize_virtual_keypad_config(raw_value)

    @property
    def host(self) -> HostView:
        host = self._host_ref()
        if host is None:
            raise RuntimeError("按键面板所属窗口已销毁")
        return host

    def is_open(self) -> bool:
        """Return True while keypad mode is active (even while auto-hidden for a run)."""
        return bool(self._is_open)

    def visible_window(self) -> Any:
        """Return the floating keypad widget if it exists and is currently visible."""
        window = self._window
        if window is None:
            return None
        try:
            return window if window.isVisible() else None
        except RuntimeError:
            self._window = None
            return None

    def config(self) -> dict[str, Any]:
        """Return a deep normalized copy of the keypad configuration."""
        return normalize_virtual_keypad_config(copy.deepcopy(self._config))

    def ordered_profile_entries(self) -> list[tuple[str, str]]:
        """Return live ``(profile_name, profile_id)`` entries in display order."""
        model = self.host.profile_model
        profiles = getattr(model, "profiles", None) or {}
        return [
            (str(name), str((cfg or {}).get("profile_id", "")))
            for name, cfg in profiles.items()
        ]

    def _profile_names_by_id(self) -> dict[str, str]:
        return {
            profile_id: name
            for name, profile_id in self.ordered_profile_entries()
            if profile_id
        }

    def _ensure_initial_config(self) -> None:
        if self._has_saved_config:
            return
        profile_ids = [
            profile_id
            for _name, profile_id in self.ordered_profile_entries()
            if profile_id
        ]
        self._config = default_virtual_keypad_config(profile_ids)
        self._has_saved_config = True
        self._persist_config()

    def _persist_config(self) -> None:
        host = self._host_ref()
        if host is None:
            return
        host.settings.setValue(_CONFIG_KEY, serialize_virtual_keypad_config(self._config))
        host.settings.sync()

    def _is_running(self) -> bool:
        host = self._host_ref()
        if host is None:
            return False
        run_controller = getattr(host, "run_controller", None)
        if getattr(run_controller, "is_active", False):
            return True
        checker = getattr(host, "auto_clicker_is_running", None)
        return bool(callable(checker) and checker() is True)

    def _refresh_window(self) -> None:
        window = self._window
        if window is None:
            return
        try:
            window.apply_state(
                self.config(),
                self._profile_names_by_id(),
                running=self._is_running(),
                active_profile_id=self.active_profile_id,
                runtime_locked=self._runtime_locked,
            )
        except RuntimeError:
            self._window = None

    def show_toast(self, message: str) -> None:
        """Show a lightweight non-blocking notice inside the floating keypad."""
        window = self._window
        if window is None:
            return
        with contextlib.suppress(RuntimeError):
            window.show_toast(message)

    def _apply_window_geometry(self, window: Any, default_size_fn: Any) -> None:
        host = self.host
        scale = float(getattr(host, "ui_scale", 1.0) or 1.0)
        default_w, default_h = default_size_fn(
            int(self._config["rows"]), int(self._config["cols"]), scale
        )
        saved = normalize_geometry(self._config.get("geometry"))
        x, y, width, height = (
            (saved["x"], saved["y"], saved["width"], saved["height"])
            if saved is not None
            else (0, 0, default_w, default_h)
        )
        try:
            from PySide6.QtCore import QRect
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            screens = app.screens() if app is not None else []
            target_screen = None
            if saved is not None and screens:
                saved_rect = QRect(x, y, width, height)
                for screen in screens:
                    if screen.availableGeometry().intersects(saved_rect):
                        target_screen = screen
                        break
            if target_screen is None and app is not None:
                target_screen = app.primaryScreen()
            if target_screen is not None:
                avail = target_screen.availableGeometry()
                width = min(width, max(120, avail.width()))
                height = min(height, max(80, avail.height()))
                if saved is None:
                    x = avail.x() + max(0, (avail.width() - width) // 2)
                    y = avail.y() + max(0, (avail.height() - height) // 2)
                else:
                    x = max(avail.left(), min(x, avail.right() - width + 1))
                    y = max(avail.top(), min(y, avail.bottom() - height + 1))
        except Exception:
            pass
        window.setGeometry(x, y, width, height)

    def _capture_window_geometry(self) -> None:
        window = self._window
        if window is None:
            return
        try:
            if not window.isVisible():
                return
            rect = window.geometry()
            geom = normalize_geometry(
                {
                    "x": rect.x(),
                    "y": rect.y(),
                    "width": rect.width(),
                    "height": rect.height(),
                }
            )
        except RuntimeError:
            self._window = None
            return
        if geom is not None and geom != self._config.get("geometry"):
            self._config["geometry"] = geom
            self._persist_config()

    def open_keypad(self) -> bool:
        """Hide the main window and enter floating virtual keypad mode."""
        from ..virtual_keypad_window import VirtualKeypadWindow, default_keypad_size

        host = self.host
        if not getattr(host, "is_switching_profile", False) and not self._runtime_locked:
            persist = getattr(host, "persist_profiles_state", None)
            if callable(persist):
                with contextlib.suppress(Exception):
                    persist(force=True)

        self._ensure_initial_config()
        if self._window is None:
            window = VirtualKeypadWindow(self)
            self._window = window
            destroyed = getattr(window, "destroyed", None)
            if destroyed is not None:
                destroyed.connect(
                    lambda *_args, current=window: setattr(
                        self,
                        "_window",
                        None if self._window is current else self._window,
                    )
                )
        else:
            window = self._window

        apply_scale = getattr(host, "apply_ui_scale_to_widget", None)
        if callable(apply_scale):
            with contextlib.suppress(Exception):
                apply_scale(window)

        self._is_open = True
        self._hidden_for_run = False
        self._refresh_window()
        self._apply_window_geometry(window, default_keypad_size)
        host.hide()
        window.show()
        return True

    def return_to_main(self) -> None:
        """Leave floating keypad mode and bring back the main editor window."""
        self._capture_window_geometry()
        editor = self._editor_dialog
        self._editor_dialog = None
        if editor is not None:
            with contextlib.suppress(RuntimeError):
                editor.close()

        self._is_open = False
        self._hidden_for_run = False
        window = self._window
        self._window = None
        if window is not None:
            with contextlib.suppress(RuntimeError):
                close_fn = getattr(window, "close_for_host", None)
                if callable(close_fn):
                    close_fn()
                else:
                    window.close()

        if self._shutting_down:
            return
        host = self._host_ref()
        if host is None:
            return
        is_min = getattr(host, "isMinimized", None)
        if callable(is_min) and is_min():
            host.showNormal()
        else:
            host.show()
        host.raise_()
        host.activateWindow()

    def trigger_slot(self, page_index: int, slot_index: int) -> bool:
        """Validate and launch the profile bound to ``(page_index, slot_index)``."""
        pages = self._config.get("pages", [])
        if not 0 <= page_index < len(pages):
            return False
        slots = pages[page_index].get("slots", [])
        if not 0 <= slot_index < len(slots):
            return False
        profile_id = str(slots[slot_index].get("profile_id", "") or "")
        if not profile_id:
            return False

        host = self.host
        if not getattr(host, "runtime_ready", False):
            self.show_toast("运行环境初始化中，请稍候")
            return False

        exec_controller = getattr(host, "execution_controller", None)
        blocked = bool(
            getattr(host.run_controller, "is_active", False)
            or host.auto_clicker_is_running()
            or (
                exec_controller is not None
                and callable(getattr(exec_controller, "is_launch_blocked", None))
                and exec_controller.is_launch_blocked()
            )
        )
        if blocked:
            self.show_toast("已有方案或连点器正在运行，请先点击停止或按 F10")
            return False

        model = host.profile_model
        name = model.find_by_id(profile_id)
        cfg = model.get_config_by_id(profile_id)
        if not name or not cfg:
            self._refresh_window()
            self.show_toast("该按键绑定的方案已删除，请右键重新绑定")
            return False

        raw_tasks = cfg.get("tasks", [])
        filter_fn = getattr(host, "tasks_for_current_settings_mode", None)
        tasks = filter_fn(raw_tasks) if callable(filter_fn) else raw_tasks
        if not tasks:
            self.show_toast(f"方案「{name}」暂无步骤，无法运行")
            return False

        error = host.workflow_review_controller.validate_tasks(tasks, cfg)
        if error:
            host.show_warning_message(f"方案“{name}”无法启动", error)
            return False

        if not host.workflow_review_controller.confirm_loop_risks(
            tasks, cfg, profile_id=profile_id
        ):
            return False

        self._pending_profile_id = profile_id
        try:
            started = bool(
                host.execution_controller.prepare_and_launch_profile(
                    profile_id,
                    "virtual_keypad",
                    f"page:{page_index}:slot:{slot_index}",
                    uuid.uuid4().hex,
                    None,
                )
            )
        finally:
            self._pending_profile_id = ""

        if started:
            self.active_profile_id = profile_id
            self._refresh_window()
        else:
            self.on_run_finished()
        return started

    def stop_running(self) -> bool:
        """Stop the currently running script or standalone auto-clicker."""
        host = self.host
        if getattr(host.run_controller, "is_active", False):
            host.stop_task()
            self.show_toast("正在停止当前方案...")
            return True
        if host.auto_clicker_is_running():
            host.stop_auto_clicker()
            self.show_toast("已停止连点器")
            return True
        return False

    def on_run_started(self, source: str = "") -> None:
        """Highlight running key and optionally auto-hide keypad while running."""
        del source
        if self._pending_profile_id:
            self.active_profile_id = self._pending_profile_id
        if self._is_open and self._config.get("auto_hide_on_run") and self._window is not None:
            self._capture_window_geometry()
            self._hidden_for_run = True
            with contextlib.suppress(RuntimeError):
                self._window.hide()
            return
        self._refresh_window()

    def on_run_finished(self) -> None:
        """Clear running state and restore the keypad if it auto-hid for the run."""
        self.active_profile_id = ""
        self._pending_profile_id = ""
        if (
            self._is_open
            and self._hidden_for_run
            and self._window is not None
            and not self._shutting_down
        ):
            self._hidden_for_run = False
            with contextlib.suppress(RuntimeError):
                self._window.show()
        self._refresh_window()

    def set_runtime_locked(self, locked: bool) -> None:
        """Toggle runtime editing lock on keypad controls without disabling Stop."""
        self._runtime_locked = bool(locked)
        self._refresh_window()

    def on_profiles_changed(self) -> None:
        """Sync live profile names, deleted states, and any open editor dialog."""
        self._refresh_window()
        editor = self._editor_dialog
        if editor is not None:
            try:
                editor.refresh_profiles()
            except RuntimeError:
                self._editor_dialog = None

    def _guard_editable(self) -> bool:
        if self._runtime_locked:
            self.show_toast("脚本运行期间不可修改按键编排")
            return False
        return True

    def set_active_page(self, page_index: int) -> None:
        pages = self._config.get("pages", [])
        if not 0 <= page_index < len(pages):
            return
        if self._config["active_page_index"] == page_index:
            return
        self._config["active_page_index"] = page_index
        self._has_saved_config = True
        self._persist_config()
        self._refresh_window()

    def step_page(self, delta: int) -> None:
        pages = self._config.get("pages", [])
        if len(pages) <= 1 or delta == 0:
            return
        target = (self._config["active_page_index"] + (1 if delta > 0 else -1)) % len(pages)
        self.set_active_page(target)

    def bind_slot(self, page_index: int, slot_index: int, profile_id: str) -> bool:
        if not self._guard_editable():
            return False
        pages = self._config.get("pages", [])
        if not 0 <= page_index < len(pages):
            return False
        slots = pages[page_index].get("slots", [])
        if not 0 <= slot_index < len(slots):
            return False
        slots[slot_index]["profile_id"] = str(profile_id or "").strip()[:128]
        self._has_saved_config = True
        self._persist_config()
        self._refresh_window()
        return True

    def set_slot_label(self, page_index: int, slot_index: int, label: str) -> bool:
        if not self._guard_editable():
            return False
        pages = self._config.get("pages", [])
        if not 0 <= page_index < len(pages):
            return False
        slots = pages[page_index].get("slots", [])
        if not 0 <= slot_index < len(slots):
            return False
        slots[slot_index]["label"] = str(label or "").strip()[:MAX_KEYPAD_LABEL_LEN]
        self._has_saved_config = True
        self._persist_config()
        self._refresh_window()
        return True

    def set_slot_accent(self, page_index: int, slot_index: int, accent: str) -> bool:
        if not self._guard_editable():
            return False
        pages = self._config.get("pages", [])
        if not 0 <= page_index < len(pages):
            return False
        slots = pages[page_index].get("slots", [])
        if not 0 <= slot_index < len(slots):
            return False
        slots[slot_index]["accent"] = normalize_accent(accent)
        self._has_saved_config = True
        self._persist_config()
        self._refresh_window()
        return True

    def clear_slot(self, page_index: int, slot_index: int) -> bool:
        if not self._guard_editable():
            return False
        pages = self._config.get("pages", [])
        if not 0 <= page_index < len(pages):
            return False
        slots = pages[page_index].get("slots", [])
        if not 0 <= slot_index < len(slots):
            return False
        slots[slot_index] = empty_slot()
        self._has_saved_config = True
        self._persist_config()
        self._refresh_window()
        return True

    def swap_slots(self, page_index: int, index_a: int, index_b: int) -> bool:
        if not self._guard_editable():
            return False
        if self._config.get("locked"):
            return False
        updated = swap_page_slots(self._config, page_index, index_a, index_b)
        if updated == self._config:
            return False
        self._config = updated
        self._has_saved_config = True
        self._persist_config()
        self._refresh_window()
        return True

    def set_auto_hide_on_run(self, enabled: bool) -> None:
        self._config["auto_hide_on_run"] = bool(enabled)
        self._has_saved_config = True
        self._persist_config()
        self._refresh_window()

    def set_locked(self, locked: bool) -> None:
        self._config["locked"] = bool(locked)
        self._has_saved_config = True
        self._persist_config()
        self._refresh_window()

    def save_geometry(self, x: int, y: int, width: int, height: int) -> None:
        geom = normalize_geometry(
            {"x": x, "y": y, "width": width, "height": height}
        )
        if geom is None or geom == self._config.get("geometry"):
            return
        self._config["geometry"] = geom
        self._has_saved_config = True
        self._persist_config()

    def apply_editor_config(self, new_config: object) -> None:
        normalized = normalize_virtual_keypad_config(new_config)
        if normalized.get("geometry") is None and self._config.get("geometry") is not None:
            normalized["geometry"] = copy.deepcopy(self._config["geometry"])
        self._config = normalized
        self._has_saved_config = True
        self._persist_config()
        self._refresh_window()

    def open_editor_dialog(self) -> None:
        """Open the dedicated configuration dialog for grid, pages, and slots."""
        if not self._guard_editable():
            return
        from ..virtual_keypad_editor_dialog import VirtualKeypadEditorDialog

        previous = self._editor_dialog
        if previous is not None:
            with contextlib.suppress(RuntimeError):
                previous.close()
        dialog = VirtualKeypadEditorDialog(self.host, self.config())
        self._editor_dialog = dialog
        dialog.saved.connect(self.apply_editor_config)
        dialog.destroyed.connect(
            lambda *_args, current=dialog: setattr(
                self,
                "_editor_dialog",
                None if self._editor_dialog is current else self._editor_dialog,
            )
        )
        apply_scale = getattr(self.host, "apply_ui_scale_to_widget", None)
        if callable(apply_scale):
            with contextlib.suppress(Exception):
                apply_scale(dialog)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def shutdown(self) -> None:
        """Persist geometry and tear down keypad windows without restoring host."""
        self._shutting_down = True
        self._capture_window_geometry()
        editor = self._editor_dialog
        self._editor_dialog = None
        if editor is not None:
            with contextlib.suppress(RuntimeError):
                editor.close()
        window = self._window
        self._window = None
        self._is_open = False
        self._hidden_for_run = False
        if window is not None:
            with contextlib.suppress(RuntimeError):
                close_fn = getattr(window, "close_for_host", None)
                if callable(close_fn):
                    close_fn()
                else:
                    window.close()
