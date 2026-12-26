"""Cross-platform regression tests for v1.1.51 quick capture and bugfixes."""

from __future__ import annotations

import contextlib
import ctypes
import importlib
import importlib.util
import pathlib
import sys
import types
from types import SimpleNamespace
from unittest import mock

import pytest

try:
    from PIL import Image as _REAL_PIL_IMAGE
except ImportError:  # pragma: no cover - isolated pytest venv without Pillow
    _REAL_PIL_IMAGE = None

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


class _FakePILImageObj:
    def __init__(self, width=40, height=40, data=None):
        self.width = width
        self.height = height
        self.size = (width, height)
        self._data = data if data is not None else f"PNG:{width}x{height}".encode()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def copy(self):
        return _FakePILImageObj(self.width, self.height, self._data)

    def crop(self, box):
        x0, y0, x1, y1 = box
        return _FakePILImageObj(x1 - x0, y1 - y0)

    def save(self, path, fmt=None):
        del fmt
        pathlib.Path(path).write_bytes(self._data)


def _ensure_pil(monkeypatch):
    if _REAL_PIL_IMAGE is not None:
        return _REAL_PIL_IMAGE
    pil_pkg = types.ModuleType("PIL")
    image_mod = types.ModuleType("PIL.Image")
    grab_mod = types.ModuleType("PIL.ImageGrab")

    def _open(path):
        raw = pathlib.Path(path).read_bytes()
        width, height = 40, 40
        if raw.startswith(b"PNG:"):
            try:
                w_str, h_str = raw[4:].decode("ascii").split("x", 1)
                width, height = int(w_str), int(h_str)
            except (ValueError, UnicodeDecodeError):
                pass
        return _FakePILImageObj(width, height, raw)

    image_mod.new = lambda _mode, size, color=None: _FakePILImageObj(size[0], size[1])
    image_mod.open = _open
    grab_mod.grab = lambda bbox=None, all_screens=True: _FakePILImageObj(12, 12)
    pil_pkg.Image = image_mod
    pil_pkg.ImageGrab = grab_mod
    monkeypatch.setitem(sys.modules, "PIL", pil_pkg)
    monkeypatch.setitem(sys.modules, "PIL.Image", image_mod)
    monkeypatch.setitem(sys.modules, "PIL.ImageGrab", grab_mod)
    return image_mod


class _FakeSignal:
    def __init__(self, *_args):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args, **kwargs):
        for slot in list(self._slots):
            slot(*args, **kwargs)


class _SignalDescriptor:
    def __init__(self, *_args):
        self._name = None

    def __set_name__(self, owner, name):
        self._name = f"__sig_{name}"

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        sig = obj.__dict__.get(self._name)
        if sig is None:
            sig = _FakeSignal()
            obj.__dict__[self._name] = sig
        return sig


class _FakeQObject:
    def __init__(self, *_args, **_kwargs):
        pass


class _FakeWidget(_FakeQObject):
    def __init__(self, *_args, **_kwargs):
        super().__init__()
        self._visible = False

    def isVisible(self):
        return self._visible

    def hide(self):
        self._visible = False

    def show(self):
        self._visible = True

    def close(self):
        self._visible = False

    def deleteLater(self):
        pass

    def window(self):
        return None


