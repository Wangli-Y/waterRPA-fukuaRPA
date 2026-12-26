"""Screen-template capture coordination for a workflow step row."""

import contextlib
import os
from functools import partial

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtWidgets import QMessageBox

from ...profile_paths import managed_path_reference
from ...task_model import config_bool
from ..lifecycle import safe_close, schedule_widget_callback, widget_is_alive
from ..region_window_manager import region_window_manager
from ..template_capture_service import (
    hide_app_windows_for_capture,
    reserve_template_png_path,
    restore_app_windows_after_capture,
    write_captured_template_png,
)


class _CaptureSignals(QObject):
    """Signals emitted by the background capture task."""

    finished = Signal(str)  # 成功时发出保存路径
    failed = Signal(str)  # 失败时发出错误信息


class _CaptureTask(QRunnable):
    """Runs PNG encoding (or live ImageGrab fallback) off the UI thread."""

    def __init__(self, bbox, save_path, signals, captured_image=None):
        super().__init__()
        self.bbox = bbox
        self.save_path = save_path
        self.signals = signals
        self.captured_image = captured_image

    def run(self):
        try:
            write_captured_template_png(
                self.bbox,
                self.save_path,
                captured_image=self.captured_image,
            )
            self.signals.finished.emit(self.save_path)
        except Exception as exc:
            # The save path was pre-reserved with O_EXCL; remove the empty
            # placeholder so a failed capture does not leave a 0-byte file.
            with contextlib.suppress(OSError):
                os.remove(self.save_path)
            self.signals.failed.emit(str(exc))


