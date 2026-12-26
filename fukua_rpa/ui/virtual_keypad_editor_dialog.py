# pyright: reportAttributeAccessIssue=false, reportArgumentType=false
"""Non-modal configuration dialog for arranging virtual keypad pages and slots."""

from __future__ import annotations

import copy
import weakref

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..virtual_keypad import (
    KEYPAD_ACCENT_OPTIONS,
    KEYPAD_GRID_PRESETS,
    MAX_KEYPAD_COLS,
    MAX_KEYPAD_LABEL_LEN,
    MAX_KEYPAD_OPACITY,
    MAX_KEYPAD_PAGE_NAME_LEN,
    MAX_KEYPAD_PAGES,
    MAX_KEYPAD_ROWS,
    MIN_KEYPAD_COLS,
    MIN_KEYPAD_OPACITY,
    MIN_KEYPAD_ROWS,
    add_keypad_page,
    delete_keypad_page,
    empty_slot,
    move_keypad_page,
    normalize_virtual_keypad_config,
    rename_keypad_page,
    resize_virtual_keypad_grid,
)
from .components import (
    NoWheelComboBox,
    enable_work_window_controls,
    fit_text_button,
)

DIALOG_MIN_WIDTH = 780
DIALOG_MIN_HEIGHT = 500
DIALOG_INIT_WIDTH = 880
DIALOG_INIT_HEIGHT = 560
DIALOG_MARGIN = 12
DIALOG_SPACING = 8
SECTION_SPACING = 6
PAGE_PANEL_MIN_WIDTH = 170
PAGE_PANEL_MAX_WIDTH = 220
CLEAR_BTN_MIN_WIDTH = 64
PRESET_BTN_MIN_WIDTH = 54


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class VirtualKeypadEditorDialog(QDialog):
    """Edit grid presets/dimensions, opacity, pages, and per-slot bindings."""

    saved = Signal(object)

    def __init__(self, host, config: dict):
        super().__init__(None)
        self._host_ref = weakref.ref(host)
        self._config = normalize_virtual_keypad_config(copy.deepcopy(config))
        self._syncing_controls = False
        self._preset_buttons: dict[tuple[int, int], QPushButton] = {}

        self.setAttribute(Qt.WA_DeleteOnClose)
        enable_work_window_controls(self)
        self.setWindowModality(Qt.NonModal)
        self.setWindowTitle("编排按键面板")
        self.setMinimumSize(DIALOG_MIN_WIDTH, DIALOG_MIN_HEIGHT)
        self.resize(DIALOG_INIT_WIDTH, DIALOG_INIT_HEIGHT)

        root = QVBoxLayout(self)
        root.setContentsMargins(
            DIALOG_MARGIN, DIALOG_MARGIN, DIALOG_MARGIN, DIALOG_MARGIN
        )
        root.setSpacing(DIALOG_SPACING)

        note = QLabel(
            "每个按键绑定稳定的方案 ID；方案重命名后未设简称的按键会自动同步名称。"
            "面板运行期间会遵守同一时间只运行一个方案/连点器的互斥规则。"
        )
        note.setWordWrap(True)
        note.setProperty("role", "muted")
        root.addWidget(note)

        # ---- 布局与外观 ----
        layout_group = QGroupBox("网格与显示")
        group_layout = QVBoxLayout(layout_group)
        group_layout.setSpacing(SECTION_SPACING)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(SECTION_SPACING)
        preset_row.addWidget(QLabel("快捷预设："))
        for text, rows, cols in KEYPAD_GRID_PRESETS:
            btn = fit_text_button(QPushButton(text), PRESET_BTN_MIN_WIDTH)
            btn.setProperty("variant", "ghost")
            btn.clicked.connect(
                lambda _checked=False, r=rows, c=cols: self._apply_grid_size(r, c)
            )
            preset_row.addWidget(btn)
            self._preset_buttons[(rows, cols)] = btn

        preset_row.addStretch(1)
        preset_row.addWidget(QLabel("行数："))
        self.rows_spin = QSpinBox()
        self.rows_spin.setRange(MIN_KEYPAD_ROWS, MAX_KEYPAD_ROWS)
        self.rows_spin.valueChanged.connect(self._on_grid_spin_changed)
        preset_row.addWidget(self.rows_spin)

        preset_row.addWidget(QLabel("列数："))
        self.cols_spin = QSpinBox()
        self.cols_spin.setRange(MIN_KEYPAD_COLS, MAX_KEYPAD_COLS)
        self.cols_spin.valueChanged.connect(self._on_grid_spin_changed)
        preset_row.addWidget(self.cols_spin)
        group_layout.addLayout(preset_row)

        options_row = QHBoxLayout()
        options_row.setSpacing(DIALOG_SPACING)
        options_row.addWidget(QLabel("透明度："))
        self.opacity_slider = QSlider(Qt.Horizontal)
        self.opacity_slider.setRange(MIN_KEYPAD_OPACITY, MAX_KEYPAD_OPACITY)
        self.opacity_slider.valueChanged.connect(self._on_opacity_changed)
        options_row.addWidget(self.opacity_slider, 1)
        self.opacity_label = QLabel("95%")
        options_row.addWidget(self.opacity_label)

        self.auto_hide_chk = QCheckBox("运行时自动隐藏面板")
        self.auto_hide_chk.toggled.connect(self._on_auto_hide_toggled)
        options_row.addWidget(self.auto_hide_chk)

        self.lock_chk = QCheckBox("锁定位置与拖拽编排")
        self.lock_chk.toggled.connect(self._on_locked_toggled)
        options_row.addWidget(self.lock_chk)
        group_layout.addLayout(options_row)

        root.addWidget(layout_group)

        # ---- 分页 + 槽位表 ----
        body = QHBoxLayout()
        body.setSpacing(DIALOG_SPACING)

        page_group = QGroupBox("分页")
        page_group.setMinimumWidth(PAGE_PANEL_MIN_WIDTH)
        page_group.setMaximumWidth(PAGE_PANEL_MAX_WIDTH)
        page_layout = QVBoxLayout(page_group)
        page_layout.setSpacing(SECTION_SPACING)

        self.page_list = QListWidget()
        self.page_list.currentRowChanged.connect(self._on_page_selected)
        page_layout.addWidget(self.page_list, 1)

        page_btns_row1 = QHBoxLayout()
        page_btns_row1.setSpacing(SECTION_SPACING)
        self.add_page_btn = QPushButton("新增")
        self.add_page_btn.setProperty("variant", "tonal")
        self.add_page_btn.clicked.connect(self._add_page)
        page_btns_row1.addWidget(self.add_page_btn)

        self.rename_page_btn = QPushButton("重命名")
        self.rename_page_btn.setProperty("variant", "ghost")
        self.rename_page_btn.clicked.connect(self._rename_page)
        page_btns_row1.addWidget(self.rename_page_btn)
        page_layout.addLayout(page_btns_row1)

        page_btns_row2 = QHBoxLayout()
        page_btns_row2.setSpacing(SECTION_SPACING)
        self.move_up_btn = QPushButton("上移")
        self.move_up_btn.setProperty("variant", "ghost")
        self.move_up_btn.clicked.connect(lambda: self._move_page(-1))
        page_btns_row2.addWidget(self.move_up_btn)

        self.move_down_btn = QPushButton("下移")
        self.move_down_btn.setProperty("variant", "ghost")
        self.move_down_btn.clicked.connect(lambda: self._move_page(1))
        page_btns_row2.addWidget(self.move_down_btn)

        self.delete_page_btn = QPushButton("删除")
        self.delete_page_btn.setProperty("variant", "dangerGhost")
        self.delete_page_btn.clicked.connect(self._delete_page)
        page_btns_row2.addWidget(self.delete_page_btn)
        page_layout.addLayout(page_btns_row2)

        body.addWidget(page_group)

        slots_group = QGroupBox("当前页按键配置")
        slots_layout = QVBoxLayout(slots_group)
        slots_layout.setSpacing(SECTION_SPACING)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["位置", "绑定方案", "自定义简称（可选）", "颜色标签", "操作"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        slots_layout.addWidget(self.table, 1)
        body.addWidget(slots_group, 1)

        root.addLayout(body, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Save).setText("保存")
        buttons.button(QDialogButtonBox.Close).setText("关闭")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.close)
        root.addWidget(buttons)

        self._sync_all()

    @property
    def host(self):
        host = self._host_ref()
        if host is None:
            raise RuntimeError("主窗口已关闭")
        return host

    def _ordered_profile_entries(self) -> list[tuple[str, str]]:
        host = self._host_ref()
        if host is None:
            return []
        model = getattr(host, "profile_model", None)
        if model is None:
            return []
        return [
            (str(name), str(cfg.get("profile_id", "")))
            for name, cfg in model.profiles.items()
        ]

    def _sync_all(self) -> None:
        self._syncing_controls = True
        try:
            rows = int(self._config["rows"])
            cols = int(self._config["cols"])
            self.rows_spin.setValue(rows)
            self.cols_spin.setValue(cols)
            self._refresh_preset_highlights()

            opacity = int(self._config["opacity_percent"])
            self.opacity_slider.setValue(opacity)
            self.opacity_label.setText(f"{opacity}%")
            self.auto_hide_chk.setChecked(bool(self._config["auto_hide_on_run"]))
            self.lock_chk.setChecked(bool(self._config["locked"]))

            self._rebuild_page_list()
            self._rebuild_slot_table()
        finally:
            self._syncing_controls = False

    def _refresh_preset_highlights(self) -> None:
        current = (int(self._config["rows"]), int(self._config["cols"]))
        for dims, btn in self._preset_buttons.items():
            btn.setProperty("keypadPresetActive", "true" if dims == current else "false")
            _repolish(btn)

    def _rebuild_page_list(self) -> None:
        self.page_list.blockSignals(True)
        self.page_list.clear()
        for page in self._config["pages"]:
            self.page_list.addItem(str(page.get("name", "")))
        active = int(self._config["active_page_index"])
        self.page_list.setCurrentRow(active)
        self.page_list.blockSignals(False)

        count = len(self._config["pages"])
        self.add_page_btn.setEnabled(count < MAX_KEYPAD_PAGES)
        self.delete_page_btn.setEnabled(count > 1)
        self.move_up_btn.setEnabled(active > 0)
        self.move_down_btn.setEnabled(active < count - 1)

    def _populate_profile_combo(
        self, combo: NoWheelComboBox, selected_id: str
    ) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("（空位）", "")
        for name, profile_id in self._ordered_profile_entries():
            if profile_id:
                combo.addItem(name, profile_id)
        index = combo.findData(selected_id)
        if selected_id and index < 0:
            combo.addItem("已删除的方案", selected_id)
            index = combo.count() - 1
        combo.setCurrentIndex(max(0, index))
        combo.blockSignals(False)

    def _rebuild_slot_table(self) -> None:
        cols = int(self._config["cols"])
        page_index = int(self._config["active_page_index"])
        slots = self._config["pages"][page_index]["slots"]
        self.table.setRowCount(len(slots))

        for idx, slot in enumerate(slots):
            row = idx // cols
            col = idx % cols
            pos_item = QTableWidgetItem(f"{row + 1}-{col + 1}")
            pos_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            pos_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(idx, 0, pos_item)

            profile_combo = NoWheelComboBox()
            self._populate_profile_combo(profile_combo, str(slot.get("profile_id", "")))
            profile_combo.currentIndexChanged.connect(
                lambda _i, slot_idx=idx, c=profile_combo: self._update_slot(
                    slot_idx, profile_id=str(c.currentData() or "")
                )
            )
            self.table.setCellWidget(idx, 1, profile_combo)

            label_edit = QLineEdit(str(slot.get("label", "")))
            label_edit.setMaxLength(MAX_KEYPAD_LABEL_LEN)
            label_edit.setPlaceholderText("留空则自动跟随方案名")
            label_edit.textChanged.connect(
                lambda text, slot_idx=idx: self._update_slot(slot_idx, label=text)
            )
            self.table.setCellWidget(idx, 2, label_edit)

            accent_combo = NoWheelComboBox()
            for key, label in KEYPAD_ACCENT_OPTIONS:
                accent_combo.addItem(label, key)
            accent_idx = accent_combo.findData(str(slot.get("accent", "default")))
            accent_combo.setCurrentIndex(max(0, accent_idx))
            accent_combo.currentIndexChanged.connect(
                lambda _i, slot_idx=idx, c=accent_combo: self._update_slot(
                    slot_idx, accent=str(c.currentData() or "default")
                )
            )
            self.table.setCellWidget(idx, 3, accent_combo)

            clear_btn = fit_text_button(QPushButton("清空"), CLEAR_BTN_MIN_WIDTH)
            clear_btn.setProperty("variant", "ghost")
            clear_btn.clicked.connect(
                lambda _checked=False, slot_idx=idx: self._clear_slot_row(slot_idx)
            )
            self.table.setCellWidget(idx, 4, clear_btn)

    def _update_slot(self, slot_index: int, **updates: str) -> None:
        if self._syncing_controls:
            return
        page_index = int(self._config["active_page_index"])
        slots = self._config["pages"][page_index]["slots"]
        if not 0 <= slot_index < len(slots):
            return
        for key, value in updates.items():
            if key == "label":
                slots[slot_index][key] = str(value).strip()[:MAX_KEYPAD_LABEL_LEN]
            else:
                slots[slot_index][key] = str(value)

    def _clear_slot_row(self, slot_index: int) -> None:
        page_index = int(self._config["active_page_index"])
        slots = self._config["pages"][page_index]["slots"]
        if not 0 <= slot_index < len(slots):
            return
        slots[slot_index] = empty_slot()
        self._rebuild_slot_table()

    def _apply_grid_size(self, rows: int, cols: int) -> None:
        self._config = resize_virtual_keypad_grid(self._config, rows, cols)
        self._sync_all()

    def _on_grid_spin_changed(self, _value: int) -> None:
        if self._syncing_controls:
            return
        self._apply_grid_size(self.rows_spin.value(), self.cols_spin.value())

    def _on_opacity_changed(self, value: int) -> None:
        self.opacity_label.setText(f"{value}%")
        if self._syncing_controls:
            return
        self._config["opacity_percent"] = int(value)

    def _on_auto_hide_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self._config["auto_hide_on_run"] = bool(checked)

    def _on_locked_toggled(self, checked: bool) -> None:
        if self._syncing_controls:
            return
        self._config["locked"] = bool(checked)

    def _on_page_selected(self, row: int) -> None:
        if self._syncing_controls or row < 0 or row >= len(self._config["pages"]):
            return
        self._config["active_page_index"] = row
        self._rebuild_page_list()
        self._rebuild_slot_table()

    def _add_page(self) -> None:
        self._config, _new_idx = add_keypad_page(self._config)
        self._sync_all()

    def _rename_page(self) -> None:
        page_index = int(self._config["active_page_index"])
        current = str(self._config["pages"][page_index]["name"])
        text, ok = QInputDialog.getText(
            self,
            "重命名分页",
            f"输入分页名称（最多 {MAX_KEYPAD_PAGE_NAME_LEN} 字）：",
            QLineEdit.Normal,
            current,
        )
        if ok and text.strip():
            self._config = rename_keypad_page(self._config, page_index, text)
            self._rebuild_page_list()

    def _move_page(self, delta: int) -> None:
        page_index = int(self._config["active_page_index"])
        self._config, _new_idx = move_keypad_page(self._config, page_index, delta)
        self._sync_all()

    def _delete_page(self) -> None:
        if len(self._config["pages"]) <= 1:
            return
        page_index = int(self._config["active_page_index"])
        page_name = str(self._config["pages"][page_index]["name"])
        answer = QMessageBox.question(
            self,
            "删除分页",
            f"确定删除分页“{page_name}”吗？此操作不会删除已保存的方案。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self._config = delete_keypad_page(self._config, page_index)
        self._sync_all()

    def refresh_profiles(self) -> None:
        """Refresh profile combo boxes while preserving each slot's bound profile_id."""
        page_index = int(self._config["active_page_index"])
        slots = self._config["pages"][page_index]["slots"]
        for idx, slot in enumerate(slots):
            combo = self.table.cellWidget(idx, 1)
            if isinstance(combo, NoWheelComboBox):
                self._populate_profile_combo(combo, str(slot.get("profile_id", "")))

    def _save(self) -> None:
        self.saved.emit(normalize_virtual_keypad_config(self._config))
        self.close()