def _build_qt_stubs():
    pyside6 = types.ModuleType("PySide6")
    qtcore = types.ModuleType("PySide6.QtCore")
    qtgui = types.ModuleType("PySide6.QtGui")
    qtwidgets = types.ModuleType("PySide6.QtWidgets")

    qtcore.QObject = _FakeQObject
    qtcore.QRunnable = type("QRunnable", (), {"__init__": lambda self: None})
    qtcore.QThreadPool = type(
        "QThreadPool",
        (),
        {"globalInstance": staticmethod(lambda: SimpleNamespace(start=lambda _task: None))},
    )
    qtcore.Signal = _SignalDescriptor
    qtcore.QEvent = type("QEvent", (), {"LayoutRequest": 1, "MouseButtonPress": 2})
    qtcore.QItemSelectionModel = type("QItemSelectionModel", (), {"NoUpdate": 0, "ClearAndSelect": 1})
    qtcore.QPersistentModelIndex = type("QPersistentModelIndex", (), {})
    qtcore.QPoint = type("QPoint", (), {"__init__": lambda self, x=0, y=0: None})
    qtcore.QPointF = type("QPointF", (), {"__init__": lambda self, *_a: None})
    qtcore.QRect = type(
        "QRect",
        (),
        {
            "__init__": lambda self, x=0, y=0, w=0, h=0: setattr(self, "_r", (x, y, w, h)),
            "x": lambda self: self._r[0],
            "y": lambda self: self._r[1],
            "width": lambda self: self._r[2],
            "height": lambda self: self._r[3],
        },
    )
    qtcore.QSettings = type("QSettings", (), {})
    qtcore.QSize = type("QSize", (), {"__init__": lambda self, w=0, h=0: None})
    qtcore.Qt = SimpleNamespace(
        UserRole=256,
        WA_TransparentForMouseEvents=1,
        WA_NoSystemBackground=2,
        WA_TranslucentBackground=3,
        WindowType_Mask=0xFF,
        ToolTip=11,
        Popup=9,
        SplashScreen=15,
        NoModifier=0,
        LeftButton=1,
        AlignCenter=0x84,
        SolidLine=1,
        RoundCap=0x20,
    )
    qtcore.QTimer = type("QTimer", (), {})

    qtgui.QColor = type("QColor", (), {"__init__": lambda self, *_a: None})
    qtgui.QFont = type("QFont", (), {"__init__": lambda self, *_a: None, "DemiBold": 63})
    qtgui.QMouseEvent = type("QMouseEvent", (), {})
    qtgui.QPainter = type("QPainter", (), {"Antialiasing": 1, "TextAntialiasing": 2})
    qtgui.QPen = type("QPen", (), {"__init__": lambda self, *_a: None})
    qtgui.QPixmap = type("QPixmap", (), {"__init__": lambda self, *_a: None, "isNull": lambda self: False})
    qtgui.QRegion = type("QRegion", (), {})

    class _FakeQApplication:
        _focus = None
        _instance = None

        @classmethod
        def focusWidget(cls):
            return cls._focus

        @classmethod
        def instance(cls):
            return cls._instance

    class _FakeMessageBox:
        warnings = []

        @classmethod
        def warning(cls, parent, title, text):
            cls.warnings.append((parent, title, text))

        @classmethod
        def information(cls, parent, title, text):
            cls.warnings.append((parent, title, text))

    qtwidgets.QAbstractButton = _FakeWidget
    qtwidgets.QAbstractItemView = type("QAbstractItemView", (_FakeWidget,), {"ScrollPerPixel": 1, "NoEditTriggers": 0, "DragOnly": 1, "ExtendedSelection": 3})
    qtwidgets.QAbstractSpinBox = _FakeWidget
    qtwidgets.QApplication = _FakeQApplication
    qtwidgets.QCheckBox = _FakeWidget
    qtwidgets.QComboBox = _FakeWidget
    qtwidgets.QDialog = type("QDialog", (_FakeWidget,), {"Accepted": 1, "reject": lambda self: None, "accept": lambda self: None})
    qtwidgets.QFileDialog = type("QFileDialog", (), {})
    qtwidgets.QFrame = _FakeWidget
    qtwidgets.QHBoxLayout = type("QHBoxLayout", (), {})
    qtwidgets.QHeaderView = type("QHeaderView", (), {"Stretch": 1, "ResizeToContents": 3})
    qtwidgets.QLabel = _FakeWidget
    qtwidgets.QLineEdit = _FakeWidget
    qtwidgets.QListWidget = _FakeWidget
    qtwidgets.QMenu = type("QMenu", (), {})
    qtwidgets.QMessageBox = _FakeMessageBox
    qtwidgets.QPushButton = _FakeWidget
    qtwidgets.QSlider = _FakeWidget
    qtwidgets.QStyleOptionViewItem = type("QStyleOptionViewItem", (), {})
    qtwidgets.QTableWidget = _FakeWidget
    qtwidgets.QVBoxLayout = type("QVBoxLayout", (), {})
    qtwidgets.QWidget = _FakeWidget

    pyside6.QtCore = qtcore
    pyside6.QtGui = qtgui
    pyside6.QtWidgets = qtwidgets
    return {
        "PySide6": pyside6,
        "PySide6.QtCore": qtcore,
        "PySide6.QtGui": qtgui,
        "PySide6.QtWidgets": qtwidgets,
    }


def _load_module(module_name: str, rel_path: str, *, monkeypatch, extra_modules=None):
    stubs = _build_qt_stubs()
    if extra_modules:
        stubs.update(extra_modules)
    for name, mod in stubs.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.delitem(sys.modules, module_name, raising=False)
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, module_name, module)
    spec.loader.exec_module(module)
    return module


def test_region_window_manager_stale_destroyed_does_not_evict_newer_window(monkeypatch):
    created = []

    class _FakeRegionWindow(_FakeWidget):
        def __init__(self, multi=False, purpose="recognition", restrict_rect=None):
            super().__init__()
            self.multi = multi
            self.purpose = purpose
            self.restrict_rect = restrict_rect
            self.region_selected = _FakeSignal()
            self.regions_selected = _FakeSignal()
            self.local_file_requested = _FakeSignal()
            self.destroyed = _FakeSignal()
            self.allow_local_file = False
            created.append(self)

        def set_allow_local_file(self, enabled):
            self.allow_local_file = bool(enabled)

    lifecycle = types.ModuleType("fukua_rpa.ui.lifecycle")
    lifecycle.safe_close = lambda w: w.close() if w is not None else None
    input_tools = types.ModuleType("fukua_rpa.ui.input_tools")
    input_tools.RegionWindow = _FakeRegionWindow

    mod = _load_module(
        "fukua_rpa.ui.region_window_manager",
        "fukua_rpa/ui/region_window_manager.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.lifecycle": lifecycle,
            "fukua_rpa.ui.input_tools": input_tools,
        },
    )

    manager = mod.RegionWindowManager()
    host = _FakeQObject()
    local_called = []
    win1 = manager.open(
        host=host,
        key="template",
        purpose="template",
        allow_local_file=True,
        on_local_file=lambda: local_called.append(True),
    )
    win2 = manager.open(host=host, key="template", purpose="template")

    assert win1.allow_local_file is True
    win1.local_file_requested.emit()
    assert local_called == [True]
    assert manager.get(host, "template") is win2

    # Stale destroyed signal from win1 must not evict win2.
    win1.destroyed.emit()
    assert manager.get(host, "template") is win2

    win2.destroyed.emit()
    assert manager.get(host, "template") is None