class TemplateCaptureController:
    def __init__(self, row):
        self.row = row
        # Hold strong references to background capture signal objects for the
        # whole async lifetime; otherwise Python GC collects the QObject before
        # finished/failed signals fire.
        self._active_signals = None
        self._active_signals_set = set()
        self._capture_in_progress = False
        self._awaiting_delayed_save = False
        self._hidden_windows = []
        self._pending_step_id = ""
        self._pending_use_gray = True

    def is_capture_in_progress(self) -> bool:
        if (
            self._capture_in_progress
            or self._awaiting_delayed_save
            or bool(self._active_signals_set)
            or self._active_signals is not None
        ):
            return True
        window = getattr(self.row, "template_region_window", None)
        if window is not None:
            try:
                return bool(window.isVisible())
            except RuntimeError:
                return False
        return False

    def _restore_hidden_windows(self, raise_owner=True):
        saved = self._hidden_windows
        self._hidden_windows = []
        if not saved:
            return
        raise_window = None
        if raise_owner and widget_is_alive(self.row):
            with contextlib.suppress(RuntimeError):
                raise_window = self.row.window()
        restore_app_windows_after_capture(saved, raise_window=raise_window)

    def _notify_row_idle(self):
        notify = getattr(self.row, "_notify_external_tool_closed", None)
        if callable(notify) and widget_is_alive(self.row):
            notify()

    def _current_use_gray(self, main_window=None) -> bool:
        host = self.row
        use_gray = True
        if config_bool(host.custom_data.get("custom_en", False)):
            use_gray = config_bool(host.custom_data.get("custom_gray", True))
        elif widget_is_alive(main_window) and hasattr(main_window, "gray_chk"):
            use_gray = bool(main_window.gray_chk.isChecked())
        return use_gray

    def cancel(self):
        self._awaiting_delayed_save = False
        self._capture_in_progress = False
        window = getattr(self.row, "template_region_window", None)
        self.row.template_region_window = None
        region_window_manager.close(self.row, "template")
        safe_close(window)
        self._restore_hidden_windows(raise_owner=True)
        self._notify_row_idle()

    def start(self, *, allow_local_file=True):
        host = self.row
        if host.type_combo.currentText() not in (
            "左键单击",
            "左键双击",
            "右键单击",
            "鼠标悬停",
        ):
            return
        window = region_window_manager.get(host, "template")
        if window is not None:
            try:
                if window.isVisible():
                    window.raise_()
                    window.activateWindow()
                    return
            except RuntimeError:
                pass
        parent_item = getattr(host, "parent_item", None)
        if widget_is_alive(parent_item):
            try:
                task_list = parent_item.listWidget()
            except RuntimeError:
                task_list = None
            mark = getattr(task_list, "mark_row_active", None)
            if callable(mark):
                mark(parent_item)
        self._pending_step_id = str((host.custom_data or {}).get("step_id", "") or "")
        self._capture_in_progress = True
        self._awaiting_delayed_save = False
        self._hidden_windows = hide_app_windows_for_capture()
        try:
            window = region_window_manager.open(
                host=host,
                key="template",
                purpose="template",
                on_selected=host.on_template_region_selected,
                allow_local_file=allow_local_file,
                on_local_file=self._on_local_file_requested,
            )
        except Exception:
            self._capture_in_progress = False
            self._restore_hidden_windows(raise_owner=True)
            self._notify_row_idle()
            raise
        host.template_region_window = window
        window.setToolTip("框选要识别的屏幕目标；右键取消")
        window.destroyed.connect(partial(self.clear_window, window))

    def _on_local_file_requested(self):
        self._awaiting_delayed_save = False
        try:
            self._restore_hidden_windows(raise_owner=True)
            if widget_is_alive(self.row):
                self.row.select_file()
        finally:
            self._capture_in_progress = False
            self._notify_row_idle()

    def clear_window(self, expected_window=None, *_args):
        """Clear the region window reference, with identity check when provided."""
        if expected_window is not None and getattr(self.row, "template_region_window", None) is not expected_window:
            return
        self.row.template_region_window = None
        if not self._awaiting_delayed_save:
            self._restore_hidden_windows(raise_owner=True)
        if not self._active_signals_set and not self._awaiting_delayed_save:
            self._capture_in_progress = False
            self._notify_row_idle()

    def on_region_selected(self, rect):
        host = self.row
        window = getattr(host, "template_region_window", None)
        captured_image = getattr(window, "last_captured_image", None)
        has_frozen = captured_image is not None and not (
            hasattr(captured_image, "isNull") and captured_image.isNull()
        )
        physical_rect = tuple(int(value) for value in rect)
        if has_frozen:
            self._restore_hidden_windows(raise_owner=True)
            self.save(physical_rect, captured_image=captured_image)
            return
        self._awaiting_delayed_save = True
        if window is not None:
            with contextlib.suppress(RuntimeError):
                window.hide()
        schedule_widget_callback(
            host,
            120,
            lambda owner, selected=physical_rect: owner.save_template_capture(selected),
        )

    def save(self, rect, captured_image=None):
        host = self.row
        self._awaiting_delayed_save = False
        self._capture_in_progress = True
        main_window = host.window() if widget_is_alive(host) else None
        try:
            x, y, width, height = (int(value) for value in rect)
            if width < 3 or height < 3:
                raise ValueError("框选区域太小，请重新框选稍大的目标。")

            base_dir = getattr(main_window, "base_dir", None)
            if not base_dir:
                from ...paths import get_base_dir

                base_dir = get_base_dir()
            path = reserve_template_png_path(base_dir)
            self._pending_use_gray = self._current_use_gray(main_window)
            if not self._pending_step_id:
                self._pending_step_id = str(
                    (getattr(host, "custom_data", None) or {}).get("step_id", "") or ""
                )

            host.setToolTip("正在截图...")
            signals = _CaptureSignals()
            self._active_signals = signals
            self._active_signals_set.add(signals)
            signals.finished.connect(
                lambda saved_path, sig=signals: self._on_capture_done(
                    saved_path, main_window, base_dir, signals=sig
                )
            )
            signals.failed.connect(
                lambda message, sig=signals: self._on_capture_failed(
                    message, signals=sig
                )
            )
            task = _CaptureTask(
                (x, y, x + width, y + height),
                path,
                signals,
                captured_image=captured_image,
            )
            QThreadPool.globalInstance().start(task)
        except Exception as error:
            self._capture_in_progress = False
            self._restore_hidden_windows(raise_owner=True)
            dialog_parent = main_window if widget_is_alive(main_window) else host
            if widget_is_alive(dialog_parent):
                QMessageBox.warning(dialog_parent, "模板保存失败", str(error))
            self._notify_row_idle()

    @staticmethod
    def _commit_by_step_id(main_window, step_id, reference) -> bool:
        if not (step_id and widget_is_alive(main_window)):
            return False
        snapshot_fn = getattr(main_window, "snapshot_tasks", None)
        apply_fn = getattr(main_window, "apply_task_snapshot_changes", None)
        if not (callable(snapshot_fn) and callable(apply_fn)):
            return False
        tasks = snapshot_fn()
        if not isinstance(tasks, list):
            return False
        updated = False
        for task in tasks:
            if isinstance(task, dict) and str(task.get("step_id", "") or "") == step_id:
                task["value"] = reference
                updated = True
                break
        if not updated:
            return False
        apply_fn(tasks, "快捷截图模板")
        return True

    def _on_capture_done(self, path, main_window, base_dir, signals=None):
        """Post-capture validation and UI update (runs on UI thread via signal)."""
        if signals is not None:
            self._active_signals_set.discard(signals)
        if signals is None or self._active_signals is signals:
            self._active_signals = None
        self._capture_in_progress = bool(self._active_signals_set)
        self._restore_hidden_windows(raise_owner=True)
        host = self.row
        if not widget_is_alive(host):
            if self._pending_step_id and widget_is_alive(main_window) and os.path.isfile(path):
                try:
                    from ...vision.core import template_detail_status

                    valid, reason = template_detail_status(path, self._pending_use_gray)
                    if not valid:
                        with contextlib.suppress(OSError):
                            os.remove(path)
                        raise ValueError(reason)
                    reference = managed_path_reference(path, base_dir)
                    self._commit_by_step_id(main_window, self._pending_step_id, reference)
                except Exception as error:
                    QMessageBox.warning(main_window, "模板保存失败", str(error))
            return
        try:
            host.setToolTip("")
            from ...vision.core import template_detail_status

            use_gray = self._current_use_gray(main_window)
            valid, reason = template_detail_status(path, use_gray)
            if not valid:
                with contextlib.suppress(OSError):
                    os.remove(path)
                raise ValueError(reason)

            reference = managed_path_reference(path, base_dir)
            host.commit_external_edit(
                "快捷截图模板",
                lambda: host.value_input.setText(reference),
            )
        except Exception as error:
            dialog_parent = main_window if widget_is_alive(main_window) else host
            QMessageBox.warning(dialog_parent, "模板保存失败", str(error))
        finally:
            self._notify_row_idle()

    def _on_capture_failed(self, message, signals=None):
        """Handle background capture failure (runs on UI thread via signal)."""
        if signals is not None:
            self._active_signals_set.discard(signals)
        if signals is None or self._active_signals is signals:
            self._active_signals = None
        self._capture_in_progress = bool(self._active_signals_set)
        self._restore_hidden_windows(raise_owner=True)
        host = self.row
        if not widget_is_alive(host):
            return
        host.setToolTip("")
        main_window = host.window()
        dialog_parent = main_window if widget_is_alive(main_window) else host
        QMessageBox.warning(dialog_parent, "模板保存失败", message)
        self._notify_row_idle()

