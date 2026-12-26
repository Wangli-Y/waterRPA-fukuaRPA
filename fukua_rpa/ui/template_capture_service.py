"""Reusable screen-template capture helpers shared by step rows and settings dialogs."""

from __future__ import annotations

import contextlib
import ctypes
import os
import time
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from ..profile_paths import managed_path_reference
from .lifecycle import safe_close, schedule_widget_callback, widget_is_alive
from .region_window_manager import region_window_manager


def _is_regular_window(widget) -> bool:
    """Return True for normal app windows/dialogs (excluding tooltips/popups)."""
    try:
        window_type = widget.windowFlags() & Qt.WindowType_Mask
    except (AttributeError, RuntimeError, TypeError):
        return False
    return window_type not in (Qt.ToolTip, Qt.Popup, Qt.SplashScreen)


def hide_app_windows_for_capture(exclude_widgets=()) -> list[tuple[Any, float]]:
    """Temporarily fade visible app windows out so targets underneath can be snipped."""
    app = QApplication.instance()
    if app is None:
        return []
    excluded = {id(w) for w in (exclude_widgets or ()) if w is not None}
    saved: list[tuple[Any, float]] = []
    for widget in list(app.topLevelWidgets()):
        if not widget_is_alive(widget):
            continue
        if id(widget) in excluded:
            continue
        if type(widget).__name__ == "RegionWindow":
            continue
        try:
            if (
                not widget.isVisible()
                or (hasattr(widget, "isMinimized") and widget.isMinimized())
                or not _is_regular_window(widget)
            ):
                continue
            opacity = float(widget.windowOpacity())
            if opacity <= 0.0:
                continue
            widget.setWindowOpacity(0.0)
            saved.append((widget, opacity))
        except RuntimeError:
            continue
    if saved:
        with contextlib.suppress(Exception):
            app.processEvents()
        with contextlib.suppress(Exception):
            ctypes.windll.dwmapi.DwmFlush()
    return saved


def restore_app_windows_after_capture(saved, raise_window=None) -> None:
    """Restore window opacities previously saved by hide_app_windows_for_capture."""
    for widget, opacity in list(saved or ()):
        if not widget_is_alive(widget):
            continue
        with contextlib.suppress(RuntimeError):
            widget.setWindowOpacity(float(opacity))
    if raise_window is not None and widget_is_alive(raise_window):
        with contextlib.suppress(RuntimeError):
            target = raise_window.window() if hasattr(raise_window, "window") else raise_window
            if target is None or not widget_is_alive(target):
                target = raise_window
            target.raise_()
            target.activateWindow()