def test_task_row_has_active_external_tool_and_handle_file_button(monkeypatch):
    def _stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    task_row_mod = _load_module(
        "fukua_rpa.ui.task_row",
        "fukua_rpa/ui/task_row.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.task_row_metrics": _stub_mod("fukua_rpa.ui.task_row_metrics", BASE_ROW_HEIGHT=42),
            "fukua_rpa.ui.lifecycle": _stub_mod(
                "fukua_rpa.ui.lifecycle",
                safe_close=lambda _w: None,
                widget_is_alive=lambda w: w is not None,
            ),
            "fukua_rpa.ui.task_row_binding": _stub_mod(
                "fukua_rpa.ui.task_row_binding",
                apply_task_row_data=lambda *_a: None,
                collect_task_row_data=lambda *_a: {},
            ),
            "fukua_rpa.ui.task_row_controllers": _stub_mod(
                "fukua_rpa.ui.task_row_controllers",
                TaskConfigDialogController=object,
                TemplateCaptureController=object,
            ),
            "fukua_rpa.ui.task_row_mixins": _stub_mod(
                "fukua_rpa.ui.task_row_mixins",
                TaskRowConfigCapabilityMixin=type("A", (), {}),
                TaskRowEditHistoryMixin=type("B", (), {}),
                TaskRowPickerMixin=type("C", (), {}),
                TaskRowPresentationMixin=type("D", (), {}),
            ),
            "fukua_rpa.ui.task_row_presentation": _stub_mod(
                "fukua_rpa.ui.task_row_presentation",
                apply_task_type_presentation=lambda *_a: None,
                show_multi_image_action_summary=lambda *_a: None,
                show_until_condition_summary=lambda *_a: None,
            ),
            "fukua_rpa.ui.task_row_view": _stub_mod(
                "fukua_rpa.ui.task_row_view",
                RefreshableHoverButton=object,
                build_task_row_view=lambda *_a: None,
            ),
            "fukua_rpa.ui.template_notice": _stub_mod(
                "fukua_rpa.ui.template_notice",
                show_transparent_template_warning_once=lambda *_a: None,
            ),
        },
    )

    row = task_row_mod.TaskRow.__new__(task_row_mod.TaskRow)
    row.config_dialog = None
    row.coordinate_picker = None
    row.template_region_window = None
    row._active_modal_dialogs = 0
    row.template_capture_controller = SimpleNamespace(is_capture_in_progress=lambda: False)
    row.timeline_editor = None
    assert row.has_active_external_tool() is False

    region = _FakeWidget()
    region.show()
    row.template_region_window = region
    assert row.has_active_external_tool() is True

    region.hide()
    row._active_modal_dialogs = 1
    assert row.has_active_external_tool() is True

    row._active_modal_dialogs = 0
    row.template_capture_controller = SimpleNamespace(is_capture_in_progress=lambda: True)
    assert row.has_active_external_tool() is True

    row.template_capture_controller = SimpleNamespace(is_capture_in_progress=lambda: False)
    assert row.has_active_external_tool() is False

    calls = []
    row.start_template_capture = lambda: calls.append("capture")
    row.select_file = lambda: calls.append("select")
    for action in ("左键单击", "左键双击", "右键单击", "鼠标悬停"):
        row.type_combo = SimpleNamespace(currentText=lambda a=action: a)
        row.handle_file_button()
    assert calls == ["capture", "capture", "capture", "capture"]

    calls.clear()
    for action in ("启动程序", "截图保存"):
        row.type_combo = SimpleNamespace(currentText=lambda a=action: a)
        row.handle_file_button()
    assert calls == ["select", "select"]


def test_virtualization_and_release_activation_keep_active_external_tools(monkeypatch):
    def _stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    task_list_mod = _load_module(
        "fukua_rpa.ui.task_list",
        "fukua_rpa/ui/task_list.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.task_row_metrics": _stub_mod(
                "fukua_rpa.ui.task_row_metrics",
                BASE_ROW_HEIGHT=42,
                MIN_ROW_HEIGHT=42,
                GROUP_HEADER_HEIGHT=74,
            ),
            "fukua_rpa.ui.lifecycle": _stub_mod(
                "fukua_rpa.ui.lifecycle",
                is_runtime_editing_locked=lambda _owner: False,
            ),
            "fukua_rpa.ui.task_list_mixins": _stub_mod(
                "fukua_rpa.ui.task_list_mixins",
                DragGestureMixin=type("DragGestureMixin", (), {}),
                VirtualizationMixin=type("VirtualizationMixin", (), {}),
            ),
            "fukua_rpa.ui.task_list_mixins.geometry_probe": _stub_mod(
                "fukua_rpa.ui.task_list_mixins.geometry_probe",
                RowGeometryProbe=object,
            ),
            "fukua_rpa.ui.task_list_mixins.scroll_preview": _stub_mod(
                "fukua_rpa.ui.task_list_mixins.scroll_preview",
                StepRowPreviewDelegate=object,
            ),
            "fukua_rpa.ui.task_row_geometry": _stub_mod(
                "fukua_rpa.ui.task_row_geometry",
                RowGeometry=object,
                geometry_signature=lambda *_a: (),
            ),
        },
    )

    virt_mod = _load_module(
        "fukua_rpa.ui.task_list_mixins.virtualization",
        "fukua_rpa/ui/task_list_mixins/virtualization.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.task_row_metrics": _stub_mod(
                "fukua_rpa.ui.task_row_metrics",
                BASE_ROW_HEIGHT=42,
                MIN_ROW_HEIGHT=42,
                GROUP_HEADER_HEIGHT=74,
            ),
            "fukua_rpa.ui.performance_hooks": _stub_mod(
                "fukua_rpa.ui.performance_hooks",
                ui_metrics=lambda _self: None,
            ),
        },
    )

    class _Item:
        def __init__(self):
            self._data = {}

        def data(self, role):
            return self._data.get(role)

        def setData(self, role, value):
            self._data[role] = value

        def setSizeHint(self, _size):
            pass

    class _RowWidget:
        def __init__(self):
            self.active = True
            self.hidden = False
            self.deleted = False

        def has_active_external_tool(self):
            return self.active

        def isAncestorOf(self, _w):
            return False

        def get_data(self):
            return {"type": "左键单击"}

        def drag_summary(self):
            return "1. 左键单击"

        def hide(self):
            self.hidden = True

        def deleteLater(self):
            self.deleted = True

    class _Index:
        def isValid(self):
            return True

        def row(self):
            return 0

    item = _Item()
    row_widget = _RowWidget()

    class _Host(virt_mod.VirtualizationMixin):
        def __init__(self):
            self._virtual_refreshing = False
            self._drag_active = False
            self._slider_dragging = False
            self._last_target_materialized = set()
            self._materialized_count = 1
            self._materialized_count_items = 1
            self._activated_row_items = {id(item): _Index()}
            self._items = {0: item}
            self._widgets = {item: row_widget}
            self.removed = []
            self.scheduled = 0

        def count(self):
            return 1

        def item(self, row):
            return self._items.get(row)

        def itemWidget(self, it):
            return self._widgets.get(it)

        def removeItemWidget(self, it):
            self.removed.append(it)
            self._widgets.pop(it, None)

        def unregister_bound_row(self, _it):
            pass

        def bound_rows(self):
            return {0} if item in self._widgets else set()

        def currentRow(self):
            return -1

        def _target_materialized_rows(self):
            return set()

        def setUpdatesEnabled(self, _flag):
            pass

        def group_row_size_hint(self, _pres):
            return None

        def ensure_row_geometry(self):
            pass

        def window(self):
            return SimpleNamespace(restore_row_widget=lambda *_a: None)

        def active_timeline_editor_item(self):
            return None

        def schedule_virtual_refresh(self):
            self.scheduled += 1

        def materialized_row_count(self):
            return len(self._widgets)

    host = _Host()
    host._release_activation_without_keep = (
        task_list_mod.DraggableListWidget._release_activation_without_keep.__get__(host)
    )

    # Active tool keeps row pinned and materialized.
    host._release_activation_without_keep()
    assert id(item) in host._activated_row_items
    host.refresh_virtual_widgets()
    assert host.removed == []
    assert row_widget.deleted is False

    # Once tool closes, row is released and dematerialized cleanly.
    row_widget.active = False
    host._release_activation_without_keep()
    assert id(item) not in host._activated_row_items
    assert host.scheduled == 1
    host.refresh_virtual_widgets()
    assert host.removed == [item]
    assert row_widget.hidden is True
    assert row_widget.deleted is True


