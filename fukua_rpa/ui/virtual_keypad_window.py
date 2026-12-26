# pyright: reportAttributeAccessIssue=false, reportArgumentType=false
"""Frameless always-on-top floating virtual keypad window."""

from __future__ import annotations

import contextlib
import ctypes
import sys

from PySide6.QtCore import QMimeData, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizeGrip,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..virtual_keypad import (
    KEYPAD_ACCENT_OPTIONS,
    MAX_KEYPAD_LABEL_LEN,
    resolve_slot_display,
)

CARD_MARGIN_H = 10
CARD_MARGIN_V = 8
CARD_SPACING = 6
BAR_MARGIN_H = 4
BAR_MARGIN_V = 2
BAR_SPACING = 4
GRID_SPACING = 8
FOOTER_SPACING = 4
SLOT_PADDING_H = 8
SLOT_PADDING_V = 6
SLOT_INNER_SPACING = 2
SLOT_MIN_WIDTH = 92
SLOT_MIN_HEIGHT = 56
TOAST_DURATION_MS = 2400
PULSE_INTERVAL_MS = 550
GEOMETRY_SAVE_DELAY_MS = 300
DEFAULT_SLOT_CELL_W = 128
DEFAULT_SLOT_CELL_H = 82
DEFAULT_WINDOW_CHROME_W = 36
DEFAULT_WINDOW_CHROME_H = 56
SLOT_DRAG_MIME = "application/x-fukua-keypad-slot"

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def _apply_win32_no_activate(widget: QWidget) -> None:
    """Prevent clicking floating keypad buttons from stealing foreground focus."""
    if sys.platform != "win32":
        return
    with contextlib.suppress(Exception):
        hwnd = int(widget.winId())
        if not hwnd:
            return
        user32 = ctypes.windll.user32
        get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_long.restype = ctypes.c_ssize_t
        set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        set_long.restype = ctypes.c_ssize_t
        style_value = int(get_long(hwnd, GWL_EXSTYLE))
        if not (style_value & WS_EX_NOACTIVATE):
            set_long(hwnd, GWL_EXSTYLE, style_value | WS_EX_NOACTIVATE)


def default_keypad_size(rows: int, cols: int, scale: float = 1.0) -> tuple[int, int]:
    """Compute a comfortable initial floating card size for rows × cols."""
    factor = max(0.75, min(1.8, float(scale or 1.0)))
    width = int(round((cols * DEFAULT_SLOT_CELL_W + DEFAULT_WINDOW_CHROME_W) * factor))
    height = int(round((rows * DEFAULT_SLOT_CELL_H + DEFAULT_WINDOW_CHROME_H) * factor))
    return max(SLOT_MIN_WIDTH * cols + CARD_MARGIN_H * 2, width), max(
        SLOT_MIN_HEIGHT * rows + DEFAULT_WINDOW_CHROME_H, height
    )