def reserve_template_png_path(base_dir: str) -> str:
    """Atomically reserve a unique template PNG path under <base_dir>/templates."""
    template_dir = os.path.join(os.path.abspath(base_dir), "templates")
    os.makedirs(template_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    milliseconds = int(time.time() * 1000) % 1000
    path = os.path.join(template_dir, f"template_{stamp}_{milliseconds:03d}.png")
    # Atomically claim a unique file name with O_CREAT|O_EXCL instead of an
    # exists-then-write probe, which raced with the background writer (TOCTOU).
    reserved_fd = None
    suffix = 1
    for _ in range(1000):
        try:
            reserved_fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            path = os.path.join(
                template_dir,
                f"template_{stamp}_{milliseconds:03d}_{suffix}.png",
            )
            suffix += 1
    else:
        path = os.path.join(
            template_dir,
            f"template_{stamp}_{milliseconds:03d}_{time.time_ns()}.png",
        )
        reserved_fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(reserved_fd)
    return path


def write_captured_template_png(bbox, save_path: str, captured_image=None) -> None:
    """Persist a frozen QImage/PIL image, or fall back to live ImageGrab.grab."""
    if captured_image is not None:
        if hasattr(captured_image, "isNull") and hasattr(captured_image, "save"):
            if captured_image.isNull():
                raise ValueError("截图画面为空，请重新框选。")
            ok = captured_image.save(save_path, "PNG")
            if not ok:
                raise OSError("无法写入截图模板文件")
            return
        captured_image.save(save_path, "PNG")
        return
    from PIL import ImageGrab

    screenshot = ImageGrab.grab(bbox=bbox, all_screens=True)
    screenshot.save(save_path, "PNG")


class _TemplateSaveSignals(QObject):
    """Signals emitted by the background template-save task."""

    finished = Signal(str)
    failed = Signal(str)


class _TemplateSaveTask(QRunnable):
    """Save a cropped snapshot (or live capture fallback) to PNG off the UI thread."""

    def __init__(self, bbox, save_path: str, signals: _TemplateSaveSignals, captured_image=None):
        super().__init__()
        self.bbox = bbox
        self.save_path = save_path
        self.signals = signals
        self.captured_image = captured_image

    def run(self) -> None:
        try:
            write_captured_template_png(
                self.bbox,
                self.save_path,
                captured_image=self.captured_image,
            )
            self.signals.finished.emit(self.save_path)
        except Exception as exc:
            # Remove the pre-reserved empty placeholder on failure.
            with contextlib.suppress(OSError):
                os.remove(self.save_path)
            self.signals.failed.emit(str(exc))


class DialogTemplateCaptureSession:
    """Coordinate screen-template captures for settings dialogs and editors."""

    def __init__(self) -> None:
        self._windows: dict[Any, Any] = {}
        self._hidden: dict[Any, list[tuple[Any, float]]] = {}
        self._active_signals: set[_TemplateSaveSignals] = set()

    def _restore_hidden(self, key: Any, raise_window=None) -> None:
        saved = self._hidden.pop(key, None)
        if saved:
            restore_app_windows_after_capture(saved, raise_window=raise_window)

    def start(
        self,
        owner,
        key: Any,
        *,
        base_dir: str | None,
        on_saved,
        on_local_file=None,
        use_gray: bool = True,
    ):
        self.close(key)
        resolved_base_dir = base_dir
        if not resolved_base_dir:
            from ..paths import get_base_dir

            resolved_base_dir = get_base_dir()

        hidden = hide_app_windows_for_capture()
        self._hidden[key] = hidden
        selected_flag = {"used_fallback": False}

        def handle_local_file() -> None:
            self._restore_hidden(key, raise_window=owner)
            if on_local_file is not None and widget_is_alive(owner):
                on_local_file()

        def handle_selected(rect) -> None:
            win = self._windows.get(key)
            captured_image = getattr(win, "last_captured_image", None)
            has_frozen = captured_image is not None and not (
                hasattr(captured_image, "isNull") and captured_image.isNull()
            )
            physical_rect = tuple(int(value) for value in rect)
            if has_frozen:
                self._restore_hidden(key, raise_window=owner)
                self._save(
                    owner,
                    key,
                    physical_rect,
                    resolved_base_dir,
                    on_saved,
                    use_gray=use_gray,
                    captured_image=captured_image,
                    restore_on_complete=False,
                )
            else:
                selected_flag["used_fallback"] = True
                if win is not None:
                    with contextlib.suppress(RuntimeError):
                        win.hide()
                schedule_widget_callback(
                    owner,
                    120,
                    lambda host, sel=physical_rect: self._save(
                        host,
                        key,
                        sel,
                        resolved_base_dir,
                        on_saved,
                        use_gray=use_gray,
                        captured_image=None,
                        restore_on_complete=True,
                    ),
                )

        try:
            window = region_window_manager.open(
                host=owner,
                key=key,
                purpose="template",
                on_selected=handle_selected,
                allow_local_file=bool(on_local_file),
                on_local_file=handle_local_file if on_local_file else None,
            )
        except Exception:
            self._restore_hidden(key, raise_window=owner)
            raise

        self._windows[key] = window
        with contextlib.suppress(RuntimeError):
            window.setToolTip("框选要识别的屏幕目标；右键取消")
        def handle_destroyed(*_args, k=key, current=window) -> None:
            if self._windows.get(k) is not current:
                return
            self._windows.pop(k, None)
            if not selected_flag["used_fallback"]:
                self._restore_hidden(k, raise_window=owner)

        window.destroyed.connect(handle_destroyed)
        return window

    def _save(
        self,
        owner,
        key: Any,
        rect: tuple[int, int, int, int],
        base_dir: str,
        on_saved,
        *,
        use_gray: bool,
        captured_image=None,
        restore_on_complete: bool = False,
    ) -> None:
        try:
            x, y, width, height = (int(value) for value in rect)
            if width < 3 or height < 3:
                raise ValueError("框选区域太小，请重新框选稍大的目标。")
            path = reserve_template_png_path(base_dir)
            signals = _TemplateSaveSignals()
            self._active_signals.add(signals)

            def on_done(saved_path: str) -> None:
                self._active_signals.discard(signals)
                if restore_on_complete:
                    self._restore_hidden(key, raise_window=owner)
                if not widget_is_alive(owner):
                    return
                try:
                    from ..vision.core import template_detail_status

                    valid, reason = template_detail_status(saved_path, use_gray)
                    if not valid:
                        with contextlib.suppress(OSError):
                            os.remove(saved_path)
                        raise ValueError(reason)
                    reference = managed_path_reference(saved_path, base_dir)
                    on_saved(reference)
                except Exception as error:
                    QMessageBox.warning(owner, "模板保存失败", str(error))

            def on_failed(message: str) -> None:
                self._active_signals.discard(signals)
                if restore_on_complete:
                    self._restore_hidden(key, raise_window=owner)
                if widget_is_alive(owner):
                    QMessageBox.warning(owner, "模板保存失败", message)

            signals.finished.connect(on_done)
            signals.failed.connect(on_failed)
            task = _TemplateSaveTask(
                (x, y, x + width, y + height),
                path,
                signals,
                captured_image=captured_image,
            )
            QThreadPool.globalInstance().start(task)
        except Exception as error:
            if restore_on_complete:
                self._restore_hidden(key, raise_window=owner)
            if widget_is_alive(owner):
                QMessageBox.warning(owner, "模板保存失败", str(error))

    def close(self, key: Any) -> None:
        win = self._windows.pop(key, None)
        safe_close(win)
        self._restore_hidden(key)

    def close_all(self) -> None:
        keys = set(self._windows) | set(self._hidden)
        for key in list(keys):
            self.close(key)