def test_template_capture_controller_frozen_save_fallback_and_concurrent_signals(
    monkeypatch, tmp_path
):
    image_mod = _ensure_pil(monkeypatch)
    started_tasks = []
    scheduled_callbacks = []
    restored_calls = []

    class _FakePool:
        def start(self, task):
            started_tasks.append(task)

    def _stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    service_mod = _load_module(
        "fukua_rpa.ui.template_capture_service",
        "fukua_rpa/ui/template_capture_service.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.lifecycle": _stub_mod(
                "fukua_rpa.ui.lifecycle",
                safe_close=lambda _w: None,
                schedule_widget_callback=lambda _w, delay, cb: scheduled_callbacks.append((delay, cb)),
                widget_is_alive=lambda w: w is not None,
            ),
            "fukua_rpa.ui.region_window_manager": _stub_mod(
                "fukua_rpa.ui.region_window_manager",
                region_window_manager=SimpleNamespace(get=lambda *_a: None, open=lambda **_k: None, close=lambda *_a: None),
            ),
        },
    )

    ctrl_mod = _load_module(
        "fukua_rpa.ui.task_row_controllers.template_capture_controller",
        "fukua_rpa/ui/task_row_controllers/template_capture_controller.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.lifecycle": _stub_mod(
                "fukua_rpa.ui.lifecycle",
                safe_close=lambda _w: None,
                schedule_widget_callback=lambda _w, delay, cb: scheduled_callbacks.append((delay, cb)),
                widget_is_alive=lambda w: w is not None,
            ),
            "fukua_rpa.ui.region_window_manager": _stub_mod(
                "fukua_rpa.ui.region_window_manager",
                region_window_manager=SimpleNamespace(get=lambda *_a: None, open=lambda **_k: None, close=lambda *_a: None),
            ),
            "fukua_rpa.ui.template_capture_service": _stub_mod(
                "fukua_rpa.ui.template_capture_service",
                hide_app_windows_for_capture=lambda: [],
                reserve_template_png_path=service_mod.reserve_template_png_path,
                restore_app_windows_after_capture=lambda saved, raise_window=None: restored_calls.append((saved, raise_window)),
                write_captured_template_png=service_mod.write_captured_template_png,
            ),
        },
    )
    monkeypatch.setattr(
        ctrl_mod.QThreadPool, "globalInstance", staticmethod(lambda: _FakePool())
    )

    main_win = SimpleNamespace(base_dir=str(tmp_path), gray_chk=SimpleNamespace(isChecked=lambda: True))
    frozen = image_mod.new("RGB", (12, 12), color=(255, 0, 0))
    row = SimpleNamespace(
        custom_data={"step_id": "s1"},
        template_region_window=SimpleNamespace(
            last_captured_image=frozen,
            isVisible=lambda: False,
            hide=lambda: None,
        ),
        window=lambda: main_win,
        setToolTip=lambda _msg: None,
        value_input=SimpleNamespace(setText=lambda _v: None),
        commit_external_edit=lambda _label, fn: fn(),
        _notify_external_tool_closed=lambda: None,
    )
    ctrl = ctrl_mod.TemplateCaptureController(row)
    ctrl._hidden_windows = [("fake_win", 1.0)]

    # Frozen image path saves directly without scheduling 120ms delay or calling ImageGrab.grab.
    with mock.patch("PIL.ImageGrab.grab") as grab_mock:
        ctrl.on_region_selected((10, 20, 12, 12))
        assert scheduled_callbacks == []
        assert len(restored_calls) == 1
        assert len(started_tasks) == 1
        sig1 = started_tasks[0].signals
        started_tasks[0].run()
        grab_mock.assert_not_called()

    # Fallback path when no frozen image schedules 120ms delayed save.
    row.template_region_window = SimpleNamespace(
        last_captured_image=None,
        isVisible=lambda: False,
        hide=lambda: None,
    )
    ctrl.on_region_selected((10, 20, 16, 16))
    assert ctrl._awaiting_delayed_save is True
    assert len(scheduled_callbacks) == 1 and scheduled_callbacks[0][0] == 120

    # write_captured_template_png falls back to ImageGrab.grab when captured_image is None.
    grab_out = tmp_path / "fallback.png"
    with mock.patch("PIL.ImageGrab.grab", return_value=frozen) as grab_mock:
        service_mod.write_captured_template_png((1, 2, 13, 14), str(grab_out), captured_image=None)
        grab_mock.assert_called_once_with(bbox=(1, 2, 13, 14), all_screens=True)
    assert grab_out.is_file()

    # Concurrent signals keep capture busy until all complete.
    ctrl.save((0, 0, 10, 10), captured_image=frozen)
    sig2 = started_tasks[1].signals
    assert ctrl.is_capture_in_progress() is True
    fake_vision_core = types.ModuleType("fukua_rpa.vision.core")
    fake_vision_core.template_detail_status = lambda _p, _g: (True, "")
    monkeypatch.setitem(sys.modules, "fukua_rpa.vision.core", fake_vision_core)

    ctrl._on_capture_done(started_tasks[0].save_path, main_win, str(tmp_path), signals=sig1)
    assert ctrl.is_capture_in_progress() is True
    ctrl._on_capture_failed("boom", signals=sig2)
    assert ctrl.is_capture_in_progress() is False