class VirtualKeypadSlotButton(QPushButton):
    """Single tactile button bound to one slot on the current keypad page."""

    slotActivated = Signal(int)
    slotSwapRequested = Signal(int, int)
    slotContextRequested = Signal(int, QPoint)

    def __init__(self, slot_index: int, parent: QWidget | None = None):
        super().__init__("", parent)
        self.slot_index = int(slot_index)
        self._locked = False
        self._runtime_locked = False
        self._drag_origin: QPoint | None = None
        self._drag_started = False
        self._slot_state = "empty"

        self.setFocusPolicy(Qt.NoFocus)
        self.setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(SLOT_MIN_WIDTH, SLOT_MIN_HEIGHT)
        self.setProperty("keypadSlot", "true")
        self.setProperty("keypadEmpty", "true")
        self.setProperty("keypadMissing", "false")
        self.setProperty("keypadAccent", "default")
        self.setProperty("keypadRunning", "false")
        self.setProperty("keypadPulse", "false")
        self.setProperty("keypadDropTarget", "false")

        inner = QVBoxLayout(self)
        inner.setContentsMargins(
            SLOT_PADDING_H, SLOT_PADDING_V, SLOT_PADDING_H, SLOT_PADDING_V
        )
        inner.setSpacing(SLOT_INNER_SPACING)
        inner.addStretch(1)

        self.title_label = QLabel("空位", self)
        self.title_label.setObjectName("virtualKeypadSlotTitle")
        self.title_label.setAlignment(Qt.AlignCenter)
        self.title_label.setWordWrap(True)
        self.title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        inner.addWidget(self.title_label)

        self.badge_label = QLabel("", self)
        self.badge_label.setObjectName("virtualKeypadSlotBadge")
        self.badge_label.setAlignment(Qt.AlignCenter)
        self.badge_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.badge_label.hide()
        inner.addWidget(self.badge_label)
        inner.addStretch(1)

        self.clicked.connect(self._on_clicked)
        self.customContextMenuRequested.connect(self._on_context_menu)

    def _on_clicked(self) -> None:
        if self._drag_started:
            self._drag_started = False
            return
        self.slotActivated.emit(self.slot_index)

    def _on_context_menu(self, local_pos: QPoint) -> None:
        self.slotContextRequested.emit(self.slot_index, self.mapToGlobal(local_pos))

    def apply_slot_state(
        self,
        resolved: dict[str, str],
        *,
        is_running: bool,
        pulse: bool,
        locked: bool,
        runtime_locked: bool,
    ) -> None:
        self._locked = bool(locked)
        self._runtime_locked = bool(runtime_locked)
        state = str(resolved.get("state", "empty"))
        self._slot_state = state
        display_text = str(resolved.get("display_text", "空位"))
        tooltip = str(resolved.get("tooltip", ""))
        accent = str(resolved.get("accent", "default"))

        is_empty = state == "empty"
        is_missing = state == "missing"
        running_flag = bool(is_running and state == "ready")
        pulse_flag = bool(running_flag and pulse)

        self.title_label.setText(display_text)
        self.setAccessibleName(display_text)
        self.setToolTip(tooltip)

        if running_flag:
            self.badge_label.setText("● 运行中")
            self.badge_label.show()
        elif is_missing:
            self.badge_label.setText("请重新绑定")
            self.badge_label.show()
        else:
            self.badge_label.setText("")
            self.badge_label.hide()

        self.setProperty("keypadEmpty", "true" if is_empty else "false")
        self.setProperty("keypadMissing", "true" if is_missing else "false")
        self.setProperty("keypadAccent", accent)
        self.setProperty("keypadRunning", "true" if running_flag else "false")
        self.setProperty("keypadPulse", "true" if pulse_flag else "false")
        self.setProperty("keypadDropTarget", "false")

        self.title_label.setProperty("keypadEmpty", "true" if is_empty else "false")
        self.title_label.setProperty("keypadMissing", "true" if is_missing else "false")
        self.badge_label.setProperty("keypadMissing", "true" if is_missing else "false")
        self.badge_label.setProperty("keypadRunning", "true" if running_flag else "false")
        self.badge_label.setProperty("keypadPulse", "true" if pulse_flag else "false")

        _repolish(self)
        _repolish(self.title_label)
        _repolish(self.badge_label)

    def _can_drag_swap(self) -> bool:
        return not self._locked and not self._runtime_locked

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_origin = event.position().toPoint()
            self._drag_started = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if (
            self._drag_origin is not None
            and (event.buttons() & Qt.LeftButton)
            and self._can_drag_swap()
        ):
            distance = (event.position().toPoint() - self._drag_origin).manhattanLength()
            if distance >= QApplication.startDragDistance():
                self._drag_started = True
                self.setDown(False)
                mime = QMimeData()
                mime.setData(SLOT_DRAG_MIME, str(self.slot_index).encode("utf-8"))
                drag = QDrag(self)
                drag.setMimeData(mime)
                drag.exec(Qt.MoveAction)
                self._drag_origin = None
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_origin = None
        super().mouseReleaseEvent(event)
        self._drag_started = False

    def _parse_drag_source(self, event) -> int | None:
        if not self._can_drag_swap():
            return None
        mime = event.mimeData()
        if mime is None or not mime.hasFormat(SLOT_DRAG_MIME):
            return None
        try:
            source_index = int(bytes(mime.data(SLOT_DRAG_MIME)).decode("utf-8"))
        except (TypeError, ValueError, UnicodeDecodeError):
            return None
        return source_index if source_index != self.slot_index else None

    def dragEnterEvent(self, event) -> None:
        if self._parse_drag_source(event) is not None:
            self.setProperty("keypadDropTarget", "true")
            _repolish(self)
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.setProperty("keypadDropTarget", "false")
        _repolish(self)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        self.setProperty("keypadDropTarget", "false")
        _repolish(self)
        source_index = self._parse_drag_source(event)
        if source_index is None:
            event.ignore()
            return
        event.acceptProposedAction()
        self.slotSwapRequested.emit(source_index, self.slot_index)


class VirtualKeypadWindow(QWidget):
    """Floating virtual macro-pad that hides the main window while open."""

    def __init__(self, controller):
        super().__init__(None)
        self._controller = controller
        self._allow_close = False
        self._drag_offset: QPoint | None = None
        self._grid_signature: tuple[int, int] | None = None
        self._page_buttons: list[QPushButton] = []
        self.slot_buttons: list[VirtualKeypadSlotButton] = []
        self._running = False
        self._active_profile_id = ""
        self._runtime_locked = False
        self._locked = False
        self._pulse_on = False
        self._config_snapshot: dict = {}
        self._profile_names: dict[str, str] = {}

        self.setObjectName("virtualKeypadWindow")
        self.setWindowTitle("fukuaRPA 按键面板")
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("virtualKeypadCard")
        outer.addWidget(self.card)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(
            CARD_MARGIN_H, CARD_MARGIN_V, CARD_MARGIN_H, CARD_MARGIN_V
        )
        card_layout.setSpacing(CARD_SPACING)

        self.top_bar = QFrame(self.card)
        self.top_bar.setObjectName("virtualKeypadBar")
        bar_layout = QHBoxLayout(self.top_bar)
        bar_layout.setContentsMargins(
            BAR_MARGIN_H, BAR_MARGIN_V, BAR_MARGIN_H, BAR_MARGIN_V
        )
        bar_layout.setSpacing(BAR_SPACING)

        self.drag_grip = QLabel("⋮⋮ 按键面板", self.top_bar)
        self.drag_grip.setObjectName("virtualKeypadGrip")
        self.drag_grip.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        bar_layout.addWidget(self.drag_grip)

        self.page_tabs_host = QWidget(self.top_bar)
        self.page_tabs_layout = QHBoxLayout(self.page_tabs_host)
        self.page_tabs_layout.setContentsMargins(0, 0, 0, 0)
        self.page_tabs_layout.setSpacing(BAR_SPACING)
        self.page_tabs_host.hide()
        bar_layout.addWidget(self.page_tabs_host)

        bar_layout.addStretch(1)

        self.stop_btn = QPushButton("停止", self.top_bar)
        self.stop_btn.setFocusPolicy(Qt.NoFocus)
        self.stop_btn.setProperty("keypadStop", "true")
        self.stop_btn.setToolTip("停止当前正在运行的方案或连点器（也可以按 F10）")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._controller.stop_running)
        bar_layout.addWidget(self.stop_btn)

        self.auto_hide_btn = QPushButton("隐", self.top_bar)
        self.auto_hide_btn.setFocusPolicy(Qt.NoFocus)
        self.auto_hide_btn.setCheckable(True)
        self.auto_hide_btn.setProperty("keypadToolbarBtn", "true")
        self.auto_hide_btn.setToolTip("运行时自动隐藏面板，运行结束或按 F10 后自动恢复")
        self.auto_hide_btn.setAccessibleName("运行时自动隐藏")
        self.auto_hide_btn.toggled.connect(self._on_auto_hide_toggled)
        bar_layout.addWidget(self.auto_hide_btn)

        self.lock_btn = QPushButton("锁", self.top_bar)
        self.lock_btn.setFocusPolicy(Qt.NoFocus)
        self.lock_btn.setCheckable(True)
        self.lock_btn.setProperty("keypadToolbarBtn", "true")
        self.lock_btn.setToolTip("锁定面板位置与按键拖拽编排")
        self.lock_btn.setAccessibleName("锁定位置与拖拽")
        self.lock_btn.toggled.connect(self._on_lock_toggled)
        bar_layout.addWidget(self.lock_btn)

        self.edit_btn = QPushButton("编排", self.top_bar)
        self.edit_btn.setFocusPolicy(Qt.NoFocus)
        self.edit_btn.setProperty("keypadToolbarBtn", "true")
        self.edit_btn.setToolTip("打开编排面板（设置行列、透明度、多页与按键绑定）")
        self.edit_btn.clicked.connect(self._controller.open_editor_dialog)
        bar_layout.addWidget(self.edit_btn)

        self.return_btn = QPushButton("主界面", self.top_bar)
        self.return_btn.setFocusPolicy(Qt.NoFocus)
        self.return_btn.setProperty("keypadToolbarBtn", "true")
        self.return_btn.setToolTip("关闭按键面板并返回主界面")
        self.return_btn.clicked.connect(self._controller.return_to_main)
        bar_layout.addWidget(self.return_btn)

        card_layout.addWidget(self.top_bar)

        self.grid_host = QWidget(self.card)
        self.grid_layout = QGridLayout(self.grid_host)
        self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.grid_layout.setSpacing(GRID_SPACING)
        card_layout.addWidget(self.grid_host, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(FOOTER_SPACING)
        self.toast_label = QLabel("", self.card)
        self.toast_label.setObjectName("virtualKeypadToast")
        self.toast_label.setAlignment(Qt.AlignCenter)
        self.toast_label.setWordWrap(True)
        self.toast_label.hide()
        footer.addWidget(self.toast_label, 1)
        self.size_grip = QSizeGrip(self.card)
        self.size_grip.setFocusPolicy(Qt.NoFocus)
        footer.addWidget(self.size_grip, 0, Qt.AlignRight | Qt.AlignBottom)
        card_layout.addLayout(footer)

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast_label.hide)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(PULSE_INTERVAL_MS)
        self._pulse_timer.timeout.connect(self._on_pulse_tick)

        self._geometry_timer = QTimer(self)
        self._geometry_timer.setSingleShot(True)
        self._geometry_timer.setInterval(GEOMETRY_SAVE_DELAY_MS)
        self._geometry_timer.timeout.connect(self._emit_geometry_save)

    def _on_auto_hide_toggled(self, checked: bool) -> None:
        self._controller.set_auto_hide_on_run(bool(checked))

    def _on_lock_toggled(self, checked: bool) -> None:
        self._controller.set_locked(bool(checked))

    def _sync_pulse_timer(self) -> None:
        if self._running and self.isVisible():
            if not self._pulse_timer.isActive():
                self._pulse_timer.start()
        else:
            if self._pulse_timer.isActive():
                self._pulse_timer.stop()
            self._pulse_on = False

    def _on_pulse_tick(self) -> None:
        if not self._running or not self.isVisible():
            self._sync_pulse_timer()
            return
        self._pulse_on = not self._pulse_on
        self._refresh_slot_widgets()

    def _emit_geometry_save(self) -> None:
        if self.isVisible():
            rect = self.geometry()
            self._controller.save_geometry(
                rect.x(), rect.y(), rect.width(), rect.height()
            )

    def show_toast(self, message: str, duration_ms: int = TOAST_DURATION_MS) -> None:
        text = str(message or "").strip()
        if not text:
            return
        self.toast_label.setText(text)
        self.toast_label.show()
        self._toast_timer.start(max(600, int(duration_ms)))

    def apply_state(
        self,
        config: dict,
        profile_names_by_id: dict[str, str],
        *,
        running: bool,
        active_profile_id: str,
        runtime_locked: bool,
    ) -> None:
        self._config_snapshot = config
        self._profile_names = dict(profile_names_by_id)
        self._running = bool(running)
        self._active_profile_id = str(active_profile_id or "")
        self._runtime_locked = bool(runtime_locked)
        self._locked = bool(config.get("locked", False))

        opacity = max(40, min(100, int(config.get("opacity_percent", 95))))
        self.setWindowOpacity(opacity / 100.0)

        self.auto_hide_btn.blockSignals(True)
        self.auto_hide_btn.setChecked(bool(config.get("auto_hide_on_run", False)))
        self.auto_hide_btn.setProperty(
            "keypadActive", "true" if config.get("auto_hide_on_run", False) else "false"
        )
        self.auto_hide_btn.blockSignals(False)
        _repolish(self.auto_hide_btn)

        self.lock_btn.blockSignals(True)
        self.lock_btn.setChecked(self._locked)
        self.lock_btn.setProperty("keypadActive", "true" if self._locked else "false")
        self.lock_btn.blockSignals(False)
        _repolish(self.lock_btn)

        self.drag_grip.setText("🔒 按键面板" if self._locked else "⋮⋮ 按键面板")
        self.size_grip.setVisible(not self._locked)
        self.edit_btn.setEnabled(not self._runtime_locked)
        self.stop_btn.setEnabled(self._running)

        self._rebuild_page_tabs()
        self._rebuild_grid_if_needed()
        self._refresh_slot_widgets()
        self._sync_pulse_timer()

    def _rebuild_page_tabs(self) -> None:
        pages = self._config_snapshot.get("pages", [])
        active_idx = int(self._config_snapshot.get("active_page_index", 0))
        while self.page_tabs_layout.count():
            item = self.page_tabs_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._page_buttons = []

        if len(pages) <= 1:
            self.page_tabs_host.hide()
            return

        for idx, page in enumerate(pages):
            btn = QPushButton(str(page.get("name", f"第 {idx + 1} 页")), self.page_tabs_host)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setProperty("keypadPageTab", "true")
            btn.setProperty("keypadPageActive", "true" if idx == active_idx else "false")
            btn.clicked.connect(
                lambda _checked=False, page_idx=idx: self._controller.set_active_page(
                    page_idx
                )
            )
            self.page_tabs_layout.addWidget(btn)
            self._page_buttons.append(btn)
            _repolish(btn)
        self.page_tabs_host.show()

    def _rebuild_grid_if_needed(self) -> None:
        rows = int(self._config_snapshot.get("rows", 2))
        cols = int(self._config_snapshot.get("cols", 4))
        signature = (rows, cols)
        if self._grid_signature == signature and len(self.slot_buttons) == rows * cols:
            return

        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for r in range(self.grid_layout.rowCount()):
            self.grid_layout.setRowStretch(r, 0)
        for c in range(self.grid_layout.columnCount()):
            self.grid_layout.setColumnStretch(c, 0)

        self.slot_buttons = []
        for idx in range(rows * cols):
            row = idx // cols
            col = idx % cols
            btn = VirtualKeypadSlotButton(idx, self.grid_host)
            btn.slotActivated.connect(self._on_slot_activated)
            btn.slotSwapRequested.connect(self._on_slot_swap_requested)
            btn.slotContextRequested.connect(self._on_slot_context_requested)
            self.grid_layout.addWidget(btn, row, col)
            self.slot_buttons.append(btn)
        for r in range(rows):
            self.grid_layout.setRowStretch(r, 1)
        for c in range(cols):
            self.grid_layout.setColumnStretch(c, 1)
        self._grid_signature = signature

    def _current_page_index(self) -> int:
        pages = self._config_snapshot.get("pages", [])
        if not pages:
            return 0
        return max(
            0, min(len(pages) - 1, int(self._config_snapshot.get("active_page_index", 0)))
        )

    def _refresh_slot_widgets(self) -> None:
        pages = self._config_snapshot.get("pages", [])
        if not pages:
            return
        page_index = self._current_page_index()
        slots = pages[page_index].get("slots", [])
        for idx, btn in enumerate(self.slot_buttons):
            slot = slots[idx] if idx < len(slots) else {}
            resolved = resolve_slot_display(slot, self._profile_names)
            is_running = bool(
                self._running
                and self._active_profile_id
                and resolved.get("profile_id") == self._active_profile_id
            )
            btn.apply_slot_state(
                resolved,
                is_running=is_running,
                pulse=self._pulse_on,
                locked=self._locked,
                runtime_locked=self._runtime_locked,
            )

    def _on_slot_activated(self, slot_index: int) -> None:
        self._controller.trigger_slot(self._current_page_index(), slot_index)

    def _on_slot_swap_requested(self, source_index: int, target_index: int) -> None:
        self._controller.swap_slots(
            self._current_page_index(), source_index, target_index
        )

    def _on_slot_context_requested(self, slot_index: int, global_pos: QPoint) -> None:
        pages = self._config_snapshot.get("pages", [])
        if not pages:
            return
        page_index = self._current_page_index()
        slots = pages[page_index].get("slots", [])
        slot = slots[slot_index] if slot_index < len(slots) else {}
        current_profile_id = str(slot.get("profile_id", ""))
        current_label = str(slot.get("label", ""))
        current_accent = str(slot.get("accent", "default"))

        menu = QMenu(self)
        if not self._runtime_locked:
            bind_menu = menu.addMenu("绑定方案")
            entries = self._controller.ordered_profile_entries()
            for name, profile_id in entries:
                action = bind_menu.addAction(name)
                action.setCheckable(True)
                action.setChecked(bool(profile_id and profile_id == current_profile_id))
                action.triggered.connect(
                    lambda _checked=False, p_id=profile_id: self._controller.bind_slot(
                        page_index, slot_index, p_id
                    )
                )

            alias_action = menu.addAction("设置简称...")
            alias_action.triggered.connect(
                lambda _checked=False: self._prompt_slot_label(
                    page_index, slot_index, current_label
                )
            )

            accent_menu = menu.addMenu("颜色标签")
            for accent_key, accent_label in KEYPAD_ACCENT_OPTIONS:
                action = accent_menu.addAction(accent_label)
                action.setCheckable(True)
                action.setChecked(accent_key == current_accent)
                action.triggered.connect(
                    lambda _checked=False, a_key=accent_key: self._controller.set_slot_accent(
                        page_index, slot_index, a_key
                    )
                )

            if current_profile_id:
                clear_action = menu.addAction("清空按键")
                clear_action.triggered.connect(
                    lambda _checked=False: self._controller.clear_slot(
                        page_index, slot_index
                    )
                )

            menu.addSeparator()
            edit_action = menu.addAction("编排面板...")
            edit_action.triggered.connect(self._controller.open_editor_dialog)
        else:
            locked_action = menu.addAction("运行期间不可修改按键")
            locked_action.setEnabled(False)

        menu.addSeparator()
        return_action = menu.addAction("返回主界面")
        return_action.triggered.connect(self._controller.return_to_main)
        menu.exec(global_pos)

    def _prompt_slot_label(
        self, page_index: int, slot_index: int, current_label: str
    ) -> None:
        text, ok = QInputDialog.getText(
            self,
            "设置按键简称",
            f"输入最多 {MAX_KEYPAD_LABEL_LEN} 字的简称（留空则自动跟随方案名）：",
            QLineEdit.Normal,
            current_label,
        )
        if ok:
            self._controller.set_slot_label(page_index, slot_index, text)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and not self._locked:
            self._drag_offset = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if (
            self._drag_offset is not None
            and (event.buttons() & Qt.LeftButton)
            and not self._locked
        ):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            self._geometry_timer.start()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            self._geometry_timer.start()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.isVisible():
            self._geometry_timer.start()

    def wheelEvent(self, event) -> None:
        pages = self._config_snapshot.get("pages", [])
        delta = event.angleDelta().y()
        if len(pages) > 1 and delta != 0:
            self._controller.step_page(1 if delta < 0 else -1)
            event.accept()
            return
        super().wheelEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _apply_win32_no_activate(self)
        self._sync_pulse_timer()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_pulse_timer()

    def close_for_host(self) -> None:
        """Close the floating keypad programmatically without bouncing back."""
        self._allow_close = True
        self._pulse_timer.stop()
        self._toast_timer.stop()
        self._geometry_timer.stop()
        self.close()

    def closeEvent(self, event) -> None:
        self._pulse_timer.stop()
        if not self._allow_close:
            event.ignore()
            self._controller.return_to_main()
            return
        super().closeEvent(event)