def test_window_actions_in_job_object_passes_current_process_handle(monkeypatch):
    win32_stub = types.ModuleType("fukua_rpa.win32_api")
    win32_stub.WNDENUMPROC = object
    win32_stub.get_window_title = lambda _hwnd: ""
    win32_stub.user32 = SimpleNamespace()
    wa = _load_module(
        "fukua_rpa.window_actions",
        "fukua_rpa/window_actions.py",
        monkeypatch=monkeypatch,
        extra_modules={"fukua_rpa.win32_api": win32_stub},
    )

    calls = []

    class _FakeKernel32:
        class _GetCurrentProcess:
            argtypes = None
            restype = None

            def __call__(self):
                calls.append("get_current_process")
                return 0x1234

        class _IsProcessInJob:
            argtypes = None
            restype = None

            def __call__(self, proc_handle, job_handle, result_ptr):
                calls.append((proc_handle, job_handle))
                # Write True into ctypes.byref(in_job).
                result_ptr._obj.value = 1
                return 1

        def __init__(self):
            self.GetCurrentProcess = self._GetCurrentProcess()
            self.IsProcessInJob = self._IsProcessInJob()

    fake_kernel32 = _FakeKernel32()
    fake_wintypes = SimpleNamespace(HANDLE=ctypes.c_void_p, BOOL=ctypes.c_int)
    monkeypatch.setattr(wa, "wintypes", fake_wintypes)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: fake_kernel32, raising=False)

    assert wa._in_job_object() is True
    assert calls == ["get_current_process", (0x1234, None)]


def test_match_radius_scales_and_bottom_to_top_sort_and_run_config(monkeypatch):
    _ensure_pil(monkeypatch)
    pyautogui_stub = types.ModuleType("fukua_rpa.pyautogui_runtime")
    pyautogui_stub.pyautogui = SimpleNamespace()
    vision_core_stub = types.ModuleType("fukua_rpa.vision.core")
    vision_core_stub.NATIVE_RESULT_CANCELLED = -1
    vision_core_stub.NATIVE_RESULT_WORK_BUDGET = -2
    vision_core_stub.build_scale_values = lambda *_a, **_k: [1.0]
    shared_mod = _load_module(
        "fukua_rpa.vision.shared",
        "fukua_rpa/vision/shared.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.pyautogui_runtime": pyautogui_stub,
            "fukua_rpa.vision.core": vision_core_stub,
        },
    )
    extra = {
        "fukua_rpa.pyautogui_runtime": pyautogui_stub,
        "fukua_rpa.vision.core": vision_core_stub,
        "fukua_rpa.vision.shared": shared_mod,
    }
    match_mod = _load_module(
        "fukua_rpa.vision.match",
        "fukua_rpa/vision/match.py",
        monkeypatch=monkeypatch,
        extra_modules=extra,
    )
    run_config_mod = _load_module(
        "fukua_rpa.run_config",
        "fukua_rpa/run_config.py",
        monkeypatch=monkeypatch,
        extra_modules=extra,
    )

    class _Matcher(match_mod.VisionMatchMixin):
        def __init__(self, order="从上到下"):
            self.multi_target_order = order
            self.multi_target_order_b = "不启用"
            self.recorded = []

        def template_dimensions(self, _path):
            return (100.0, 100.0)

        def record_scale_match(self, *args):
            self.recorded.append(args)

    matcher = _Matcher()
    # Two hits 20px apart for a 100x100 template must collapse to one hit.
    finalized = matcher._finalize_targets(
        "btn.png",
        "key",
        True,
        [(100.0, 100.0, 1.0, 0.95), (120.0, 100.0, 1.0, 0.90)],
    )
    assert len(finalized) == 1
    assert finalized[0][0] == 100.0

    sorter = _Matcher(order="从下到上")
    points = [
        {"x": 10, "y": 50},
        {"x": 10, "y": 300},
        {"x": 10, "y": 150},
    ]
    sorted_pts = sorter._sort_targets_for_click(points)
    assert [p["y"] for p in sorted_pts] == [300, 150, 50]

    parsed = run_config_mod._parse_multi_target_fields(
        {"multi_target_mode": "全部匹配", "multi_target_order": "从下到上"}
    )
    assert parsed["multi_target_order"] == "从下到上"


def test_plugin_actions_warns_explicitly_on_stub_host(monkeypatch):
    pa = importlib.import_module("fukua_rpa.plugin_actions")
    logged = []
    engine = SimpleNamespace(
        lifecycle=SimpleNamespace(active_run_id="run-1"),
        log=lambda msg, *_a, **_k: logged.append(msg),
    )
    ctx = SimpleNamespace(
        task={"plugin_id": "demo", "plugin_action_id": "ping", "step_id": "s1"},
        step_info={"loop": 1, "step": 1},
    )

    stub_client = SimpleNamespace(
        call=lambda _req: SimpleNamespace(ok=True, result={"_host": "stub"}, error="")
    )
    monkeypatch.setattr(pa, "get_plugin_host_client", lambda: stub_client)
    assert pa.execute_plugin_action(engine, ctx) == "success"
    assert any("校验桩模式" in msg and "orange" in msg for msg in logged)

    logged.clear()
    real_client = SimpleNamespace(
        call=lambda _req: SimpleNamespace(ok=True, result={"status": "ok"}, error="")
    )
    monkeypatch.setattr(pa, "get_plugin_host_client", lambda: real_client)
    assert pa.execute_plugin_action(engine, ctx) == "success"
    assert any("执行完成" in msg for msg in logged)


def test_image_crop_dialog_load_error_and_backup_cleanup_restore(monkeypatch, tmp_path):
    image_mod = _ensure_pil(monkeypatch)
    mod = _load_module(
        "fukua_rpa.ui.image_crop_dialog",
        "fukua_rpa/ui/image_crop_dialog.py",
        monkeypatch=monkeypatch,
    )
    monkeypatch.setattr(
        mod,
        "QPixmap",
        lambda _p: SimpleNamespace(isNull=lambda: True),
    )
    dialog = mod.ImageCropDialog.__new__(mod.ImageCropDialog)
    dialog.image_path = str(tmp_path / "missing.png")
    with pytest.raises(ValueError, match="图片无法打开"):
        dialog._load_image()

    img_path = tmp_path / "sample.png"
    image_mod.new("RGB", (40, 40), color=(0, 128, 255)).save(img_path)
    backup_path = pathlib.Path(f"{img_path}.bak")

    dialog.image_path = str(img_path)
    dialog._canvas = SimpleNamespace(
        source_crop_rect=lambda: SimpleNamespace(
            x=lambda: 0, y=lambda: 0, width=lambda: 20, height=lambda: 20
        )
    )
    dialog.accept = lambda: None
    dialog.reject = lambda: None
    dialog._do_crop()
    assert not backup_path.exists()
    with image_mod.open(img_path) as out:
        assert out.size == (20, 20)

    # Simulate os.replace removing target before failing: backup must be restored and removed.
    orig_bytes = img_path.read_bytes()

    def _failing_replace(_src, dst):
        if pathlib.Path(dst).exists():
            pathlib.Path(dst).unlink()
        raise OSError("replace failed")

    with mock.patch.object(mod.os, "replace", side_effect=_failing_replace):
        dialog._do_crop()
    assert img_path.exists()
    assert img_path.read_bytes() == orig_bytes
    assert not backup_path.exists()


def test_native_core_dxgi_has_metadata_rects_guard():
    source = (REPO_ROOT / "native_core" / "fukua_rpa_core.cpp").read_text(encoding="utf-8")
    start = source.index("poll_desktop_duplications")
    section = source[start : start + 4000]
    assert "bool has_metadata_rects = false;" in section
    assert "has_metadata_rects = true;" in section
    assert (
        "if (!output_changed && !has_metadata_rects && frame_info.LastPresentTime.QuadPart != 0)"
        in section
    )


def test_shutdown_controller_closes_region_windows_and_row_tools(monkeypatch):
    closed = []
    lifecycle = types.ModuleType("fukua_rpa.ui.lifecycle")
    lifecycle.safe_close = lambda _w: None
    lifecycle.schedule_widget_callback = lambda *_a: None
    rwm = types.ModuleType("fukua_rpa.ui.region_window_manager")
    rwm.region_window_manager = SimpleNamespace(close_all=lambda: closed.append("rwm_all"))

    mod = _load_module(
        "fukua_rpa.ui.controllers.shutdown_controller",
        "fukua_rpa/ui/controllers/shutdown_controller.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.lifecycle": lifecycle,
            "fukua_rpa.ui.region_window_manager": rwm,
        },
    )

    row_widget = SimpleNamespace(close_external_tools=lambda: closed.append("row_tools"))
    item = object()
    task_list = SimpleNamespace(
        count=lambda: 1,
        item=lambda _i: item,
        itemWidget=lambda it: row_widget if it is item else None,
    )
    class _FakeHost:
        pass

    host = _FakeHost()
    host._auto_clicker_window = None
    host._close_state_saved = True
    host._shutdown_save_ok = True
    host.recorder_ui = None
    host.region_win = None
    host.settings_dialog = None
    host.close_all_task_config_dialogs = lambda: closed.append("dialogs")
    host.task_list = task_list
    host.mapping_pickers = {}
    host.dodge_pickers = {}
    host.mapping_inspector_dialogs = set()
    host.worker = None
    host.feedback_controller = SimpleNamespace(close_all=lambda: closed.append("feedback"))
    host.mapping_backend = None
    event = SimpleNamespace(accepted=False, accept=lambda: setattr(event, "accepted", True), ignore=lambda: None)
    with contextlib.suppress(AttributeError):
        ctrl = mod.ShutdownController(host)
        ctrl.close_event(event)
    assert "row_tools" in closed
    assert "rwm_all" in closed


def test_task_settings_dialog_select_drag_point_resolves_profile_path(monkeypatch, tmp_path):
    target_img = tmp_path / "templates" / "target.png"
    target_img.parent.mkdir(parents=True)
    target_img.write_bytes(b"png")

    def _stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    resolved_calls = []

    def _fake_resolve(raw, base_dir):
        resolved_calls.append((raw, base_dir))
        return str(target_img)

    opened_paths = []

    class _FakeClickDialog:
        def __init__(self, img_path, *_a, **_k):
            opened_paths.append(img_path)

        def exec(self):
            return 1

        def selected_ratio(self):
            return (0.25, 0.75)

    mod = _load_module(
        "fukua_rpa.ui.task_settings_dialog",
        "fukua_rpa/ui/task_settings_dialog.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.profile_paths": _stub_mod("fukua_rpa.profile_paths", resolve_profile_path=_fake_resolve),
            "fukua_rpa.ui.components": _stub_mod("fukua_rpa.ui.components", enable_work_window_controls=lambda *_a: None),
            "fukua_rpa.ui.image_click_point_dialog": _stub_mod(
                "fukua_rpa.ui.image_click_point_dialog",
                ImageClickPointDialog=_FakeClickDialog,
                ImageClickPointWidget=object,
            ),
            "fukua_rpa.ui.lifecycle": _stub_mod("fukua_rpa.ui.lifecycle", safe_close=lambda _w: None),
            "fukua_rpa.ui.performance_hooks": _stub_mod("fukua_rpa.ui.performance_hooks", schedule_owner_interaction=lambda *_a: None),
            "fukua_rpa.ui.region_window_manager": _stub_mod(
                "fukua_rpa.ui.region_window_manager",
                region_window_manager=SimpleNamespace(close_for_host=lambda _h: None),
            ),
            "fukua_rpa.ui.task_settings_binding": _stub_mod("fukua_rpa.ui.task_settings_binding", collect_task_settings=lambda *_a: {}),
            "fukua_rpa.ui.task_settings_controllers": _stub_mod(
                "fukua_rpa.ui.task_settings_controllers",
                BackgroundClickSettingsController=object,
                CaptureSettingsController=object,
                CoordinateSettingsController=object,
                DebugSettingsController=object,
                ImageSettingsController=object,
                UntilConditionController=object,
                infer_debug_preset=lambda *_a: "",
            ),
            "fukua_rpa.ui.task_settings_forwarders": _stub_mod(
                "fukua_rpa.ui.task_settings_forwarders",
                AuxSettingsForwarderMixin=type("Aux", (), {}),
                CoordinateSettingsForwarderMixin=type("Coord", (), {}),
                ImageSettingsForwarderMixin=type("Img", (), {}),
            ),
            "fukua_rpa.ui.task_settings_view": _stub_mod(
                "fukua_rpa.ui.task_settings_view",
                _set_container_enabled_except_help=lambda *_a: None,
                build_task_settings_view=lambda *_a: None,
            ),
            "fukua_rpa.ui.template_capture_service": _stub_mod(
                "fukua_rpa.ui.template_capture_service",
                DialogTemplateCaptureSession=object,
            ),
        },
    )

    dlg = mod.TaskConfigDialog.__new__(mod.TaskConfigDialog)
    dlg.base_dir = str(tmp_path)
    img_edit = SimpleNamespace(text=lambda: "fukua-data://templates/target.png")
    saved_points = []
    point_edit = SimpleNamespace(
        text=lambda: "",
        setText=lambda val: saved_points.append(val),
    )
    refreshed = []
    dlg._select_drag_point(img_edit, point_edit, "missing", lambda: refreshed.append(True))

    assert resolved_calls == [("fukua-data://templates/target.png", str(tmp_path))]
    assert opened_paths == [str(target_img)]
    assert saved_points == ["0.250000,0.750000"]
    assert refreshed == [True]


def test_dialog_template_capture_session_ignores_stale_destroyed(monkeypatch, tmp_path):
    windows = []
    restored = []
    hide_seq = [0]

    class _FakeOverlay(_FakeWidget):
        def __init__(self):
            super().__init__()
            self.destroyed = _FakeSignal()
            self.tooltip = ""

        def setToolTip(self, text):
            self.tooltip = text

    def _open(**_kwargs):
        win = _FakeOverlay()
        windows.append(win)
        return win

    def _hide():
        hide_seq[0] += 1
        return [(f"win-{hide_seq[0]}", 1.0)]

    lifecycle = types.ModuleType("fukua_rpa.ui.lifecycle")
    lifecycle.safe_close = lambda _w: None
    lifecycle.schedule_widget_callback = lambda *_a: None
    lifecycle.widget_is_alive = lambda w: w is not None

    rwm = types.ModuleType("fukua_rpa.ui.region_window_manager")
    rwm.region_window_manager = SimpleNamespace(open=_open, close=lambda *_a: None)

    service_mod = _load_module(
        "fukua_rpa.ui.template_capture_service",
        "fukua_rpa/ui/template_capture_service.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.lifecycle": lifecycle,
            "fukua_rpa.ui.region_window_manager": rwm,
        },
    )
    monkeypatch.setattr(service_mod, "hide_app_windows_for_capture", _hide)
    monkeypatch.setattr(
        service_mod,
        "restore_app_windows_after_capture",
        lambda saved, raise_window=None: restored.append((saved, raise_window)),
    )

    session = service_mod.DialogTemplateCaptureSession()
    owner = _FakeQObject()
    session.start(owner, "drag_source", base_dir=str(tmp_path), on_saved=lambda _ref: None)
    win1 = windows[0]
    session.start(owner, "drag_source", base_dir=str(tmp_path), on_saved=lambda _ref: None)
    win2 = windows[1]
    assert len(restored) == 1  # close(key) restored win-1 before opening win2
    assert restored[0][0] == [("win-1", 1.0)]

    # Stale destroyed signal from win1 must NOT restore win2's hidden windows.
    win1.destroyed.emit()
    assert len(restored) == 1
    assert session._windows.get("drag_source") is win2

    # Current window's destroyed signal restores win-2 properly.
    win2.destroyed.emit()
    assert len(restored) == 2
    assert restored[1][0] == [("win-2", 1.0)]
    assert "drag_source" not in session._windows


def test_template_capture_service_skips_minimized_and_raises_top_level(monkeypatch):
    raised = []

    class _FakeTopWindow(_FakeWidget):
        def __init__(self, *, visible=True, minimized=False, opacity=1.0):
            super().__init__()
            self._visible = visible
            self._minimized = minimized
            self._opacity = opacity

        def windowFlags(self):
            return 0

        def isMinimized(self):
            return self._minimized

        def windowOpacity(self):
            return self._opacity

        def setWindowOpacity(self, val):
            self._opacity = val

        def window(self):
            return self

        def raise_(self):
            raised.append("raise")

        def activateWindow(self):
            raised.append("activate")

    class _FakeChildWidget(_FakeWidget):
        def __init__(self, top):
            super().__init__()
            self._top = top

        def window(self):
            return self._top

    top_normal = _FakeTopWindow(visible=True, minimized=False, opacity=0.9)
    top_minimized = _FakeTopWindow(visible=True, minimized=True, opacity=1.0)
    child = _FakeChildWidget(top_normal)

    lifecycle = types.ModuleType("fukua_rpa.ui.lifecycle")
    lifecycle.safe_close = lambda _w: None
    lifecycle.schedule_widget_callback = lambda *_a: None
    lifecycle.widget_is_alive = lambda w: w is not None

    rwm = types.ModuleType("fukua_rpa.ui.region_window_manager")
    rwm.region_window_manager = SimpleNamespace(open=lambda **_k: None, close=lambda *_a: None)

    service_mod = _load_module(
        "fukua_rpa.ui.template_capture_service",
        "fukua_rpa/ui/template_capture_service.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.lifecycle": lifecycle,
            "fukua_rpa.ui.region_window_manager": rwm,
        },
    )

    fake_app = SimpleNamespace(
        topLevelWidgets=lambda: [top_normal, top_minimized],
        processEvents=lambda: None,
    )
    monkeypatch.setattr(service_mod.QApplication, "instance", classmethod(lambda _cls: fake_app))

    saved = service_mod.hide_app_windows_for_capture()
    assert saved == [(top_normal, 0.9)]
    assert top_normal._opacity == 0.0
    assert top_minimized._opacity == 1.0

    service_mod.restore_app_windows_after_capture(saved, raise_window=child)
    assert top_normal._opacity == 0.9
    assert raised == ["raise", "activate"]


def test_multi_image_capture_rule_image_guards_dead_edit(monkeypatch):
    alive = {"flag": False}
    calls = []

    def _stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    editor_mod = _load_module(
        "fukua_rpa.ui.multi_image_action_editor",
        "fukua_rpa/ui/multi_image_action_editor.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.components": _stub_mod(
                "fukua_rpa.ui.components",
                NoWheelComboBox=object,
                fit_compact_text_button=lambda b: b,
                fit_text_button=lambda b, *_a: b,
            ),
            "fukua_rpa.ui.lifecycle": _stub_mod(
                "fukua_rpa.ui.lifecycle",
                clear_attribute_if_same=lambda *_a: None,
                safe_close=lambda _w: None,
                widget_is_alive=lambda _w: alive["flag"],
            ),
            "fukua_rpa.ui.region_window_manager": _stub_mod(
                "fukua_rpa.ui.region_window_manager",
                region_window_manager=SimpleNamespace(),
            ),
            "fukua_rpa.ui.template_capture_service": _stub_mod(
                "fukua_rpa.ui.template_capture_service",
                DialogTemplateCaptureSession=object,
            ),
            "fukua_rpa.ui.template_notice": _stub_mod(
                "fukua_rpa.ui.template_notice",
                show_transparent_template_warning_once=lambda *_a: None,
            ),
        },
    )

    captured = {}
    editor = editor_mod.MultiImageActionEditor.__new__(editor_mod.MultiImageActionEditor)
    editor.base_dir = "/tmp"
    editor._template_capture_session = SimpleNamespace(
        start=lambda _host, _key, **kwargs: captured.update(kwargs)
    )
    editor.select_rule_image = lambda target: calls.append(("select", target))
    edit = SimpleNamespace(setText=lambda val: calls.append(("setText", val)))

    editor.capture_rule_image(edit)
    captured["on_saved"]("fukua-data://templates/a.png")
    captured["on_local_file"]()
    assert calls == []

    alive["flag"] = True
    captured["on_saved"]("fukua-data://templates/b.png")
    captured["on_local_file"]()
    assert calls == [("setText", "fukua-data://templates/b.png"), ("select", edit)]


def test_local_file_requested_keeps_capture_busy_until_dialog_closes(monkeypatch):
    def _stub_mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    ctrl_mod = _load_module(
        "fukua_rpa.ui.task_row_controllers.template_capture_controller",
        "fukua_rpa/ui/task_row_controllers/template_capture_controller.py",
        monkeypatch=monkeypatch,
        extra_modules={
            "fukua_rpa.ui.lifecycle": _stub_mod(
                "fukua_rpa.ui.lifecycle",
                safe_close=lambda _w: None,
                schedule_widget_callback=lambda *_a: None,
                widget_is_alive=lambda w: w is not None,
            ),
            "fukua_rpa.ui.region_window_manager": _stub_mod(
                "fukua_rpa.ui.region_window_manager",
                region_window_manager=SimpleNamespace(),
            ),
            "fukua_rpa.ui.template_capture_service": _stub_mod(
                "fukua_rpa.ui.template_capture_service",
                hide_app_windows_for_capture=lambda: [],
                reserve_template_png_path=lambda d: d,
                restore_app_windows_after_capture=lambda *_a, **_k: None,
                write_captured_template_png=lambda *_a, **_k: None,
            ),
        },
    )

    events = []
    ctrl = None

    def _select_file():
        events.append(("in_progress", ctrl.is_capture_in_progress()))

    row = SimpleNamespace(
        template_region_window=None,
        window=lambda: None,
        select_file=_select_file,
        _notify_external_tool_closed=lambda: events.append(("idle", ctrl.is_capture_in_progress())),
    )
    ctrl = ctrl_mod.TemplateCaptureController(row)
    ctrl._capture_in_progress = True
    ctrl._on_local_file_requested()

    assert events == [("in_progress", True), ("idle", False)]
    assert ctrl.is_capture_in_progress() is False
